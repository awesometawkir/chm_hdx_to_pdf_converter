"""Test the new depth-tracking HHC parser."""
import sys, os, re, tempfile, glob
sys.stdout.reconfigure(encoding='utf-8')

# ── inline the parser (copy from chm2pdf.py) ──────────────────────
class HHCParser:
    def parse_file(self, path):
        content = self._read_any_encoding(path)
        return self.parse_content(content)

    def parse_content(self, content):
        return self._depth_parse(content)

    def _depth_parse(self, content):
        toc = []
        ul_depth = 0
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
            else:
                if tag == 'ul':
                    ul_depth = max(0, ul_depth - 1)
                elif tag == 'object' and in_sitemap:
                    if cur_name is not None:
                        level = max(0, ul_depth - 1)
                        toc.append({'title': cur_name, 'file': cur_local or '',
                                    'level': level, 'children': []})
                    in_sitemap = False
                    cur_name = cur_local = None
        return toc

    @staticmethod
    def _attr(attrs, name):
        m = re.search(
            r'\b' + re.escape(name) + r'\s*=\s*(?:"([^"]*)"|\'([^\']*)\'|([^\s>]*))',
            attrs, re.I,
        )
        if m:
            return m.group(1) if m.group(1) is not None else (
                   m.group(2) if m.group(2) is not None else m.group(3))
        return None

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
# ──────────────────────────────────────────────────────────────────

parser = HHCParser()

# Find HHC files in temp dirs
tmp = tempfile.gettempdir()
hhc_files = []
for root, dirs, files in os.walk(tmp):
    for f in files:
        if f.lower().endswith('.hhc'):
            hhc_files.append(os.path.join(root, f))

if not hhc_files:
    print("No HHC files found in temp. Run a conversion first to extract CHM.")
    sys.exit(1)

for hhc_path in hhc_files:
    print(f"\n=== {os.path.basename(hhc_path)} ===")
    print(f"    path: {hhc_path}")
    toc = parser.parse_file(hhc_path)
    print(f"    Total TOC entries: {len(toc)}")
    if toc:
        lvls = {}
        for e in toc:
            lvls[e['level']] = lvls.get(e['level'], 0) + 1
        for l in sorted(lvls):
            print(f"    level {l}: {lvls[l]} entries")
        print("    First 5 entries:")
        for e in toc[:5]:
            print(f"      [{e['level']}] {e['title']!r} -> {e['file']!r}")
