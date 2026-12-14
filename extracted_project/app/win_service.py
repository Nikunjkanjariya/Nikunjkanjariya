"""Windows Service Control Manager entry point for the station server process."""
import ctypes as C
from ctypes import wintypes as W
from pathlib import Path
import sys
import threading
import traceback
from configuration import machine_profile
from server import serve

NAME="KangsiyaliStationHMI"

def main():
    api=C.WinDLL("advapi32",use_last_error=True)
    done=threading.Event()
    class Status(C.Structure):
        _fields_=[(n,W.DWORD) for n in ("serviceType","currentState","controls","win32Exit","serviceExit","checkpoint","waitHint")]
    Control=C.WINFUNCTYPE(W.DWORD,W.DWORD,W.DWORD,C.c_void_p,C.c_void_p)
    ServiceMain=C.WINFUNCTYPE(None,W.DWORD,C.POINTER(W.LPWSTR))
    class Entry(C.Structure):
        _fields_=[("name",W.LPWSTR),("main",ServiceMain)]
    register=api.RegisterServiceCtrlHandlerExW
    register.argtypes=[W.LPCWSTR,Control,C.c_void_p];register.restype=C.c_void_p
    set_status=api.SetServiceStatus;set_status.argtypes=[C.c_void_p,C.POINTER(Status)];set_status.restype=W.BOOL
    start=api.StartServiceCtrlDispatcherW;start.argtypes=[C.POINTER(Entry)];start.restype=W.BOOL
    handle=None;last=Status();guard=threading.RLock()
    def status(state,error=0,wait=0):
        nonlocal last
        with guard:
            checkpoint=last.checkpoint+1 if state in (2,3) else 0
            last=Status(0x10,state,0x05 if state==4 else 0,1066 if error else 0,error,checkpoint,wait)
            if handle:set_status(handle,C.byref(last))
    @Control
    def handler(code,event_type,data,context):
        if code in (1,5):
            status(3,wait=30000);done.set();return 0
        if code==4:
            with guard:set_status(handle,C.byref(last))
            return 0
        return 120
    @ServiceMain
    def service_main(argc,argv):
        nonlocal handle
        handle=register(NAME,handler,None)
        if not handle:return
        status(2,wait=30000)
        error=0
        def ready():
            if not done.is_set():status(4)
        try:serve(machine_profile(),stop=done,ready=ready,service_mode=True)
        except BaseException:
            error=1
            try:
                with (machine_profile()/"service-error.log").open("a",encoding="utf-8") as f:traceback.print_exc(file=f)
            except OSError:pass
        finally:status(1,error)
    entries=(Entry*2)()
    entries[0]=Entry(NAME,service_main)
    if not start(entries):raise C.WinError(C.get_last_error())

if __name__=="__main__":main()
