import gzip
import json
import os
import secrets
from pathlib import Path
from pair import ROLES, atomic_json, read_json
APP=Path(__file__).resolve().parent
VERSION="0.2.0"
HTTP_PORT=18770
MMS_PORT=18102
PRODUCT="Kangsiyali Station HMI "+VERSION

def profile_dir():
    root=Path(os.environ.get("LOCALAPPDATA",Path.home()/".local"/"share"))
    return root/"KangsiyaliStationHMI"/"v0.1"

def machine_profile():
    return Path(os.environ["ProgramData"])/"KangsiyaliStationHMI"/"Station"

def project_id():
    with gzip.open(APP/"data"/"station.json.gz","rt",encoding="utf-8") as f:return json.load(f)["sha256"]

def node_config(profile):
    path=profile/"node.json"
    if not path.exists():return {"role":"Standalone"}
    cfg=read_json(path)
    if cfg.get("role") not in ROLES or not Path(cfg.get("share","")).is_absolute() or not cfg.get("pairId"):
        raise ValueError("Invalid node configuration. Use Station Administration to correct it.")
    return cfg

def configure_node(profile,role,share,demo=False):
    if role not in ROLES or not share.is_absolute():raise ValueError("Choose a main or standby role and an absolute arbitration directory.")
    if not share.is_dir():raise ValueError("Create the designated station share or FAT folder first.")
    ident=share/"station-pair.json";project=project_id()
    if not ident.exists() and role=="OISERVM":
        data={"project":project,"id":secrets.token_hex(16)}
        try:
            with ident.open("x",encoding="utf-8") as f:json.dump(data,f);f.flush();os.fsync(f.fileno())
        except FileExistsError:pass
    if not ident.is_file():raise ValueError("Configure the main node for this station folder first.")
    pair=read_json(ident)
    if pair.get("project")!=project:raise ValueError("The folder contains a different station project.")
    cfg={"role":role,"share":str(share),"pairId":pair["id"],"demo":bool(demo)}
    if demo:cfg.update(tick=.4,checkpoint=1)
    profile.mkdir(parents=True,exist_ok=True);atomic_json(profile/"node.json",cfg)
    return cfg
