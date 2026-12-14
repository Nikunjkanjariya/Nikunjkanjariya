"""Local commissioning console. Machine installation is explicit and uses protected paths."""
import ctypes
import getpass
import hashlib
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import shutil
import subprocess
import tempfile
from accounts import Accounts
from configuration import APP, VERSION, configure_node, machine_profile, profile_dir

SERVICE="KangsiyaliStationHMI"

def stage(source,target):
    manifest=json.loads((source/"release.json").read_text(encoding="utf-8"))
    if manifest.get("version")!=VERSION:raise ValueError("This package has a different manifest version.")
    for name,expected in manifest["files"].items():
        p=PurePosixPath(name)
        if not name or p.is_absolute() or ".." in p.parts or chr(92) in name or ":" in name or PureWindowsPath(name).drive:
            raise ValueError("Invalid manifest path.")
        if hashlib.sha256((source/name).read_bytes()).hexdigest()!=expected:raise ValueError("Release integrity check failed for "+name)
    if target.exists():
        for name,expected in manifest["files"].items():
            if not (target/name).is_file() or hashlib.sha256((target/name).read_bytes()).hexdigest()!=expected:
                raise ValueError("An existing installation at this version has different files: "+str(target))
        return
    target.parent.mkdir(parents=True,exist_ok=True)
    tmp=Path(tempfile.mkdtemp(prefix="stage-",dir=target.parent))
    try:
        for name in manifest["files"]:
            dest=tmp/name;dest.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(source/name,dest)
            if hashlib.sha256(dest.read_bytes()).hexdigest()!=manifest["files"][name]:raise ValueError("Copy integrity failed.")
        shutil.copyfile(source/"release.json",tmp/"release.json");tmp.rename(target)
    finally:
        if tmp.exists():shutil.rmtree(tmp)

def account_prompt(profile):
    name=input("Local HMI account name: ").strip()
    role=input("Role (operator or engineer): ").strip().lower()
    a=getpass.getpass("New passphrase (12 characters or longer): ")
    if a!=getpass.getpass("Repeat passphrase: "):raise ValueError("The passphrases differ.")
    db=Accounts(profile)
    try:db.provision(name,a,role)
    finally:db.close()
    print("Account saved for this workstation.")

def node_prompt(profile):
    role=input("Node role (M = OISERVM, R = OISERVR): ").strip().upper()
    role={"M":"OISERVM","R":"OISERVR"}.get(role,role)
    directory=Path(input("Approved shared arbitration folder (same UNC path on both PCs): ").strip().strip('"'))
    if os.name=="nt" and not str(directory).startswith(chr(92)*2):raise ValueError("For the two-PC installation use the approved UNC directory. The separate desktop FAT provides a local pair.")
    configure_node(profile,role,directory)
    print("Saved "+role+". The new node configuration takes effect on server startup.")

def sc(*args,check=True):
    exe=Path(os.environ["SystemRoot"])/"System32"/"sc.exe"
    return subprocess.run([str(exe),*args],check=check)

def data_acl(profile):
    profile.mkdir(parents=True,exist_ok=True)
    icacls=Path(os.environ["SystemRoot"])/"System32"/"icacls.exe"
    subprocess.run([str(icacls),str(profile),"/inheritance:r","/grant:r","*S-1-5-18:(OI)(CI)F","*S-1-5-32-544:(OI)(CI)F","*S-1-5-20:(OI)(CI)M"],check=True)

def shortcuts(target,machine):
    script="""
$ErrorActionPreference='Stop'
$s=New-Object -ComObject WScript.Shell
$p=[Environment]::GetFolderPath($env:KGS_START_FOLDER)
$d=Join-Path $p 'Kangsiyali Station HMI'
[void][IO.Directory]::CreateDirectory($d)
foreach ($name in @('Kangsiyali_HMI','Station_Administration','Kangsiyali_Pair_FAT')) {
  $l=$s.CreateShortcut((Join-Path $d ($name+'.lnk')))
  $l.TargetPath=Join-Path $env:KGS_INSTALL_DIR ($name+'.exe')
  $l.WorkingDirectory=$env:KGS_INSTALL_DIR
  $l.Save()
}
"""
    subprocess.run([str(Path(os.environ["SystemRoot"])/"System32"/"WindowsPowerShell"/"v1.0"/"powershell.exe"),"-NoProfile","-NonInteractive","-Command",script],
                   env=dict(os.environ,KGS_INSTALL_DIR=str(target),KGS_START_FOLDER="CommonPrograms" if machine else "Programs"),check=True)

def install_machine():
    import winreg
    if not ctypes.windll.shell32.IsUserAnAdmin():raise ValueError("Run Station_Administration.exe as administrator for machine installation.")
    target=Path(os.environ["ProgramFiles"])/"KangsiyaliStationHMI"/VERSION
    # Never register a station service from a per-user or removable release directory.
    stage(APP.parent,target);profile=machine_profile();data_acl(profile)
    node_prompt(profile);account_prompt(profile)
    path='"'+str(target/"runtime"/"python.exe")+'" "'+str(target/"app"/"win_service.py")+'"'
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,"SYSTEM\\CurrentControlSet\\Services\\"+SERVICE) as k:
            prior=winreg.QueryValueEx(k,"ImagePath")[0]
    except FileNotFoundError:prior=None
    if prior is None:
        sc("create",SERVICE,"binPath=",path,"start=","delayed-auto","obj=","NT AUTHORITY\\NetworkService","DisplayName=","Kangsiyali Station HMI")
    elif prior!=path:raise ValueError("An existing service with this name uses a different program. Review it before upgrading.")
    sc("failure",SERVICE,"reset=","86400","actions=","restart/10000/restart/30000/restart/60000");sc("failureflag",SERVICE,"1")
    shortcuts(target,True)
    answer=input("Start the configured station service now? (yes/no): ").strip().lower()
    if answer=="yes":
        result=sc("start",SERVICE,check=False)
        if result.returncode not in (0,1056):raise ValueError("The service did not start. Review Windows Services and service-error.log.")
    print("Machine installation finished. Open Kangsiyali_HMI.exe on this workstation.")

def main():
    try:
        print("Kangsiyali station administration\n1  Install Windows station service and configure this PC\n2  Configure portable node\n3  Set portable operator / engineer account\n4  Set machine operator / engineer account\n5  Configure machine node (restart service afterwards)")
        action=input("Select: ").strip()
        if action=="1":install_machine()
        elif action in ("2","3","4","5"):
            machine=action in ("4","5")
            if machine and not ctypes.windll.shell32.IsUserAnAdmin():raise ValueError("Run as administrator to configure the machine profile.")
            prof=machine_profile() if machine else profile_dir()
            if machine:data_acl(prof)
            else:prof.mkdir(parents=True,exist_ok=True)
            if action in ("2","5"):node_prompt(prof)
            else:account_prompt(prof)
        else:print("No action selected.")
    except Exception as exc:print("Station administration: "+str(exc))
    input("Press Enter to close. ")
