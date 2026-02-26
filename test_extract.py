"""Quick test of COM-based CHM extraction."""
import ctypes, ctypes.wintypes as wt, os, tempfile
HRESULT = ctypes.c_long
import sys

CHM = sys.argv[1] if len(sys.argv) > 1 else os.path.join(tempfile.gettempdir(), 'test_odbcjet.chm')
OUT = sys.argv[2] if len(sys.argv) > 2 else os.path.join(tempfile.gettempdir(), 'chm_extract_test')
os.makedirs(OUT, exist_ok=True)

class GUID(ctypes.Structure):
    _fields_ = [('D1', wt.DWORD), ('D2', wt.WORD), ('D3', wt.WORD), ('D4', ctypes.c_ubyte * 8)]
    @classmethod
    def from_str(cls, s):
        s = s.strip('{}').replace('-', '')
        g = cls()
        g.D1 = int(s[:8], 16); g.D2 = int(s[8:12], 16); g.D3 = int(s[12:16], 16)
        g.D4 = (ctypes.c_ubyte * 8)(*[int(s[16 + i * 2:18 + i * 2], 16) for i in range(8)])
        return g

CLSID_ITS = GUID.from_str('{5D02926A-212E-11D0-9DF9-00A0C922E6EC}')
IID_ITS   = GUID.from_str('{88CC31DE-27AB-11D0-9DF9-00A0C922E6EC}')
STGM_READ = 0; STGM_SHARE_DENY_WRITE = 0x20
STGTY_STORAGE = 1

ole32 = ctypes.windll.ole32
ole32.CoInitialize(None)
ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]

itstorage = ctypes.c_void_p()
ole32.CoCreateInstance(ctypes.byref(CLSID_ITS), None, 1, ctypes.byref(IID_ITS), ctypes.byref(itstorage))

def vtbl(obj_ptr, slot, ret, *args):
    proto = ctypes.WINFUNCTYPE(ret, ctypes.c_void_p, *args)
    vt = ctypes.cast(ctypes.c_void_p.from_address(obj_ptr).value, ctypes.POINTER(ctypes.c_void_p))
    return proto(vt[slot])

stgopen = vtbl(itstorage.value, 7, HRESULT,
               ctypes.c_wchar_p, ctypes.c_void_p, wt.DWORD,
               ctypes.c_void_p, wt.DWORD, ctypes.POINTER(ctypes.c_void_p))
stg = ctypes.c_void_p()
hr = stgopen(itstorage.value, CHM, None, STGM_READ | STGM_SHARE_DENY_WRITE, None, 0, ctypes.byref(stg))
if hr != 0 or not stg.value:
    print(f"Failed to open CHM: 0x{hr & 0xFFFFFFFF:08X}")
    sys.exit(1)
print(f"Opened: {CHM}")

class FT(ctypes.Structure):
    _fields_ = [('lo', wt.DWORD), ('hi', wt.DWORD)]

class STATSTG(ctypes.Structure):
    _fields_ = [
        ('pwcsName', ctypes.c_void_p), ('type_', wt.DWORD), ('_pad', wt.DWORD),
        ('cbLo', wt.DWORD), ('cbHi', wt.DWORD),
        ('mt', FT), ('ct', FT), ('at', FT),
        ('grfMode', wt.DWORD), ('grfLocks', wt.DWORD),
        ('clsid', GUID), ('grfState', wt.DWORD), ('reserved', wt.DWORD),
    ]

def read_stream(stg_p, name):
    openstm = vtbl(stg_p, 4, HRESULT,
                   ctypes.c_wchar_p, ctypes.c_void_p, wt.DWORD, wt.DWORD,
                   ctypes.POINTER(ctypes.c_void_p))
    stm = ctypes.c_void_p()
    if openstm(stg_p, name, None, STGM_READ | STGM_SHARE_DENY_WRITE, 0, ctypes.byref(stm)) != 0:
        return None
    if not stm.value:
        return None
    rfn = vtbl(stm.value, 3, HRESULT, ctypes.c_void_p, wt.ULONG, ctypes.POINTER(wt.ULONG))
    rel = vtbl(stm.value, 2, wt.ULONG)
    data = b''
    while True:
        buf = ctypes.create_string_buffer(65536)
        n = wt.ULONG(0)
        hr2 = rfn(stm.value, buf, 65536, ctypes.byref(n))
        if n.value == 0:
            break
        data += bytes(buf.raw[:n.value])
        if hr2 == 1:  # S_FALSE = no more data
            break
    rel(stm.value)
    return data

def extract_all(stg_p, prefix=''):
    enum_fn = vtbl(stg_p, 11, HRESULT, wt.DWORD, ctypes.c_void_p, wt.DWORD,
                   ctypes.POINTER(ctypes.c_void_p))
    ep = ctypes.c_void_p()
    if enum_fn(stg_p, 0, None, 0, ctypes.byref(ep)) != 0 or not ep.value:
        return
    nxt = vtbl(ep.value, 3, HRESULT, wt.ULONG, ctypes.POINTER(STATSTG), ctypes.POINTER(wt.ULONG))
    rel = vtbl(ep.value, 2, wt.ULONG)
    while True:
        stat = STATSTG()
        fetched = wt.ULONG(0)
        hr3 = nxt(ep.value, 1, ctypes.byref(stat), ctypes.byref(fetched))
        if fetched.value == 0:
            break
        name = '?' if not stat.pwcsName else ctypes.wstring_at(stat.pwcsName)
        if stat.pwcsName:
            ole32.CoTaskMemFree(stat.pwcsName)
        full = prefix + name

        if stat.type_ == STGTY_STORAGE:
            sub = ctypes.c_void_p()
            opensub = vtbl(stg_p, 6, HRESULT,
                           ctypes.c_wchar_p, ctypes.c_void_p, wt.DWORD,
                           ctypes.c_void_p, wt.DWORD, ctypes.POINTER(ctypes.c_void_p))
            if opensub(stg_p, name, None, STGM_READ | STGM_SHARE_DENY_WRITE, None, 0, ctypes.byref(sub)) == 0:
                extract_all(sub.value, full + '/')
        else:
            # Skip internal CHM system files
            if not name.startswith(('#', '$')):
                data = read_stream(stg_p, name)
                if data is not None:
                    dest = os.path.join(OUT, full.replace('/', os.sep))
                    os.makedirs(os.path.dirname(dest), exist_ok=True)
                    with open(dest, 'wb') as f:
                        f.write(data)
    rel(ep.value)

extract_all(stg.value)

extracted = []
for r, d, files in os.walk(OUT):
    for f in files:
        extracted.append(os.path.join(r, f))

print(f"Extracted {len(extracted)} files to {OUT}")
hhc = [f for f in extracted if f.lower().endswith('.hhc')]
htm = [f for f in extracted if f.lower().endswith(('.htm', '.html'))]
print(f"HHC: {len(hhc)},  HTML: {len(htm)}")
for f in hhc:
    print(f"  TOC: {os.path.relpath(f, OUT)}")
for f in htm[:10]:
    print(f"  HTML: {os.path.relpath(f, OUT)}")
