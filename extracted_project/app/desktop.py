"""Windows HMI and standalone server entry points."""
import ctypes
import json
import os
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path
from server import APP, HTTP_PORT, PRODUCT, profile_dir, serve

URL=f"http://127.0.0.1:{HTTP_PORT}"
ROOT=APP.parent

def available():
    try:
        # A station PC may have a system proxy. Loopback always connects directly.
        opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(URL+"/api/health",timeout=.5) as r:return json.load(r).get("product")==PRODUCT
    except (OSError,ValueError):return False

def report(msg):
    if os.name=="nt":ctypes.windll.user32.MessageBoxW(None,str(msg),"Kangsiyali Station HMI",0x10)
    else:print(msg,file=sys.stderr)

def open_window(url,prof):
    candidates=[Path(os.environ[k])/"Microsoft"/"Edge"/"Application"/"msedge.exe" for k in ("ProgramFiles(x86)","ProgramFiles","LOCALAPPDATA") if k in os.environ]
    edge=next((p for p in candidates if p.is_file()),None)
    if edge:
        subprocess.Popen([str(edge),"--app="+url,"--user-data-dir="+str(prof/"viewer"),"--no-first-run","--no-default-browser-check"],cwd=str(ROOT))
    elif not webbrowser.open(url):raise RuntimeError("Open "+url+" in a browser on this PC.")

def registered_service():
    if os.name!="nt":return False
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,r"SYSTEM\CurrentControlSet\Services\KangsiyaliStationHMI"):return True
    except FileNotFoundError:return False

def open_hmi():
    try:
        prof=profile_dir();prof.mkdir(parents=True,exist_ok=True)
        if not available() and registered_service():
            for _ in range(40):
                if available():break
                time.sleep(.25)
            else:raise RuntimeError("The installed station service is unavailable. Check Kangsiyali Station HMI in Windows Services.")
        if not available():
            log=prof/"startup.log"
            if log.exists() and log.stat().st_size>1_000_000:log.replace(prof/"startup-previous.log")
            with log.open("ab") as stream:
                subprocess.Popen([str(ROOT/"runtime"/"pythonw.exe"),str(APP/"server.py")],cwd=str(ROOT),stdin=subprocess.DEVNULL,
                    stdout=stream,stderr=stream,creationflags=subprocess.CREATE_NEW_PROCESS_GROUP|subprocess.CREATE_NO_WINDOW)
            for _ in range(70):
                time.sleep(.18)
                if available():break
            else:raise RuntimeError(f"The local server could not start. Check port {HTTP_PORT} and {log}")
        open_window(URL,prof)
    except Exception as exc:report(exc)

def open_server():
    try:
        if available():
            print("The Kangsiyali station server is already running at "+URL,flush=True);return
        if registered_service():raise RuntimeError("This PC uses the installed station service. Start it in Windows Services.")
        serve(profile_dir())
    except Exception as exc:report(exc)
