"""Check HHC structure and test BS4 parser."""
import sys, os, tempfile
from pathlib import Path

# Re-extract the WinRAR CHM to a known location
sys.argv = ['chm2pdf.py']
import ctypes, ctypes.wintypes as wt
HRESULT = ctypes.c_long

class GUID(ctypes.Structure):
    _fields_=[('D1',wt.DWORD),('D2',wt.WORD),('D3',wt.WORD),('D4',ctypes.c_ubyte*8)]
    @classmethod
    def from_str(cls,s):
        s=s.strip('{}').replace('-','')
        g=cls(); g.D1=int(s[:8],16); g.D2=int(s[8:12],16); g.D3=int(s[12:16],16)
        g.D4=(ctypes.c_ubyte*8)(*[int(s[16+i*2:18+i*2],16) for i in range(8)])
        return g

CLSID_ITS=GUID.from_str('{5D02926A-212E-11D0-9DF9-00A0C922E6EC}')
IID_ITS  =GUID.from_str('{88CC31DE-27AB-11D0-9DF9-00A0C922E6EC}')
STGM_READ=0; STGM_SHARE_DENY_WRITE=0x20

ole32=ctypes.windll.ole32; ole32.CoInitialize(None)
its=ctypes.c_void_p()
ole32.CoCreateInstance(ctypes.byref(CLSID_ITS),None,1,ctypes.byref(IID_ITS),ctypes.byref(its))

def vtbl(obj_ptr, slot, ret, *args):
    proto=ctypes.WINFUNCTYPE(ret,ctypes.c_void_p,*args)
    vt=ctypes.cast(ctypes.c_void_p.from_address(obj_ptr).value, ctypes.POINTER(ctypes.c_void_p))
    return proto(vt[slot])

stgopen=vtbl(its.value,7,HRESULT,ctypes.c_wchar_p,ctypes.c_void_p,wt.DWORD,ctypes.c_void_p,wt.DWORD,ctypes.POINTER(ctypes.c_void_p))
stg=ctypes.c_void_p()
CHM = r"C:\Program Files\WinRAR\WinRAR.chm"
stgopen(its.value,CHM,None,STGM_READ|STGM_SHARE_DENY_WRITE,None,0,ctypes.byref(stg))

def read_stream(stg_p, name):
    openstm=vtbl(stg_p,4,HRESULT,ctypes.c_wchar_p,ctypes.c_void_p,wt.DWORD,wt.DWORD,ctypes.POINTER(ctypes.c_void_p))
    stm=ctypes.c_void_p()
    if openstm(stg_p,name,None,STGM_READ|STGM_SHARE_DENY_WRITE,0,ctypes.byref(stm)) != 0: return None
    if not stm.value: return None
    rfn=vtbl(stm.value,3,HRESULT,ctypes.c_void_p,wt.ULONG,ctypes.POINTER(wt.ULONG))
    rel=vtbl(stm.value,2,wt.ULONG)
    data=b''
    while True:
        buf=ctypes.create_string_buffer(65536); n=wt.ULONG(0)
        hr=rfn(stm.value,buf,65536,ctypes.byref(n))
        if n.value==0: break
        data+=bytes(buf.raw[:n.value])
        if hr==1: break
    rel(stm.value)
    return data

# List all top-level files to find the HHC
class FT(ctypes.Structure):
    _fields_=[('lo',wt.DWORD),('hi',wt.DWORD)]
class STATSTG(ctypes.Structure):
    _fields_=[('pwcsName',ctypes.c_void_p),('type_',wt.DWORD),('_pad',wt.DWORD),
              ('cbLo',wt.DWORD),('cbHi',wt.DWORD),('mt',FT),('ct',FT),('at',FT),
              ('grfMode',wt.DWORD),('grfLocks',wt.DWORD),('clsid',GUID),
              ('grfState',wt.DWORD),('reserved',wt.DWORD)]
ole32.CoTaskMemFree.argtypes=[ctypes.c_void_p]

enum_fn=vtbl(stg.value,11,HRESULT,wt.DWORD,ctypes.c_void_p,wt.DWORD,ctypes.POINTER(ctypes.c_void_p))
ep=ctypes.c_void_p()
enum_fn(stg.value,0,None,0,ctypes.byref(ep))
nxt=vtbl(ep.value,3,HRESULT,wt.ULONG,ctypes.POINTER(STATSTG),ctypes.POINTER(wt.ULONG))
rel=vtbl(ep.value,2,wt.ULONG)

print("Top-level files in WinRAR.chm:")
hhc_name = None
while True:
    stat=STATSTG(); fetched=wt.ULONG(0)
    if nxt(ep.value,1,ctypes.byref(stat),ctypes.byref(fetched)) != 0 or fetched.value==0: break
    name='' if not stat.pwcsName else ctypes.wstring_at(stat.pwcsName)
    if stat.pwcsName: ole32.CoTaskMemFree(stat.pwcsName)
    size=stat.cbLo+(stat.cbHi<<32)
    print(f"  {name:40s} {size:8d}")
    if name.lower().endswith('.hhc'):
        hhc_name = name
rel(ep.value)

if hhc_name:
    print(f"\nFound HHC: {hhc_name}")
    data = read_stream(stg.value, hhc_name)
    if data:
        # Try different encodings
        for enc in ('utf-8-sig','utf-8','cp1252','latin-1'):
            try:
                content = data.decode(enc)
                print(f"Decoded with {enc}, length={len(content)}")
                # Count sitemap objects
                import re
                items = re.findall(r'<param[^>]+name=["\']Local["\']', content, re.I)
                print(f"Local param count (pages): {len(items)}")
                print("First 500 chars:")
                print(content[:500].encode('ascii','replace').decode('ascii'))
                break
            except: pass
