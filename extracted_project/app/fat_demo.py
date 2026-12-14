"""Start two isolated workstation processes with their own HMI, MMS port and data directory."""
import os
import subprocess
import sys
import time
import urllib.request
import json
from pathlib import Path
from configuration import APP,PRODUCT,configure_node,profile_dir
from desktop import open_window,report

def health(port):
    op=urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with op.open("http://127.0.0.1:"+str(port)+"/api/health",timeout=.4) as r:
            j=json.load(r)
            return j.get("product")==PRODUCT and j.get("demo") is True
    except (OSError,ValueError):return False

def main():
    try:
        base=profile_dir().parent/"PairFAT-02";share=base/"arbitration";share.mkdir(parents=True,exist_ok=True)
        for role,port,mms in (("OISERVM",18870,18202),("OISERVR",18871,18203)):
            prof=base/role;configure_node(prof,role,share,True)
            if not health(port):
                with (prof/"startup.log").open("ab") as f:
                    subprocess.Popen([str(APP.parent/"runtime"/"pythonw.exe"),str(APP/"server.py"),"--state",str(prof),"--http-port",str(port),"--mms-port",str(mms)],
                       stdin=subprocess.DEVNULL,stdout=f,stderr=f,creationflags=subprocess.CREATE_NEW_PROCESS_GROUP|subprocess.CREATE_NO_WINDOW)
                for _ in range(70):
                    if health(port):break
                    time.sleep(.18)
                else:raise RuntimeError("FAT node could not start. Review "+str(prof/"startup.log"))
            open_window("http://127.0.0.1:"+str(port),prof)
    except Exception as exc:report(exc)
