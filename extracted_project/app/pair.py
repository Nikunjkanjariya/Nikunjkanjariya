"""Main/standby coordination on a Windows SMB arbitration share or a local FAT directory."""
import contextlib
import hashlib
import json
import os
import re
import secrets
import shutil
import sqlite3
import tempfile
import threading
import time
from pathlib import Path

ROLES=("OISERVM","OISERVR")
def atomic_json(path,value):
    tmp=path.with_name("."+path.name+"."+secrets.token_hex(6)+".tmp")
    try:
        with tmp.open("x",encoding="utf-8") as f:
            json.dump(value,f,separators=(",",":"));f.flush();os.fsync(f.fileno())
        os.replace(tmp,path)
    finally:tmp.unlink(missing_ok=True)

def read_json(path):
    with path.open(encoding="utf-8") as f:return json.load(f)

def file_hash(path):
    with path.open("rb") as f:return hashlib.file_digest(f,"sha256").hexdigest()

class FileLock:
    def __init__(self,path):
        self.path=path
        self.handle=None

    def take(self):
        if self.handle:return True
        fd=os.open(self.path,os.O_CREAT|os.O_RDWR,0o600)
        f=os.fdopen(fd,"r+b",buffering=0)
        try:
            if os.name=="nt":
                import msvcrt
                f.seek(0);msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
            else:
                import fcntl
                fcntl.flock(f.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
        except OSError as exc:
            f.close()
            if getattr(exc,"winerror",None) in (32,33,36) or exc.errno in (11,13,35,36):return False
            raise
        self.handle=f
        return True

    def touch(self):
        if not self.handle:raise OSError("Station authority lock is unavailable.")
        self.handle.seek(1);self.handle.write(b"P");os.fsync(self.handle.fileno())

    def release(self):
        if self.handle:
            f,self.handle=self.handle,None
            f.close()  # Closing the OS handle releases its byte-range lock on the SMB server.

class NodePair:
    def __init__(self,station,config):
        self.station=station;self.config=config;self.role=config.get("role","Standalone")
        self.is_demo=bool(config.get("demo",False))
        self.shared=Path(config["share"]) if self.role in ROLES else None
        self.period=max(.25,float(config.get("tick",1))) if self.is_demo else 1.
        self.interval=max(.6,float(config.get("checkpoint",5))) if self.is_demo else 5.
        self.grace=max(self.period*3,1.0) if self.is_demo else 5.
        self.gate=threading.RLock();self.halt=threading.Event()
        self.term=secrets.token_hex(12);self.active=not self.shared
        self.member=FileLock(self.shared/(self.role+".member.lock")) if self.shared else None
        self.lease=FileLock(self.shared/"active.lock") if self.shared else None
        self.peer=next((r for r in ROLES if r!=self.role),"") if self.shared else ""
        self.peer_mark=None;self.peer_seen=None;self.peer_term=None;self.began=time.monotonic();self.until=0.
        self.last_checkpoint=0.;self.last_mark=None;self.applied=None;self.stale=True
        self.snap_time=None;self.last_changes=None;self.last_beat=None
        self.last_error="";self.last_active=None;self.t=threading.Thread(target=self.run,daemon=True,name="station-pair")
        self.published={}
        self._view("Active" if self.active else "Waiting")
        if self.active:self.station.on_active("Standalone",self.term)
        self.t.start()

    def _view(self,state,error=""):
        self.published=dict(role=self.role,state=state,active=self.active,peer=self.peer,
            peerOnline=self.peer_seen is not None and time.monotonic()-self.peer_seen<self.grace,
            owner=self.role if self.active else (self.last_active if state=="Standby" and not self.stale else ""),term=self.term if self.active else "",
            checkpoint=self.snap_time,replicated=bool(self.applied),stale=self.stale if not self.active else False,
            detail=error,demo=self.is_demo,interval=self.interval)
    def status(self):return dict(self.published)

    def ensure_owner(self):
        if not self.active:raise ValueError("This console is in standby. Use the active server for this action.")
        if self.shared:
            if not self.lease.handle:raise ValueError("Station authority is unavailable.")
            self.lease.touch()
            if read_json(self.shared/"owner.json").get("term")!=self.term:raise OSError("The shared station term changed.")

    @contextlib.contextmanager
    def authority(self):
        with self.gate:
            try:self.ensure_owner()
            except OSError as exc:
                self.lose("Arbitration unavailable")
                raise ValueError("Station authority could not be verified.") from exc
            yield self.term

    def peer_status(self):
        mark=self.shared/(self.peer+".beat.json")
        try:beat=read_json(mark)
        except FileNotFoundError:
            self.peer_seen=None;self.peer_term=None;self.peer_mark=None
            return
        self_mark=beat.get("nonce")
        if beat.get("role")!=self.peer or not self_mark:
            raise ValueError("Invalid peer heartbeat.")
        if self_mark!=self.peer_mark:
            if self.peer_mark is not None:self.peer_seen=time.monotonic()
            self.peer_mark=self_mark
        self.peer_term=beat.get("term") if beat.get("active") else None

    def publish(self,force=False):
        s=self.station
        if not self.active or not self.shared:return
        with s.lock:changes=s.db.total_changes
        if not force and (time.monotonic()-self.last_checkpoint<self.interval or self.last_changes==changes):return
        self.ensure_owner()
        stamp=int(time.time()*1000)
        fname="image-"+self.term+"-"+secrets.token_hex(6)+".sqlite3"
        final=self.shared/fname;partial=self.shared/("."+fname+".part")
        local=tempfile.NamedTemporaryFile(dir=s.profile,prefix="export-",delete=False);local.close()
        local=Path(local.name)
        try:
            src=sqlite3.connect(str(s.profile/"history.sqlite3"),timeout=4)
            dst=sqlite3.connect(str(local))
            try:src.backup(dst)
            finally:dst.close();src.close()
            with local.open("rb") as a,partial.open("xb") as b:
                shutil.copyfileobj(a,b,1024*1024);b.flush();os.fsync(b.fileno())
            self.ensure_owner()
            os.replace(partial,final)
            current=self.shared/"current.json";old=read_json(current) if current.exists() else {}
            meta=dict(schema=2,project=s.info["hash"],image=fname,digest=file_hash(local),size=local.stat().st_size,
                      timestamp=stamp,writer=self.role,term=self.term,previous=old.get("image"))
            atomic_json(current,meta)
            # Keep the current and immediately preceding verified images for readers in flight.
            obsolete=old.get("previous","")
            if obsolete and re.fullmatch(r"image-[a-f0-9]{24}-[a-f0-9]{12}\.sqlite3",obsolete):
                try:(self.shared/obsolete).unlink(missing_ok=True)
                except OSError:pass
            self.last_changes=changes;self.last_checkpoint=time.monotonic();self.applied=fname;self.snap_time=stamp
        finally:
            local.unlink(missing_ok=True)
            try:partial.unlink(missing_ok=True)
            except OSError:pass

    def obtain(self,meta,force=False,stale=True):
        s=self.station
        if meta.get("schema")!=2 or meta.get("project")!=s.info["hash"]:raise ValueError("Peer project or schema differs.")
        fname=meta.get("image","")
        if not re.fullmatch(r"image-[a-f0-9]{24}-[a-f0-9]{12}\.sqlite3",fname):raise ValueError("Unexpected checkpoint filename.")
        if not force and fname==self.applied:return
        local=tempfile.NamedTemporaryFile(dir=s.profile,prefix="replica-",delete=False);local.close();local=Path(local.name)
        try:
            with (self.shared/fname).open("rb") as a,local.open("wb") as b:shutil.copyfileobj(a,b,1024*1024)
            if local.stat().st_size!=meta["size"] or file_hash(local)!=meta["digest"]:raise ValueError("Checkpoint integrity failed.")
            src=sqlite3.connect(local.as_uri()+"?mode=ro",uri=True)
            try:
                if src.execute("PRAGMA quick_check").fetchone()[0]!="ok":raise ValueError("Checkpoint database validation failed.")
                if src.execute("SELECT value FROM station_option WHERE key='project_hash'").fetchone()!=(s.info["hash"],):
                    raise ValueError("Database station identity differs.")
                with s.lock:
                    src.backup(s.db);s.reload_image(stale)
            finally:src.close()
            self.applied=fname;self.snap_time=meta["timestamp"];self.last_active=meta["writer"];self.stale=stale
        finally:local.unlink(missing_ok=True)

    def try_active(self,metadata):
        if time.monotonic()<self.until:return False
        if self.role=="OISERVR" and (not metadata or time.monotonic()-self.began<self.grace):return False
        if not self.lease.take():return False
        try:
            current=self.shared/"current.json"
            if current.exists():self.obtain(read_json(current),force=True)
            elif self.role!="OISERVM" or (self.shared/"owner.json").exists():
                raise ValueError("An existing station requires a valid published checkpoint before takeover.")
            self.term=secrets.token_hex(12)
            atomic_json(self.shared/"owner.json",dict(role=self.role,term=self.term))
            self.active=True;self.last_active=self.role;self.last_changes=None;self.stale=False
            self.station.on_active(self.role,self.term)
            self.publish(True);self._view("Active")
            return True
        except BaseException:
            self.lose("Promotion could not be completed")
            raise

    def lose(self,reason):
        was=self.active
        self.active=False
        if was:self.station.on_standby(reason)
        if self.lease:self.lease.release()
        self.stale=True;self._view("Held",reason)

    def transfer(self):
        with self.gate:
            self.ensure_owner()
            if not self.shared:raise ValueError("A paired main and standby are required.")
            if self.peer_seen is None or time.monotonic()-self.peer_seen>self.grace:raise ValueError("The peer heartbeat is not current.")
            self.station.on_standby("Planned transfer")
            try:self.publish(True)
            except BaseException:
                self.lose("Transfer checkpoint failed");raise
            self.active=False;self.until=time.monotonic()+max(12.,self.grace*3)
            self.stale=True;self.lease.release();self._view("Transferring")
            return self.status()

    def step(self):
        if not self.shared:
            self.station.ops.tick();return
        if not self.shared.is_dir():raise OSError("Configured arbitration folder is unavailable.")
        registration=read_json(self.shared/"station-pair.json")
        if registration.get("id")!=self.config.get("pairId") or registration.get("project")!=self.station.info["hash"]:
            raise ValueError("The configured arbitration folder has a different pair identity.")
        if not self.member.take():raise ValueError("Another process is already using this node role.")
        self.member.touch()
        atomic_json(self.shared/(self.role+".beat.json"),dict(nonce=secrets.token_hex(8),role=self.role,
                    active=self.active,term=self.term if self.active else None))
        self.peer_status()
        if self.active:
            self.ensure_owner();self.station.ops.tick();self.publish();self._view("Active");return
        path=self.shared/"current.json";meta=read_json(path) if path.exists() else None
        if self.try_active(meta):return
        peer_alive=self.peer_seen is not None and time.monotonic()-self.peer_seen<self.grace
        current_source=bool(peer_alive and meta and meta.get("writer")==self.peer and self.peer_term and meta.get("term")==self.peer_term)
        if meta:self.obtain(meta,stale=not current_source)
        if not current_source and not self.stale:self.station.mark_replica_stale();self.stale=True
        if current_source and self.stale:
            self.station.reload_image(False);self.stale=False
        self._view("Standby" if meta else "Waiting for initial main")

    def run(self):
        while not self.halt.is_set():
            try:
                with self.gate:self.step()
            except (OSError,ValueError,KeyError,sqlite3.Error) as exc:
                with self.gate:
                    self.lose(str(exc));self.station.mark_replica_stale();self.stale=True
                    if self.member:self.member.release()
                self._view("Held",str(exc))
            self.halt.wait(self.period)
    def close(self):
        self.halt.set();self.t.join()
        with self.gate:
            if self.active and self.shared:
                try:
                    self.ensure_owner();self.station.on_standby("Node stopping");self.publish(True)
                except (OSError,ValueError,sqlite3.Error):pass
            self.active=False
            if self.lease:self.lease.release()
            if self.member:self.member.release()
