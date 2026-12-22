"""Windows DPAPI, current-user scope. No plaintext cookie files or saved passwords."""
import ctypes
import json
import os
from ctypes import wintypes
from pathlib import Path

class Blob(ctypes.Structure):
    _fields_ = [('size',wintypes.DWORD),('data',ctypes.POINTER(ctypes.c_byte))]

def protect(data, decrypt=False):
    if os.name!='nt': raise RuntimeError('Autenticação persistente exige Windows DPAPI')
    crypt = ctypes.WinDLL('crypt32',use_last_error=True)
    kernel = ctypes.WinDLL('kernel32',use_last_error=True)
    buf = ctypes.create_string_buffer(data)
    source = Blob(len(data),ctypes.cast(buf,ctypes.POINTER(ctypes.c_byte)))
    target = Blob()
    fn = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    fn.argtypes=[ctypes.POINTER(Blob),ctypes.c_void_p,ctypes.c_void_p,ctypes.c_void_p,ctypes.c_void_p,wintypes.DWORD,ctypes.POINTER(Blob)]
    fn.restype=wintypes.BOOL
    kernel.LocalFree.argtypes=[ctypes.c_void_p]
    kernel.LocalFree.restype=ctypes.c_void_p
    if not fn(ctypes.byref(source),None,None,None,None,1,ctypes.byref(target)):
        raise ctypes.WinError(ctypes.get_last_error())
    try: return ctypes.string_at(target.data,target.size)
    finally: kernel.LocalFree(target.data)

def save_state(path, state):
    path=Path(path)
    path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_suffix('.tmp')
    tmp.write_bytes(protect(json.dumps(state).encode()))
    tmp.replace(path)

def load_state(path):
    path=Path(path)
    return json.loads(protect(path.read_bytes(),decrypt=True)) if path.exists() else None

