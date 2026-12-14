"""Optional per-user desktop installation. Machine provisioning is handled by Station Administration."""
import ctypes
import os
from pathlib import Path
from admin import stage,shortcuts
from configuration import APP,VERSION
def install():
    target=Path(os.environ["LOCALAPPDATA"])/"Programs"/"KangsiyaliStationHMI"/VERSION
    msg=ctypes.windll.user32.MessageBoxW
    try:
        if msg(None,"Install the per-user HMI and FAT test pair at "+str(target)+"?","Kangsiyali HMI",0x24)!=6:return
        stage(APP.parent,target);shortcuts(target,False)
        msg(None,"Installation complete. Open Kangsiyali_Pair_FAT from the Start Menu for the two-PC exercise.","Kangsiyali HMI",0x40)
    except Exception as exc:msg(None,str(exc),"Kangsiyali HMI",0x10)
