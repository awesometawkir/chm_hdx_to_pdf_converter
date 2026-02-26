#!/usr/bin/env python3
"""
CHM / HDX to PDF Converter
==========================
Converts Microsoft Compiled HTML Help (.chm) and Oracle Help (.hdx) files
to PDF with proper table of contents and bookmarks.

Usage:
    python chm2pdf.py                        -> GUI mode
    python chm2pdf.py input.chm              -> GUI mode, pre-filled input
    python chm2pdf.py input.chm  out.pdf     -> CLI mode (no GUI)
    python chm2pdf.py input.hdx  out.pdf     -> CLI mode (no GUI)
"""

import os
import sys
import re
import subprocess
import tempfile
import shutil
import threading
import time
import ctypes
import ctypes.wintypes as _wt
from pathlib import Path
from urllib.parse import unquote
import xml.etree.ElementTree as ET

# ──────────────────────────────────────────────
# GUI (tkinter is built-in, always available)
# ──────────────────────────────────────────────
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

# ──────────────────────────────────────────────
# Third-party (installed via pip)
# ──────────────────────────────────────────────
try:
    import fitz  # PyMuPDF
    PYMUPDF_OK = True
except ImportError:
    PYMUPDF_OK = False

try:
    from bs4 import BeautifulSoup
    BS4_OK = True
except ImportError:
    BS4_OK = False

# ═══════════════════════════════════════════════════════════
#  TOOL DISCOVERY
# ═══════════════════════════════════════════════════════════

def find_edge():
    candidates = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        shutil.which("msedge") or "",
        shutil.which("msedge.exe") or "",
    ]
    for p in candidates:
        if p and os.path.isfile(p):
            return p
    return None


def find_chrome():
    candidates = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        shutil.which("chrome") or "",
        shutil.which("chrome.exe") or "",
    ]
    for p in candidates:
        if p and os.path.isfile(p):
            return p
    return None


def find_wkhtmltopdf():
    candidates = [
        r"C:\Program Files\wkhtmltopdf\bin\wkhtmltopdf.exe",
        r"C:\Program Files (x86)\wkhtmltopdf\bin\wkhtmltopdf.exe",
        os.path.join(os.path.dirname(os.path.abspath(sys.argv[0])), "wkhtmltopdf.exe"),
        shutil.which("wkhtmltopdf") or "",
        shutil.which("wkhtmltopdf.exe") or "",
    ]
    for p in candidates:
        if p and os.path.isfile(p):
            return p
    return None


# ═══════════════════════════════════════════════════════════
#  CHM EXTRACTION  (Windows ITSS COM – no hh.exe required)
# ═══════════════════════════════════════════════════════════

class _GUID(ctypes.Structure):
    _fields_ = [('D1', _wt.DWORD), ('D2', _wt.WORD), ('D3', _wt.WORD),
                ('D4', ctypes.c_ubyte * 8)]
    @classmethod
    def from_str(cls, s):
        s = s.strip('{}').replace('-', '')
        g = cls()
        g.D1 = int(s[:8], 16);  g.D2 = int(s[8:12], 16);  g.D3 = int(s[12:16], 16)
        g.D4 = (ctypes.c_ubyte * 8)(*[int(s[16 + i*2:18 + i*2], 16) for i in range(8)])
        return g

class _FT(ctypes.Structure):
    _fields_ = [('lo', _wt.DWORD), ('hi', _wt.DWORD)]

class _STATSTG(ctypes.Structure):
    _fields_ = [
        ('pwcsName', ctypes.c_void_p), ('type_', _wt.DWORD), ('_pad', _wt.DWORD),
        ('cbLo', _wt.DWORD), ('cbHi', _wt.DWORD),
        ('mt', _FT), ('ct', _FT), ('at', _FT),
        ('grfMode', _wt.DWORD), ('grfLocks', _wt.DWORD),
        ('clsid', _GUID), ('grfState', _wt.DWORD), ('reserved', _wt.DWORD),
    ]

_HRESULT       = ctypes.c_long
_STGM_READ     = 0
_STGM_DENY_WR  = 0x20
_STGTY_STORAGE = 1
_CLSID_ITS     = _GUID.from_str('{5D02926A-212E-11D0-9DF9-00A0C922E6EC}')
_IID_ITS       = _GUID.from_str('{88CC31DE-27AB-11D0-9DF9-00A0C922E6EC}')


def _vtbl(obj_ptr, slot, ret, *args):
    """Call COM vtable method at slot index."""
    proto = ctypes.WINFUNCTYPE(ret, ctypes.c_void_p, *args)
    vt    = ctypes.cast(ctypes.c_void_p.from_address(obj_ptr).value,
                        ctypes.POINTER(ctypes.c_void_p))
    return proto(vt[slot])


def extract_chm(chm_path, out_dir, _unused=None, log=None):
    """
    Extract all content from a CHM file using Windows ITSS COM interface.
    Works on Windows 10/11 without hh.exe or any external tool.
    Returns True on success.
    """
    chm_path = os.path.abspath(chm_path)
    out_dir  = os.path.abspath(out_dir)
    os.makedirs(out_dir, exist_ok=True)

    if log:
        log(f"  ITSS COM -> {out_dir}")

    ole32 = ctypes.windll.ole32
    ole32.CoInitialize(None)
    ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]

    # Create ITStorage factory
    its = ctypes.c_void_p()
    hr  = ole32.CoCreateInstance(ctypes.byref(_CLSID_ITS), None, 1,
                                  ctypes.byref(_IID_ITS), ctypes.byref(its))
    if hr != 0 or not its.value:
        raise RuntimeError(f"CoCreateInstance(ITSS) failed: 0x{hr & 0xFFFFFFFF:08X}")

    # Open CHM as IStorage
    stgopen = _vtbl(its.value, 7, _HRESULT,
                    ctypes.c_wchar_p, ctypes.c_void_p, _wt.DWORD,
                    ctypes.c_void_p, _wt.DWORD, ctypes.POINTER(ctypes.c_void_p))
    stg = ctypes.c_void_p()
    hr  = stgopen(its.value, chm_path, None,
                  _STGM_READ | _STGM_DENY_WR, None, 0, ctypes.byref(stg))
    if hr != 0 or not stg.value:
        raise RuntimeError(f"ITSS StgOpenStorage failed: 0x{hr & 0xFFFFFFFF:08X}")

    def _read_stream(stg_p, name):
        openstm = _vtbl(stg_p, 4, _HRESULT,
                        ctypes.c_wchar_p, ctypes.c_void_p, _wt.DWORD, _wt.DWORD,
                        ctypes.POINTER(ctypes.c_void_p))
        stm = ctypes.c_void_p()
        if openstm(stg_p, name, None, _STGM_READ | _STGM_DENY_WR, 0,
                   ctypes.byref(stm)) != 0 or not stm.value:
            return None
        rfn = _vtbl(stm.value, 3, _HRESULT,
                    ctypes.c_void_p, _wt.ULONG, ctypes.POINTER(_wt.ULONG))
        rel = _vtbl(stm.value, 2, _wt.ULONG)
        data = b''
        while True:
            buf = ctypes.create_string_buffer(65536)
            n   = _wt.ULONG(0)
            hr2 = rfn(stm.value, buf, 65536, ctypes.byref(n))
            if n.value == 0:
                break
            data += bytes(buf.raw[:n.value])
            if hr2 == 1:   # S_FALSE = end of stream
                break
        rel(stm.value)
        return data

    def _walk(stg_p, prefix=''):
        enum_fn = _vtbl(stg_p, 11, _HRESULT, _wt.DWORD, ctypes.c_void_p, _wt.DWORD,
                        ctypes.POINTER(ctypes.c_void_p))
        ep = ctypes.c_void_p()
        if enum_fn(stg_p, 0, None, 0, ctypes.byref(ep)) != 0 or not ep.value:
            return
        nxt = _vtbl(ep.value, 3, _HRESULT,
                    _wt.ULONG, ctypes.POINTER(_STATSTG), ctypes.POINTER(_wt.ULONG))
        rel = _vtbl(ep.value, 2, _wt.ULONG)
        while True:
            stat    = _STATSTG()
            fetched = _wt.ULONG(0)
            if nxt(ep.value, 1, ctypes.byref(stat), ctypes.byref(fetched)) != 0:
                break
            if fetched.value == 0:
                break
            name = '?' if not stat.pwcsName else ctypes.wstring_at(stat.pwcsName)
            if stat.pwcsName:
                ole32.CoTaskMemFree(stat.pwcsName)
            full = prefix + name

            if stat.type_ == _STGTY_STORAGE:
                sub     = ctypes.c_void_p()
                opensub = _vtbl(stg_p, 6, _HRESULT,
                                ctypes.c_wchar_p, ctypes.c_void_p, _wt.DWORD,
                                ctypes.c_void_p, _wt.DWORD,
                                ctypes.POINTER(ctypes.c_void_p))
                if opensub(stg_p, name, None,
                           _STGM_READ | _STGM_DENY_WR, None, 0,
                           ctypes.byref(sub)) == 0:
                    _walk(sub.value, full + '/')
            else:
                # Skip internal CHM system streams (#xxx, $xxx)
                if not name.startswith(('#', '$')):
                    data = _read_stream(stg_p, name)
                    if data is not None:
                        dest = os.path.join(out_dir, full.replace('/', os.sep))
                        os.makedirs(os.path.dirname(dest), exist_ok=True)
                        with open(dest, 'wb') as f:
                            f.write(data)
        rel(ep.value)

    _walk(stg.value)

    html_files = list(Path(out_dir).rglob("*.htm")) + list(Path(out_dir).rglob("*.html"))
    if not html_files:
        raise RuntimeError("ITSS extraction produced no HTML files — CHM may be corrupted or DRM-protected.")

    if log:
        log(f"  Extracted {len(list(Path(out_dir).rglob('*')))} files ({len(html_files)} HTML).")

    return True


# ═══════════════════════════════════════════════════════════
#  HHC / TABLE-OF-CONTENTS PARSER
# ═══════════════════════════════════════════════════════════

class HHCParser:
    """Parses CHM Table-of-Contents files (.hhc)."""

    def parse_file(self, path):
        content = self._read_any_encoding(path)
        return self.parse_content(content)

    def parse_content(self, content):
        return self._depth_parse(content)

    # ── Depth-tracking token scanner ────────────────────
    def _depth_parse(self, content):
        """
        Scan HHC token by token, counting <ul>/<ul> tags to track nesting
        depth.  HTML parsers (including BS4) flatten CHM's UL structure, so
        we avoid them entirely here.

        Returns a flat list of {title, file, level, children} dicts where
        level 0 = top-level TOC entry, level 1 = one indent, etc.
        """
        toc = []
        ul_depth = 0        # number of currently open <ul> tags
        in_sitemap = False
        cur_name = cur_local = None

        tag_re = re.compile(r'<(/?)(\w+)([^>]*)>', re.I | re.S)

        for m in tag_re.finditer(content):
            is_close = bool(m.group(1))
            tag      = m.group(2).lower()
            attrs    = m.group(3)

            if not is_close:
                if tag == 'ul':
                    ul_depth += 1

                elif tag == 'object':
                    if re.search(r'type\s*=\s*["\']?text/sitemap', attrs, re.I):
                        in_sitemap = True
                        cur_name = cur_local = None

                elif tag == 'param' and in_sitemap:
                    pname = self._attr(attrs, 'name')
                    pval  = self._attr(attrs, 'value')
                    if pname is not None and pval is not None:
                        if pname.lower() == 'name':
                            cur_name = pval
                        elif pname.lower() == 'local':
                            cur_local = pval

            else:  # closing tag
                if tag == 'ul':
                    ul_depth = max(0, ul_depth - 1)

                elif tag == 'object' and in_sitemap:
                    if cur_name is not None:
                        # ul_depth==1 means inside one <ul> -> top-level (level 0)
                        level = max(0, ul_depth - 1)
                        toc.append({
                            'title':    cur_name,
                            'file':     cur_local or '',
                            'level':    level,
                            'children': [],
                        })
                    in_sitemap = False
                    cur_name = cur_local = None

        return toc

    @staticmethod
    def _attr(attrs, name):
        """Extract an attribute value from a raw HTML tag attribute string."""
        m = re.search(
            r'\b' + re.escape(name) + r'\s*=\s*(?:"([^"]*)"|\'([^\']*)\'|([^\s>]*))',
            attrs, re.I,
        )
        if m:
            return m.group(1) if m.group(1) is not None else (
                   m.group(2) if m.group(2) is not None else m.group(3))
        return None

    # ── Encoding helper ─────────────────────────────────
    @staticmethod
    def _read_any_encoding(path):
        for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
            try:
                with open(path, "r", encoding=enc, errors="strict") as f:
                    return f.read()
            except (UnicodeDecodeError, LookupError):
                continue
        with open(path, "r", encoding="latin-1", errors="replace") as f:
            return f.read()


def flatten_toc(toc, result=None, _depth=0):
    """Flatten nested TOC list into [(title, file, level), ...]."""
    if result is None:
        result = []
    for entry in toc:
        result.append((entry["title"], entry["file"], entry["level"]))
        if entry.get("children"):
            flatten_toc(entry["children"], result, _depth + 1)
    return result


# ═══════════════════════════════════════════════════════════
#  HDX PARSER  (Oracle Help for the Web)
# ═══════════════════════════════════════════════════════════

class HDXParser:
    """
    Parses Oracle Help HDX files (.hdx) and their linked TOC XML.
    HDX is an XML helpset descriptor that points to a TOC data file,
    which in turn lists HTML topic files in order.

    Handles UTF-8, UTF-8 BOM, UTF-16 LE/BE (with and without BOM),
    and plain ASCII/Latin-1 encodings transparently.
    """

    def parse(self, hdx_path, log=None):
        """
        Parse an HDX file.
        Returns (base_dir, toc_entries) where toc_entries is a flat list
        of {title, file, level, children} dicts (same shape as HHCParser).

        Handles:
          • ZIP archives  (Huawei HDX packages — most common)
          • XML helpset   (Oracle Help HDX)
          • HHC/HTML TOC  (direct TOC files with .hdx extension)
        """
        _log = log or (lambda m: None)
        hdx_path = os.path.abspath(hdx_path)
        base_dir = os.path.dirname(hdx_path)

        # Peek at first 4 bytes to detect format without loading 70+ MB into RAM
        with open(hdx_path, 'rb') as f:
            header = f.read(4)

        # ── ZIP container (Huawei and other packaged HDX files) ──────────
        if header[:2] == b'PK':
            return self._parse_zip(hdx_path, _log)

        # ── XML or HHC — read full file ──────────────────────────────────
        with open(hdx_path, 'rb') as f:
            raw = f.read()

        # Try XML
        try:
            root = self._xml_root(raw)
            toc_file = self._find_toc_file(root)
            if toc_file:
                toc_path = os.path.join(base_dir, toc_file)
                if os.path.isfile(toc_path):
                    return base_dir, self._parse_toc(toc_path)
            # XML parsed but no TOC ref — fall through to HHC
        except ET.ParseError:
            pass

        # Try as HHC (HTML-style TOC used by some help systems)
        try:
            toc = HHCParser().parse_file(hdx_path)
            if toc:
                return base_dir, toc
        except Exception:
            pass

        # Unrecognised — return empty TOC; converter will scan dir for HTML
        hx = header.hex(' ')
        _log(f"  Warning: HDX format not recognised (header: {hx}). "
             f"Will scan directory for HTML files.")
        return base_dir, []

    # ── ZIP extraction ───────────────────────────────────────────────────
    def _parse_zip(self, hdx_path, log):
        """
        Extract a ZIP-based HDX package to a temp directory, then locate
        and parse the embedded .hhc (or XML) table of contents.
        The temp dir is auto-cleaned when the process exits.
        """
        import zipfile, tempfile, atexit, shutil

        extract_dir = tempfile.mkdtemp(prefix="hdx2pdf_")
        atexit.register(shutil.rmtree, extract_dir, True)

        try:
            with zipfile.ZipFile(hdx_path, 'r') as zf:
                total = len(zf.namelist())
                log(f"  Extracting ZIP archive ({total} files) ...")
                zf.extractall(extract_dir)
        except zipfile.BadZipFile as e:
            raise RuntimeError(f"HDX archive is corrupt or not a valid ZIP: {e}")

        log(f"  Extracted to: {extract_dir}")

        # Prefer .hhc TOC (standard CHM-style, used by Huawei)
        hhc_files = sorted(Path(extract_dir).rglob("*.hhc"))
        if hhc_files:
            log(f"  TOC file: {hhc_files[0].name}")
            try:
                toc = HHCParser().parse_file(str(hhc_files[0]))
                return extract_dir, toc
            except Exception as e:
                log(f"  Warning: could not parse {hhc_files[0].name}: {e}")

        # Fall back to an inner .hdx / XML TOC
        for inner in sorted(Path(extract_dir).rglob("*.hdx")):
            try:
                return self.parse(str(inner), log=log)
            except Exception:
                pass

        # No TOC found — return empty, converter will scan HTML files
        log("  No TOC found in archive; will convert all HTML files found.")
        return extract_dir, []

    # ── encoding-aware XML reader ───────────────────────────
    @staticmethod
    def _xml_root(raw):
        """
        Parse raw bytes as XML, auto-detecting encoding.

        Covers the common failure cases:
          • UTF-16 LE with BOM  (FF FE …)
          • UTF-16 BE with BOM  (FE FF …)
          • UTF-16 LE no BOM    (3C 00 … — typical for <?xml in UTF-16 LE)
          • UTF-16 BE no BOM    (00 3C …)
          • UTF-8 BOM           (EF BB BF …)
          • Plain UTF-8 / ASCII / Latin-1
        """
        # UTF-16 LE BOM
        if raw[:2] == b'\xff\xfe':
            text = raw[2:].decode('utf-16-le', errors='replace')
            text = re.sub(r'<\?xml\b[^?]*\?>', '', text, count=1)
            return ET.fromstring(text)
        # UTF-16 BE BOM
        if raw[:2] == b'\xfe\xff':
            text = raw[2:].decode('utf-16-be', errors='replace')
            text = re.sub(r'<\?xml\b[^?]*\?>', '', text, count=1)
            return ET.fromstring(text)
        # UTF-16 LE without BOM — '<' followed by null byte
        if len(raw) >= 2 and raw[:2] == b'\x3c\x00':
            text = raw.decode('utf-16-le', errors='replace')
            text = re.sub(r'<\?xml\b[^?]*\?>', '', text, count=1)
            return ET.fromstring(text)
        # UTF-16 BE without BOM — null byte followed by '<'
        if len(raw) >= 2 and raw[:2] == b'\x00\x3c':
            text = raw.decode('utf-16-be', errors='replace')
            text = re.sub(r'<\?xml\b[^?]*\?>', '', text, count=1)
            return ET.fromstring(text)
        # UTF-8 BOM — strip and fall through
        if raw[:3] == b'\xef\xbb\xbf':
            raw = raw[3:]
        # Direct parse (UTF-8, ASCII, or file has its own <?xml encoding="…"?>)
        try:
            return ET.fromstring(raw)
        except ET.ParseError:
            pass
        # Last resort — try latin-1 (every byte is valid, never raises UnicodeError)
        return ET.fromstring(raw.decode('latin-1', errors='replace'))

    @staticmethod
    def _strip_ns(tag):
        return tag.split('}')[-1] if '}' in tag else tag

    def _find_toc_file(self, root):
        """
        Locate the TOC data file inside the HDX <view> elements.
        Prefers a view whose <type> mentions 'toc', falls back to first <data>.
        """
        first_data = None
        for view in root.iter():
            if self._strip_ns(view.tag) != 'view':
                continue
            type_text = ''
            data_text = ''
            for child in view:
                t = self._strip_ns(child.tag)
                if t == 'type' and child.text:
                    type_text = child.text.lower()
                elif t == 'data' and child.text:
                    data_text = child.text.strip()
            if data_text:
                if 'toc' in type_text:
                    return data_text
                if first_data is None:
                    first_data = data_text
        return first_data

    def _parse_toc(self, toc_path):
        """Parse TOC file — tries XML format first, falls back to HHC parser."""
        with open(toc_path, 'rb') as f:
            raw = f.read()
        try:
            root = self._xml_root(raw)
            entries = []
            self._walk_xml(root, entries, 0)
            if entries:
                return entries
        except ET.ParseError:
            pass
        # Fall back to CHM-style HHC parser
        return HHCParser().parse_file(toc_path)

    def _walk_xml(self, elem, entries, level):
        tag = self._strip_ns(elem.tag)
        if tag in ('tocitem', 'topic'):
            title  = elem.get('text') or elem.get('label') or elem.get('title') or ''
            target = elem.get('target') or elem.get('href') or elem.get('url') or ''
            if title or target:
                entries.append({'title': title, 'file': target, 'level': level, 'children': []})
            for child in elem:
                self._walk_xml(child, entries, level + 1)
        else:
            for child in elem:
                self._walk_xml(child, entries, level)


# ═══════════════════════════════════════════════════════════
#  HTML → PDF CONVERTERS
# ═══════════════════════════════════════════════════════════

def _abs_path_arg(path):
    """Return absolute path string (forward slashes for subprocess safety)."""
    return str(Path(path).resolve())


def html_to_pdf_edge(html_path, pdf_path, edge_exe):
    file_url = Path(os.path.abspath(html_path)).as_uri()
    pdf_abs  = _abs_path_arg(pdf_path)

    cmd = [
        edge_exe,
        "--headless=new",
        "--disable-gpu",
        "--no-sandbox",
        "--disable-dev-shm-usage",
        f"--print-to-pdf={pdf_abs}",
        "--print-to-pdf-no-header",
        "--run-all-compositor-stages-before-draw",
        file_url,
    ]
    try:
        subprocess.run(cmd, capture_output=True, timeout=60)
    except subprocess.TimeoutExpired:
        pass
    return os.path.isfile(pdf_path)


def html_to_pdf_chrome(html_path, pdf_path, chrome_exe):
    return html_to_pdf_edge(html_path, pdf_path, chrome_exe)   # same flags


def html_to_pdf_wkhtmltopdf(html_path, pdf_path, wk_exe):
    cmd = [
        wk_exe,
        "--quiet",
        "--encoding", "utf-8",
        "--enable-local-file-access",
        "--no-stop-slow-scripts",
        "--load-error-handling", "ignore",
        "--load-media-error-handling", "ignore",
        _abs_path_arg(html_path),
        _abs_path_arg(pdf_path),
    ]
    try:
        subprocess.run(cmd, capture_output=True, timeout=60)
    except subprocess.TimeoutExpired:
        pass
    return os.path.isfile(pdf_path)


# ═══════════════════════════════════════════════════════════
#  PAGE-NUMBER STAMP
# ═══════════════════════════════════════════════════════════

def _add_page_numbers(doc, position="bottom-center"):
    """
    Stamp a page number on every page of a PyMuPDF document (in-place).
    position: 'bottom-center' | 'bottom-right' | 'bottom-left'
    """
    for i, page in enumerate(doc):
        num_str  = str(i + 1)
        rect     = page.rect
        fontsize = 9
        h        = fontsize * 2          # footer strip height
        margin   = 14                    # side / bottom margin

        if position == "bottom-right":
            box   = fitz.Rect(rect.width - 80, rect.height - h - margin,
                              rect.width - margin, rect.height - margin)
            align = 2   # right
        elif position == "bottom-left":
            box   = fitz.Rect(margin, rect.height - h - margin,
                              margin + 80, rect.height - margin)
            align = 0   # left
        else:   # bottom-center (default)
            box   = fitz.Rect(0, rect.height - h - margin,
                              rect.width, rect.height - margin)
            align = 1   # center

        page.insert_textbox(box, num_str,
                            fontsize=fontsize, fontname="helv",
                            color=(0.35, 0.35, 0.35), align=align)


# ═══════════════════════════════════════════════════════════
#  MAIN CONVERTER  (orchestrates everything)
# ═══════════════════════════════════════════════════════════

class CHMtoPDFConverter:

    def __init__(self, log=None, progress=None, cancelled=None):
        self._log      = log      or (lambda m: print(m))
        self._progress = progress or (lambda v: None)
        self._cancelled = cancelled or (lambda: False)

        self.wk_exe        = find_wkhtmltopdf()
        self.edge_exe      = find_edge()
        self.chrome_exe    = find_chrome()

        # Pick HTML→PDF method in priority order
        if self.wk_exe:
            self.html_method = "wkhtmltopdf"
        elif self.edge_exe:
            self.html_method = "edge"
        elif self.chrome_exe:
            self.html_method = "chrome"
        else:
            self.html_method = None

    # ── public ─────────────────────────────────────────
    def convert(self, chm_path, pdf_path,
                add_page_numbers=False, page_from=None, page_to=None):
        """
        Convert CHM to PDF.
        add_page_numbers: stamp page numbers on every page.
        page_from / page_to: 1-based inclusive range; None = no limit.
        """
        if not PYMUPDF_OK:
            raise RuntimeError("PyMuPDF not installed.  Run:  pip install PyMuPDF")
        if not self.html_method:
            raise RuntimeError(
                "No HTML→PDF tool found.\n"
                "Install wkhtmltopdf from https://wkhtmltopdf.org/downloads.html\n"
                "  OR make sure Microsoft Edge is installed."
            )

        self._log(f"Input : {chm_path}")
        self._log(f"Output: {pdf_path}")
        self._log(f"HTML->PDF method: {self.html_method}")
        self._log("")

        with tempfile.TemporaryDirectory(prefix="chm2pdf_") as tmp:
            extract_dir = os.path.join(tmp, "src")
            pdf_dir     = os.path.join(tmp, "pdfs")
            os.makedirs(pdf_dir)

            # ── Step 1: extract ──────────────────────────
            self._log("-- Step 1 / 4  Extracting CHM...")
            self._progress(5)
            extract_chm(chm_path, extract_dir, log=self._log)

            if self._cancelled():
                raise RuntimeError("Cancelled.")

            # ── Step 2: TOC ──────────────────────────────
            self._log("-- Step 2 / 4  Reading table of contents...")
            self._progress(10)
            toc = self._load_toc(extract_dir)
            self._log(f"  TOC entries: {len(toc)}")

            if self._cancelled():
                raise RuntimeError("Cancelled.")

            # ── Step 3: convert HTML pages ───────────────
            self._log("-- Step 3 / 4  Converting HTML pages to PDF...")
            flat = flatten_toc(toc)

            # Collect ordered unique files
            seen_files = {}   # normalised_path -> pdf_output_path
            ordered    = []   # normalised paths, ordered by first appearance
            for _title, raw_file, _level in flat:
                if not raw_file:
                    continue
                norm = self._normalise_file(raw_file)
                if norm not in seen_files:
                    seen_files[norm] = None
                    ordered.append(norm)

            # Also pick up any HTML files not in TOC
            all_html = (
                list(Path(extract_dir).rglob("*.htm")) +
                list(Path(extract_dir).rglob("*.html"))
            )
            for hp in sorted(all_html):
                rel = os.path.relpath(str(hp), extract_dir).replace("\\", "/").lower()
                if rel not in seen_files:
                    seen_files[rel] = None
                    ordered.append(rel)

            total = len(ordered)
            self._log(f"  Pages to convert: {total}")

            page_map = {}  # norm_file -> (page_start_1based, page_count)
            current_page = 1
            converted_pdfs = []  # list of pdf paths in order

            for idx, norm in enumerate(ordered):
                if self._cancelled():
                    raise RuntimeError("Cancelled.")

                self._progress(10 + int(idx / total * 75))
                html_path = os.path.join(extract_dir, norm.replace("/", os.sep))
                if not os.path.isfile(html_path):
                    continue

                out_pdf = os.path.join(pdf_dir, f"{idx:05d}.pdf")
                ok = self._html_to_pdf(html_path, out_pdf)
                if ok:
                    try:
                        doc = fitz.open(out_pdf)
                        pc  = len(doc)
                        doc.close()
                    except Exception:
                        pc = 1
                    page_map[norm] = (current_page, pc)
                    converted_pdfs.append(out_pdf)
                    current_page += pc
                    self._log(f"  [{idx+1}/{total}] {norm}")
                else:
                    self._log(f"  [{idx+1}/{total}] FAILED: {norm}")

            if not converted_pdfs:
                raise RuntimeError("No pages were successfully converted.")

            if self._cancelled():
                raise RuntimeError("Cancelled.")

            # ── Step 4: merge + bookmarks ────────────────
            self._log("-- Step 4 / 4  Merging PDF and adding bookmarks...")
            self._progress(88)

            merged = fitz.open()
            for p in converted_pdfs:
                src = fitz.open(p)
                merged.insert_pdf(src)
                src.close()

            # Build PyMuPDF TOC: [[level, title, page_1based], …]
            pdf_toc = []
            for title, raw_file, level in flat:
                if raw_file:
                    norm = self._normalise_file(raw_file)
                    if norm in page_map:
                        page_start, _ = page_map[norm]
                        pdf_toc.append([level + 1, title, page_start])
                else:
                    # Section heading without a page — attach to next known page
                    pdf_toc.append([level + 1, title, 1])

            if pdf_toc:
                merged.set_toc(pdf_toc)
                self._log(f"  Bookmarks added: {len(pdf_toc)}")

            # Apply page range (select() auto-updates the TOC)
            total_pages = len(merged)
            if page_from is not None or page_to is not None:
                p0 = max(0, (page_from or 1) - 1)
                p1 = min(total_pages, page_to or total_pages)
                if 0 <= p0 < p1 <= total_pages:
                    merged.select(list(range(p0, p1)))
                    self._log(f"  Page range applied: {p0+1}–{p1} of {total_pages}")
                else:
                    raise RuntimeError(
                        f"Page range {page_from}–{page_to} is outside "
                        f"the document ({total_pages} pages)."
                    )

            # Stamp page numbers if requested
            if add_page_numbers:
                _add_page_numbers(merged)
                self._log("  Page numbers stamped.")

            os.makedirs(os.path.dirname(os.path.abspath(pdf_path)), exist_ok=True)
            merged.save(pdf_path, garbage=4, deflate=True)
            page_count = len(merged)
            merged.close()

            self._progress(100)
            self._log("")
            self._log(f"Done!  {page_count} pages  ->  {pdf_path}")

    # ── helpers ─────────────────────────────────────────
    def _normalise_file(self, raw):
        """Normalise a file reference from .hhc (strip anchor, decode URL, lower-case)."""
        p = unquote(raw).replace("\\", "/").split("#")[0].strip()
        return p.lower()

    def _html_to_pdf(self, html_path, pdf_path):
        try:
            if self.html_method == "wkhtmltopdf":
                return html_to_pdf_wkhtmltopdf(html_path, pdf_path, self.wk_exe)
            elif self.html_method == "edge":
                return html_to_pdf_edge(html_path, pdf_path, self.edge_exe)
            elif self.html_method == "chrome":
                return html_to_pdf_chrome(html_path, pdf_path, self.chrome_exe)
        except Exception as e:
            self._log(f"    Error: {e}")
        return False

    def _load_toc(self, extract_dir):
        parser = HHCParser()
        for hhc in Path(extract_dir).rglob("*.hhc"):
            self._log(f"  TOC file: {hhc.name}")
            try:
                return parser.parse_file(str(hhc))
            except Exception as e:
                self._log(f"  Warning: could not parse {hhc.name}: {e}")
        self._log("  No .hhc found; order will follow filesystem listing.")
        return []


# ═══════════════════════════════════════════════════════════
#  HDX → PDF CONVERTER
# ═══════════════════════════════════════════════════════════

class HDXtoPDFConverter:
    """Converts Oracle Help HDX files to PDF (no extraction step needed)."""

    def __init__(self, log=None, progress=None, cancelled=None):
        self._log       = log      or (lambda m: print(m))
        self._progress  = progress or (lambda v: None)
        self._cancelled = cancelled or (lambda: False)

        self.wk_exe     = find_wkhtmltopdf()
        self.edge_exe   = find_edge()
        self.chrome_exe = find_chrome()

        if self.wk_exe:
            self.html_method = "wkhtmltopdf"
        elif self.edge_exe:
            self.html_method = "edge"
        elif self.chrome_exe:
            self.html_method = "chrome"
        else:
            self.html_method = None

    # ── public ─────────────────────────────────────────
    def convert(self, hdx_path, pdf_path,
                add_page_numbers=False, page_from=None, page_to=None):
        """
        Convert HDX to PDF.
        add_page_numbers: stamp page numbers on every page.
        page_from / page_to: 1-based inclusive range; None = no limit.
        """
        if not PYMUPDF_OK:
            raise RuntimeError("PyMuPDF not installed.  Run:  pip install PyMuPDF")
        if not self.html_method:
            raise RuntimeError(
                "No HTML→PDF tool found.\n"
                "Install wkhtmltopdf from https://wkhtmltopdf.org/downloads.html\n"
                "  OR make sure Microsoft Edge is installed."
            )

        self._log(f"Input : {hdx_path}")
        self._log(f"Output: {pdf_path}")
        self._log(f"HTML->PDF method: {self.html_method}")
        self._log("")

        # ── Step 1: parse HDX ────────────────────────────
        self._log("-- Step 1 / 3  Parsing HDX file...")
        self._progress(5)
        parser = HDXParser()
        base_dir, toc = parser.parse(hdx_path, log=self._log)
        self._log(f"  Base directory : {base_dir}")
        self._log(f"  TOC entries    : {len(toc)}")

        if self._cancelled():
            raise RuntimeError("Cancelled.")

        # ── Step 2: convert HTML pages ──────────────────
        self._log("-- Step 2 / 3  Converting HTML pages to PDF...")
        self._progress(10)

        flat = flatten_toc(toc)

        seen_files = {}
        ordered    = []
        for _title, raw_file, _level in flat:
            if not raw_file:
                continue
            norm = self._normalise_file(raw_file)
            if norm not in seen_files:
                seen_files[norm] = None
                ordered.append(norm)

        # Also pick up HTML files in base_dir not listed in TOC
        all_html = (
            list(Path(base_dir).rglob("*.htm")) +
            list(Path(base_dir).rglob("*.html"))
        )
        for hp in sorted(all_html):
            rel = os.path.relpath(str(hp), base_dir).replace("\\", "/").lower()
            if rel not in seen_files:
                seen_files[rel] = None
                ordered.append(rel)

        total = len(ordered)
        self._log(f"  Pages to convert: {total}")

        with tempfile.TemporaryDirectory(prefix="hdx2pdf_") as tmp:
            pdf_dir = os.path.join(tmp, "pdfs")
            os.makedirs(pdf_dir)

            page_map       = {}
            current_page   = 1
            converted_pdfs = []

            for idx, norm in enumerate(ordered):
                if self._cancelled():
                    raise RuntimeError("Cancelled.")

                self._progress(10 + int(idx / max(total, 1) * 75))
                html_path = os.path.join(base_dir, norm.replace("/", os.sep))
                if not os.path.isfile(html_path):
                    continue

                out_pdf = os.path.join(pdf_dir, f"{idx:05d}.pdf")
                ok = self._html_to_pdf(html_path, out_pdf)
                if ok:
                    try:
                        doc = fitz.open(out_pdf)
                        pc  = len(doc)
                        doc.close()
                    except Exception:
                        pc = 1
                    page_map[norm] = (current_page, pc)
                    converted_pdfs.append(out_pdf)
                    current_page += pc
                    self._log(f"  [{idx+1}/{total}] {norm}")
                else:
                    self._log(f"  [{idx+1}/{total}] FAILED: {norm}")

            if not converted_pdfs:
                raise RuntimeError("No pages were successfully converted.")

            if self._cancelled():
                raise RuntimeError("Cancelled.")

            # ── Step 3: merge + bookmarks ────────────────
            self._log("-- Step 3 / 3  Merging PDF and adding bookmarks...")
            self._progress(88)

            merged = fitz.open()
            for p in converted_pdfs:
                src = fitz.open(p)
                merged.insert_pdf(src)
                src.close()

            pdf_toc = []
            for title, raw_file, level in flat:
                if raw_file:
                    norm = self._normalise_file(raw_file)
                    if norm in page_map:
                        page_start, _ = page_map[norm]
                        pdf_toc.append([level + 1, title, page_start])
                else:
                    pdf_toc.append([level + 1, title, 1])

            if pdf_toc:
                merged.set_toc(pdf_toc)
                self._log(f"  Bookmarks added: {len(pdf_toc)}")

            # Apply page range (select() auto-updates the TOC)
            total_pages = len(merged)
            if page_from is not None or page_to is not None:
                p0 = max(0, (page_from or 1) - 1)
                p1 = min(total_pages, page_to or total_pages)
                if 0 <= p0 < p1 <= total_pages:
                    merged.select(list(range(p0, p1)))
                    self._log(f"  Page range applied: {p0+1}–{p1} of {total_pages}")
                else:
                    raise RuntimeError(
                        f"Page range {page_from}–{page_to} is outside "
                        f"the document ({total_pages} pages)."
                    )

            # Stamp page numbers if requested
            if add_page_numbers:
                _add_page_numbers(merged)
                self._log("  Page numbers stamped.")

            os.makedirs(os.path.dirname(os.path.abspath(pdf_path)), exist_ok=True)
            merged.save(pdf_path, garbage=4, deflate=True)
            page_count = len(merged)
            merged.close()

            self._progress(100)
            self._log("")
            self._log(f"Done!  {page_count} pages  ->  {pdf_path}")

    # ── helpers ─────────────────────────────────────────
    def _normalise_file(self, raw):
        p = unquote(raw).replace("\\", "/").split("#")[0].strip()
        return p.lower()

    def _html_to_pdf(self, html_path, pdf_path):
        try:
            if self.html_method == "wkhtmltopdf":
                return html_to_pdf_wkhtmltopdf(html_path, pdf_path, self.wk_exe)
            elif self.html_method == "edge":
                return html_to_pdf_edge(html_path, pdf_path, self.edge_exe)
            elif self.html_method == "chrome":
                return html_to_pdf_chrome(html_path, pdf_path, self.chrome_exe)
        except Exception as e:
            self._log(f"    Error: {e}")
        return False


# ═══════════════════════════════════════════════════════════
#  GUI
# ═══════════════════════════════════════════════════════════

DARK_BG  = "#1e1e2e"
PANEL_BG = "#2a2a3e"
ACCENT   = "#7c6af7"
TEXT_FG  = "#cdd6f4"
MUTED    = "#6c7086"
OK_COLOR = "#a6e3a1"
ERR_COLOR = "#f38ba8"


class App(tk.Tk):

    def __init__(self, preload_chm=""):
        super().__init__()
        self.title("CHM / HDX → PDF Converter")
        self.geometry("780x640")
        self.minsize(640, 560)
        self.configure(bg=DARK_BG)
        self._cancel_flag = False
        self._worker = None

        self._style()
        self._build()
        self._check_env()

        if preload_chm:
            self.chm_var.set(preload_chm)
            default_out = str(Path(preload_chm).with_suffix(".pdf"))
            self.pdf_var.set(default_out)

    # ── styling ────────────────────────────────────────
    def _style(self):
        s = ttk.Style(self)
        s.theme_use("clam")
        s.configure(".", background=DARK_BG, foreground=TEXT_FG, font=("Segoe UI", 10))
        s.configure("TFrame", background=DARK_BG)
        s.configure("TLabel", background=DARK_BG, foreground=TEXT_FG)
        s.configure("TLabelframe", background=PANEL_BG, foreground=TEXT_FG)
        s.configure("TLabelframe.Label", background=PANEL_BG, foreground=ACCENT, font=("Segoe UI", 9, "bold"))
        s.configure("TEntry", fieldbackground="#313244", foreground=TEXT_FG, insertcolor=TEXT_FG, borderwidth=0)
        s.configure("TCombobox", fieldbackground="#313244", foreground=TEXT_FG, selectbackground=ACCENT)
        s.map("TCombobox", fieldbackground=[("readonly", "#313244")])
        s.configure("TButton", background="#45475a", foreground=TEXT_FG, borderwidth=0, focusthickness=0)
        s.map("TButton",
              background=[("active", "#585b70"), ("disabled", "#313244")],
              foreground=[("disabled", MUTED)])
        s.configure("Accent.TButton", background=ACCENT, foreground="white")
        s.map("Accent.TButton", background=[("active", "#9b8bf8"), ("disabled", "#313244")])
        s.configure("TProgressbar", troughcolor="#313244", background=ACCENT, thickness=8)

    # ── layout ─────────────────────────────────────────
    def _build(self):
        root = ttk.Frame(self, padding=12)
        root.pack(fill=tk.BOTH, expand=True)

        # ─ title
        title = tk.Label(root, text="CHM / HDX  →  PDF  Converter",
                         bg=DARK_BG, fg=ACCENT,
                         font=("Segoe UI", 15, "bold"))
        title.pack(anchor="w", pady=(0, 10))

        # ─ file rows
        file_frame = ttk.LabelFrame(root, text="Files", padding=8)
        file_frame.pack(fill=tk.X, pady=4)
        file_frame.columnconfigure(1, weight=1)

        self.chm_var = tk.StringVar()
        self.pdf_var = tk.StringVar()

        ttk.Label(file_frame, text="Input file:").grid(row=0, column=0, sticky="w", padx=(0,6))
        ttk.Entry(file_frame, textvariable=self.chm_var).grid(row=0, column=1, sticky="ew")
        ttk.Button(file_frame, text="Browse…", command=self._browse_chm).grid(row=0, column=2, padx=(6,0))

        ttk.Label(file_frame, text="Output PDF:").grid(row=1, column=0, sticky="w", padx=(0,6), pady=(6,0))
        ttk.Entry(file_frame, textvariable=self.pdf_var).grid(row=1, column=1, sticky="ew", pady=(6,0))
        ttk.Button(file_frame, text="Browse…", command=self._browse_pdf).grid(row=1, column=2, padx=(6,0), pady=(6,0))

        # ─ options row
        opt_frame = ttk.LabelFrame(root, text="Options", padding=8)
        opt_frame.pack(fill=tk.X, pady=4)

        ttk.Label(opt_frame, text="HTML→PDF engine:").pack(side=tk.LEFT)
        self.method_var = tk.StringVar(value="auto")
        cb = ttk.Combobox(opt_frame, textvariable=self.method_var,
                          values=["auto", "edge", "wkhtmltopdf", "chrome"],
                          width=14, state="readonly")
        cb.pack(side=tk.LEFT, padx=8)

        self.add_pgnum_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(opt_frame, text="Add page numbers",
                        variable=self.add_pgnum_var).pack(side=tk.LEFT, padx=(16, 0))

        self.status_lbl = ttk.Label(opt_frame, text="", foreground=MUTED)
        self.status_lbl.pack(side=tk.RIGHT)

        # ─ export range
        range_frame = ttk.LabelFrame(root, text="Export Range", padding=8)
        range_frame.pack(fill=tk.X, pady=4)

        self.range_mode = tk.StringVar(value="whole")
        ttk.Radiobutton(range_frame, text="Whole file",
                        variable=self.range_mode, value="whole",
                        command=self._on_range_mode).pack(side=tk.LEFT)
        ttk.Radiobutton(range_frame, text="Page range:",
                        variable=self.range_mode, value="range",
                        command=self._on_range_mode).pack(side=tk.LEFT, padx=(20, 0))

        ttk.Label(range_frame, text="From").pack(side=tk.LEFT, padx=(8, 3))
        self.range_from_var = tk.StringVar()
        self.range_from_entry = ttk.Entry(range_frame,
                                          textvariable=self.range_from_var, width=6)
        self.range_from_entry.pack(side=tk.LEFT)

        ttk.Label(range_frame, text="To").pack(side=tk.LEFT, padx=(8, 3))
        self.range_to_var = tk.StringVar()
        self.range_to_entry = ttk.Entry(range_frame,
                                        textvariable=self.range_to_var, width=6)
        self.range_to_entry.pack(side=tk.LEFT)

        self._on_range_mode()   # set initial disabled state

        # ─ progress
        prog_frame = ttk.LabelFrame(root, text="Progress", padding=8)
        prog_frame.pack(fill=tk.X, pady=4)

        self.progress_var = tk.IntVar()
        self.pbar = ttk.Progressbar(prog_frame, variable=self.progress_var, maximum=100)
        self.pbar.pack(fill=tk.X)

        # ─ log
        log_frame = ttk.LabelFrame(root, text="Log", padding=6)
        log_frame.pack(fill=tk.BOTH, expand=True, pady=4)

        self.log_box = tk.Text(
            log_frame,
            height=10, bg="#11111b", fg=TEXT_FG,
            insertbackground=TEXT_FG, relief=tk.FLAT,
            font=("Consolas", 9), wrap=tk.WORD,
        )
        scroll = ttk.Scrollbar(log_frame, command=self.log_box.yview)
        self.log_box.configure(yscrollcommand=scroll.set)
        self.log_box.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scroll.pack(side=tk.RIGHT, fill=tk.Y)

        # coloured tags
        self.log_box.tag_config("ok",  foreground=OK_COLOR)
        self.log_box.tag_config("err", foreground=ERR_COLOR)
        self.log_box.tag_config("hdr", foreground=ACCENT, font=("Consolas", 9, "bold"))

        # ─ buttons
        btn_frame = ttk.Frame(root)
        btn_frame.pack(fill=tk.X, pady=(4, 0))

        ttk.Button(btn_frame, text="Clear Log", command=self._clear_log).pack(side=tk.LEFT)
        self.cancel_btn = ttk.Button(btn_frame, text="Cancel", command=self._cancel, state="disabled")
        self.cancel_btn.pack(side=tk.RIGHT, padx=(6, 0))
        self.convert_btn = ttk.Button(btn_frame, text="  Convert  ", style="Accent.TButton",
                                      command=self._start)
        self.convert_btn.pack(side=tk.RIGHT)

    # ── environment check ──────────────────────────────
    def _check_env(self):
        issues = []
        if not PYMUPDF_OK:
            issues.append(("err", "PyMuPDF missing - run: pip install PyMuPDF"))

        conv = CHMtoPDFConverter()
        if conv.html_method:
            self._log("CHM extractor  : Windows ITSS COM (built-in)", "ok")
            self._log("HDX extractor  : direct file access (built-in)", "ok")
            self._log(f"HTML->PDF engine: {conv.html_method}", "ok")
        else:
            issues.append(("err", "No HTML->PDF engine found. Install wkhtmltopdf or Edge."))

        for tag, msg in issues:
            self._log("WARNING: " + msg, tag)

        if not issues:
            self._log("All checks passed. Ready (CHM and HDX supported).", "ok")

    # ── range toggle ───────────────────────────────────
    def _on_range_mode(self):
        state = "normal" if self.range_mode.get() == "range" else "disabled"
        self.range_from_entry.config(state=state)
        self.range_to_entry.config(state=state)

    # ── file browsing ──────────────────────────────────
    def _browse_chm(self):
        p = filedialog.askopenfilename(
            title="Open CHM or HDX file",
            filetypes=[
                ("Help Files", "*.chm *.hdx"),
                ("CHM Help Files", "*.chm"),
                ("HDX Help Files", "*.hdx"),
                ("All files", "*.*"),
            ],
        )
        if p:
            self.chm_var.set(p)
            if not self.pdf_var.get():
                self.pdf_var.set(str(Path(p).with_suffix(".pdf")))

    def _browse_pdf(self):
        p = filedialog.asksaveasfilename(
            title="Save PDF as",
            defaultextension=".pdf",
            filetypes=[("PDF files", "*.pdf"), ("All files", "*.*")],
        )
        if p:
            self.pdf_var.set(p)

    # ── conversion ─────────────────────────────────────
    def _start(self):
        chm = self.chm_var.get().strip()
        pdf = self.pdf_var.get().strip()
        if not chm or not os.path.isfile(chm):
            messagebox.showerror("Error", "Please select a valid .chm or .hdx file.")
            return
        if not pdf:
            messagebox.showerror("Error", "Please specify an output PDF path.")
            return

        # Validate page range fields
        page_from = page_to = None
        if self.range_mode.get() == "range":
            pf = self.range_from_var.get().strip()
            pt = self.range_to_var.get().strip()
            try:
                page_from = int(pf) if pf else None
                page_to   = int(pt) if pt else None
            except ValueError:
                messagebox.showerror("Error", "Page range values must be whole numbers.")
                return
            if (page_from is not None and page_from < 1) or \
               (page_to   is not None and page_to   < 1):
                messagebox.showerror("Error", "Page numbers must be 1 or greater.")
                return
            if page_from and page_to and page_from > page_to:
                messagebox.showerror("Error", "'From' page must be ≤ 'To' page.")
                return

        self._cancel_flag = False
        self.convert_btn.config(state="disabled")
        self.cancel_btn.config(state="normal")
        self.progress_var.set(0)
        self._set_status("Converting…")

        self._worker = threading.Thread(
            target=self._work,
            args=(chm, pdf, self.add_pgnum_var.get(), page_from, page_to),
            daemon=True,
        )
        self._worker.start()

    def _work(self, chm, pdf, add_page_numbers=False, page_from=None, page_to=None):
        method = self.method_var.get()
        ext    = Path(chm).suffix.lower()
        try:
            if ext == ".hdx":
                conv = HDXtoPDFConverter(
                    log=self._log_safe,
                    progress=self._prog_safe,
                    cancelled=lambda: self._cancel_flag,
                )
            else:
                conv = CHMtoPDFConverter(
                    log=self._log_safe,
                    progress=self._prog_safe,
                    cancelled=lambda: self._cancel_flag,
                )
            # Override method if user picked explicitly
            if method != "auto":
                exe = {"edge": conv.edge_exe, "chrome": conv.chrome_exe,
                       "wkhtmltopdf": conv.wk_exe}.get(method)
                if exe:
                    conv.html_method = method
                else:
                    self._log_safe(f"WARNING: {method} not found, using {conv.html_method} instead.", "err")

            conv.convert(chm, pdf,
                         add_page_numbers=add_page_numbers,
                         page_from=page_from,
                         page_to=page_to)
            self.after(0, lambda: messagebox.showinfo("Done", f"PDF saved:\n{pdf}"))
            self._set_status_safe("Done.")
        except RuntimeError as e:
            msg = str(e)
            self._log_safe(msg, "err")
            self.after(0, lambda: messagebox.showerror("Error", msg))
            self._set_status_safe("Failed.")
        except Exception as e:
            self._log_safe(f"Unexpected error: {e}", "err")
            self.after(0, lambda: messagebox.showerror("Error", f"Unexpected error:\n{e}"))
            self._set_status_safe("Failed.")
        finally:
            self.after(0, self._done)

    def _cancel(self):
        self._cancel_flag = True
        self._set_status("Cancelling…")
        self.cancel_btn.config(state="disabled")

    def _done(self):
        self.convert_btn.config(state="normal")
        self.cancel_btn.config(state="disabled")

    # ── log helpers ────────────────────────────────────
    def _log(self, msg, tag=""):
        self.log_box.insert(tk.END, msg + "\n", tag)
        self.log_box.see(tk.END)
        self.update_idletasks()

    def _clear_log(self):
        self.log_box.delete("1.0", tk.END)

    def _log_safe(self, msg, tag=""):
        self.after(0, lambda: self._log(msg, tag))

    def _prog_safe(self, v):
        self.after(0, lambda: self.progress_var.set(v))

    def _set_status(self, txt):
        self.status_lbl.config(text=txt)

    def _set_status_safe(self, txt):
        self.after(0, lambda: self._set_status(txt))


# ═══════════════════════════════════════════════════════════
#  ENTRY POINT
# ═══════════════════════════════════════════════════════════

def _safe_print(msg, tag=""):
    """Print that won't crash on Windows consoles with narrow code pages."""
    try:
        print(msg)
    except UnicodeEncodeError:
        print(msg.encode(sys.stdout.encoding or "ascii", errors="replace").decode(sys.stdout.encoding or "ascii"))


def cli_convert(input_path, pdf_path,
                add_page_numbers=False, page_from=None, page_to=None):
    """Non-GUI conversion for scripting / CI use. Supports .chm and .hdx."""
    _safe_print(f"Converting {input_path} -> {pdf_path}")
    ext = Path(input_path).suffix.lower()
    if ext == ".hdx":
        conv = HDXtoPDFConverter(
            log=_safe_print,
            progress=lambda v: print(f"  {v}%", end="\r"),
        )
    else:
        conv = CHMtoPDFConverter(
            log=_safe_print,
            progress=lambda v: print(f"  {v}%", end="\r"),
        )
    conv.convert(input_path, pdf_path,
                 add_page_numbers=add_page_numbers,
                 page_from=page_from,
                 page_to=page_to)
    print()


if __name__ == "__main__":
    args = sys.argv[1:]
    if len(args) >= 2:
        # CLI mode: python chm2pdf.py input.chm output.pdf
        try:
            cli_convert(args[0], args[1])
        except Exception as e:
            print(f"Error: {e}", file=sys.stderr)
            sys.exit(1)
    else:
        # GUI mode
        app = App(preload_chm=args[0] if args else "")
        app.mainloop()
