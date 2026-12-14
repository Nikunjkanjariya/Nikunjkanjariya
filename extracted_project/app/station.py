"""Local acquisition engine and durable sampled-event history for the Windows HMI."""
import csv
import gzip
import io
import ipaddress
import json
import secrets
import sqlite3
import threading
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from operations import Operations
from accounts import Accounts
from mms import BENCH, STANDARD_LEAF, INVALID_OLD, TEST, Mirror, Reader, ReadError, Stack, quality_name

def now_ms():return time.time_ns()//1_000_000

def iso(ms):
    return datetime.fromtimestamp(ms/1000,timezone.utc).isoformat(timespec="milliseconds").replace("+00:00","Z") if ms else ""

def csv_blob(rows):
    buf=io.StringIO(newline="");writer=csv.writer(buf)
    for row in rows:
        writer.writerow(["'"+v if isinstance(v,str) and v.lstrip().startswith(("=","+","-","@")) else v for v in row])
    return buf.getvalue().encode("utf-8-sig")

class Station:
    def __init__(self,app,profile,stack_path=None,mms_port=18102):
        with gzip.open(app/"data"/"station.json.gz","rt",encoding="utf-8") as f:self.model=json.load(f)
        self.points={p["n"]:p for p in self.model["points"]};self.devices=self.model["ieds"];self.profile=profile
        self.lock=threading.RLock();self.token=secrets.token_urlsafe(28);self.port=mms_port;self.samples={};self.workers={}
        self.pair=None;self.demo=False;self.service_mode=False
        self.running=False;self.epoch=0;self.mirror=None;self.stack=None;self.mms_error=""
        profile.mkdir(parents=True,exist_ok=True)
        self.db=sqlite3.connect(profile/"history.sqlite3",check_same_thread=False,timeout=5)
        self.db.execute("PRAGMA journal_mode=WAL");self.db.execute("PRAGMA busy_timeout=5000")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY,received INTEGER NOT NULL,point INTEGER,label TEXT,source_ts INTEGER,utc_flags INTEGER,value TEXT,quality INTEGER,category TEXT,detail TEXT);
            CREATE INDEX IF NOT EXISTS profile_events_by_point ON events(point,id);
            CREATE TABLE IF NOT EXISTS watch(uid TEXT PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS endpoint_choice(ied TEXT PRIMARY KEY,backup TEXT,survey TEXT,choice TEXT);
        """)
        self.base_hosts={k:v["host"] for k,v in self.devices.items()}
        self.ops=Operations(self); self.accounts=Accounts(profile)
        with self.db:self.ops.set_option("project_hash",self.model["sha256"])
        for name,backup,survey,choice in self.db.execute("SELECT ied,backup,survey,choice FROM endpoint_choice"):
            d=self.devices.get(name)
            if d and d["backupHost"]==backup and d["surveyHost"]==survey and choice in ("backup","survey"):
                d["host"]=d[choice+"Host"]
                d["chosen"]=choice
        stored={w[0] for w in self.db.execute("select uid from watch")}
        self.watch={n for n,p in self.points.items() if p["id"] in stored and p["read"] and self.devices[p["ied"]]["host"]}
        try:
            self.stack=Stack(stack_path);self.mirror=Mirror(self.stack,self.points.values(),mms_port)
        except (OSError,RuntimeError,AttributeError) as exc:self.mms_error=str(exc)

        counts=defaultdict(int)
        for p in self.points.values():counts[p["fc"] or "unaddressed"]+=1
        self.info={"name":self.model["name"],"revision":self.model["revision"],"source":self.model["source"],
                   "hash":self.model["sha256"],"counts":dict(counts),"total":len(self.points),
                   "readable":sum(bool(p["read"]) for p in self.points.values()),"ruleCount":self.model["localAlarms"],
                   "surveyCount":self.model["surveyCount"],"deviceCount":len({p["ied"] for p in self.points.values()}),
                   "alarmEnabled":self.ops.rule_count,"commandCount":len(self.ops.commands),"actionCount":sum(len(p["command"]["actions"]) for p in self.ops.commands.values()),
                   "mimics":self.model["mimics"],"devices":self.devices,"csrf":self.token,"mmsPort":self.port}

    def event(self,n,cat,detail,sample=None,bench_label=None):
        a=sample or {};label=bench_label or (self.points[n]["label"] if n and n>0 else "")
        with self.lock,self.db:
            self.db.execute("INSERT INTO events(received,point,label,source_ts,utc_flags,value,quality,category,detail) VALUES(?,?,?,?,?,?,?,?,?)",
                (a.get("received",now_ms()),n,label,a.get("sourceTime"),a.get("timeFlags"),
                 json.dumps(a["value"]) if a.get("value") is not None else None,a.get("q"),cat,detail))

    def state(self):
        with self.lock:
            return dict(running=self.running,watch=sorted(self.watch),samples=dict(self.samples),mms=bool(self.mirror),
                        error=self.mms_error,workers=len(self.workers),period=5,alarms=self.ops.counts(),instance=self.token,
                        endpoints={k:{"host":d["host"],"chosen":d.get("chosen","hold")} for k,d in self.devices.items()
                                   if d["backupHost"] and d["surveyHost"] and d["backupHost"]!=d["surveyHost"]},
                        resume=self.ops.option("resume_ied")=="yes",service=self.service_mode,
                        pair=self.pair.status() if self.pair else {"role":"Standalone","state":"Active","active":True,"demo":self.demo})

    def history(self,limit=250,point=None):
        with self.lock:
            sql="SELECT id,received,point,label,source_ts,utc_flags,value,quality,category,detail FROM events"
            args=[]
            if point is not None:sql+=" WHERE point=?";args.append(point)
            sql+=" ORDER BY id DESC"; 
            if limit is not None:sql+=" LIMIT ?";args.append(limit)
            rows=list(self.db.execute(sql,args))
        keys=("id","received","point","label","sourceTime","timeFlags","value","q","category","detail")
        return [dict(zip(keys,row)) for row in rows]

    def export(self,kind):
        if kind=="commands":
            records=[("PACiS point ID","Equipment label","Legacy label","Area","Bay","IED","Command class","Operation",
                      "Archived control-box checks","Verified feedback indication","Approved interlock drawing / revision","FAT result","Witness / date")]
            for p in self.ops.commands.values():
                for operation in p["command"]["actions"]:
                    records.append((p["id"],p["label"],p["old"],p["level"],p["bay"],p["ied"],p["kind"],
                                    operation["label"],", ".join(p["command"]["checks"]),"","","",""))
            return csv_blob(records)
        if kind=="events":
            return csv_blob([("Sequence","Received UTC","Point ID","Label","Source UTC","Clock flags","Value","Quality bits","Event","Detail")]+
                [(r["id"],iso(r["received"]),self.points[r["point"]]["id"] if r["point"] in self.points else "",r["label"],iso(r["sourceTime"]),
                  r["timeFlags"],r["value"],r["q"],r["category"],r["detail"]) for r in self.history(None)])
        return csv_blob([("PACiS ID","Display label","Original label","Voltage or area","Display bay","Original bay","IED","FC","Source address","PACiS index","CDC/class","Source leaf","Quality leaf","Time leaf","Station mirror","PACiS unit","Report reference","Alarm rules")]+
            [(p["id"],p["label"],p["old"],p["level"],p["bay"],p["oldBay"],p["ied"],p["fc"],p["address"],p["index"],p["class"],
              (p["read"] or {}).get("leaf",""),(p["read"] or {}).get("q",""),(p["read"] or {}).get("t",""),p.get("mirror",""),p["unit"],p["report"],len(p["rules"])) for p in self.points.values()])

    def choose_endpoint(self,name,choice):
        with self.lock:
            if self.running:
                raise ValueError("Stop acquisition to change an IED endpoint.")
            d=self.devices.get(name)
            if not d or not d["backupHost"] or not d["surveyHost"] or d["backupHost"]==d["surveyHost"]:
                raise ValueError("This IED has no conflicting endpoint to reconcile.")
            if choice not in ("backup","survey","hold"):
                raise ValueError("Choose a documented source or hold the endpoint.")
            if choice!="hold":
                address=ipaddress.IPv4Address(d[choice+"Host"])
                if address.is_multicast or address.is_unspecified:
                    raise ValueError("The selected source has no usable IED address.")
            removed={n for n in self.watch if self.points[n]["ied"]==name} if choice=="hold" else set()
            with self.db:
                if choice=="hold":
                    self.db.execute("DELETE FROM endpoint_choice WHERE ied=?",(name,))
                    self.db.executemany("DELETE FROM watch WHERE uid=?",[(self.points[n]["id"],) for n in removed])
                else:
                    self.db.execute("INSERT OR REPLACE INTO endpoint_choice VALUES(?,?,?,?)",
                                    (name,d["backupHost"],d["surveyHost"],choice))
            self.watch.difference_update(removed)
            d["chosen"]=choice
            d["host"]="" if choice=="hold" else d[choice+"Host"]
            self.event(None,"Endpoint",name+" · "+("held for reconciliation" if choice=="hold" else "operator selected the "+choice+" endpoint"))
            return {"ied":name,"host":d["host"],"chosen":choice,"state":self.state()}

    def set_watch(self,n,add):
        with self.lock:
            if self.running:raise ValueError("Stop acquisition to edit the watch list.")
            p=self.points.get(n)
            if not p or not p["read"]:raise ValueError("This point has no supported read mapping.")
            if add and not self.devices[p["ied"]]["host"]:raise ValueError("The endpoint is missing or differs between the two station sources.")
            with self.db:
                if add:self.db.execute("INSERT OR IGNORE INTO watch VALUES(?)",(p["id"],))
                else:self.db.execute("DELETE FROM watch WHERE uid=?",(p["id"],))
            if add:self.watch.add(n)
            else:self.watch.discard(n)
        return self.state()

    def acquire(self,start):
        with self.lock:
            if start and self.demo:raise ValueError("The pair FAT profile uses simulated equipment only.")
            if start==self.running:return self.state()
            if start and not self.watch:raise ValueError("Add a mapped point to the watch list first.")
            if start and not self.mirror:raise ValueError("The local MMS server is unavailable.")
            self.epoch+=1;self.running=start
            if start:
                groups=defaultdict(list)
                for n in sorted(self.watch):groups[self.points[n]["ied"]].append(n)
                for device,points in groups.items():
                    stop=threading.Event()
                    thread=threading.Thread(target=self.poll,args=(device,points,self.epoch,stop),daemon=True)
                    self.workers[device]=(stop,thread);thread.start()
            else:
                for stop,_ in self.workers.values():stop.set()
                for n in self.watch:self._unavailable(n,"Acquisition stopped")
            self.event(None,"Acquisition","Read-only watch list started" if start else "Read-only watch list stopped")
        if not start:
            # Retiring associations must finish before a new run can reuse the worker table.
            for _,thread in list(self.workers.values()):thread.join()
            with self.lock:self.workers.clear()
        return self.state()

    def _unavailable(self,n,reason):
        was=self.samples.get(n,{})
        q=((was.get("q",0)&~3)|INVALID_OLD)
        a=dict(was,value=was.get("value"),q=q,quality=quality_name(q),received=now_ms(),status=reason)
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO last_sample VALUES(?,?)",(n,json.dumps(a,separators=(",",":"))))
            if was.get("status")!=reason or was.get("q")!=q:self.event(n,"Unavailable",reason,a)
        self.samples[n]=a
        if self.mirror:self.mirror.update(n,None,q)

    def _record(self,n,result):
        value,q,ts,utc=result;was=self.samples.get(n,{})
        a=dict(value=value,q=q,quality=quality_name(q),sourceTime=ts,timeFlags=utc[-1],received=now_ms(),status="MMS read")
        a["utcRaw"]=utc.hex()
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO last_sample VALUES(?,?)",(n,json.dumps(a,separators=(",",":"))))
            self.ops.observe(n,a)
            if any(was.get(k)!=a[k] for k in ("value","q","status","timeFlags")):
                self.event(n,"Sample change","Raw IED value",a)
        self.samples[n]=a
        self.mirror.update(n,value,q,utc)

    def poll(self,device,points,epoch,stop):
        reader=None;d=self.devices[device]
        try:
            while not stop.is_set():
                began=time.monotonic()
                try:
                    if reader is None:reader=Reader(self.stack,d["host"],d["port"])
                    for n in points:
                        if stop.is_set():break
                        try:result=reader.read(self.points[n]["read"])
                        except (ValueError,OSError) as exc:
                            with self.lock:
                                if self.running and self.epoch==epoch:self._unavailable(n,str(exc))
                            if isinstance(exc,ReadError) and exc.code in (1,3,5,20):raise
                        else:
                            with self.lock:
                                if self.running and self.epoch==epoch:self._record(n,result)
                except (OSError,RuntimeError) as exc:
                    if reader:reader.close();reader=None
                    with self.lock:
                        if self.running and self.epoch==epoch:
                            for n in points:self._unavailable(n,str(exc))
                stop.wait(max(1,5-(time.monotonic()-began)))
        finally:
            if reader:reader.close()

    def reload_image(self,stale):
        with self.lock:
            for name,d in self.devices.items():
                d["host"]=self.base_hosts[name];d.pop("chosen",None)
            for name,a,b,choice in self.db.execute("SELECT ied,backup,survey,choice FROM endpoint_choice"):
                d=self.devices.get(name)
                if d and d["backupHost"]==a and d["surveyHost"]==b and choice in ("backup","survey"):
                    d["chosen"]=choice;d["host"]=d[choice+"Host"]
            stored={w[0] for w in self.db.execute("SELECT uid FROM watch")}
            self.watch={n for n,p in self.points.items() if p["id"] in stored and p["read"] and self.devices[p["ied"]]["host"]}
            previous=set(self.samples)
            self.samples={}
            for n,body in self.db.execute("SELECT point,body FROM last_sample"):
                if n not in self.points:continue
                sample=json.loads(body)
                if stale:
                    q=(sample.get("q",0)&~3)|INVALID_OLD
                    sample.update(status="Awaiting fresh source",q=q,quality=quality_name(q))
                self.samples[n]=sample
                if self.mirror and n in self.mirror.handles:
                    utc=bytes.fromhex(sample["utcRaw"]) if sample.get("utcRaw") else None
                    self.mirror.update(n,sample.get("value"),sample["q"],utc)
            if self.mirror:
                for n in previous-set(self.samples):
                    if n in self.mirror.handles:self.mirror.update(n,None,INVALID_OLD)

    def mark_replica_stale(self):
        with self.lock:
            for n,old in list(self.samples.items()):
                q=(old.get("q",0)&~3)|INVALID_OLD
                if old.get("status")=="Awaiting fresh source" and q==old.get("q"):continue
                self.samples[n]=dict(old,status="Awaiting fresh source",q=q,quality=quality_name(q))
                if self.mirror and n in self.mirror.handles:self.mirror.update(n,None,q)

    def on_active(self,role,term):
        self.reload_image(True)
        with self.lock,self.db:
            self.ops.reset_pending("New server term")
            for n,a in self.samples.items():
                self.db.execute("INSERT OR REPLACE INTO last_sample VALUES(?,?)",(n,json.dumps(a,separators=(",",":"))))
            self.ops.log(None,"Server role",role+" active · "+term)
            resume=self.ops.option("resume_ied")=="yes" and bool(self.watch) and not self.demo
        if resume:self.acquire(True)

    def on_standby(self,reason):
        if self.running:self.acquire(False)
        with self.lock:
            self.ops.reset_pending(reason)
            self.mark_replica_stale()
            self.event(None,"Server role",reason)

    def set_resume(self,enable,actor):
        if self.demo and enable:raise ValueError("The pair FAT profile uses simulated equipment only.")
        with self.lock,self.db:
            self.ops.set_option("resume_ied","yes" if enable else "no")
            self.ops.log(None,"Acquisition policy",("Resume on active" if enable else "Manual start")+" · "+actor)

    def bench(self):
        if not self.mirror:raise ValueError(self.mms_error or "Local MMS listener unavailable")
        result=[]; reader=Reader(self.stack,"127.0.0.1",self.port)
        try:
            for n,(name,k,expected) in BENCH.items():
                ref="KGSMONBench/GGIO1."+name
                val,q,ts,utc=reader.read(dict(ref=ref,fc="MX" if k=="MV" else "ST",kind=k,leaf=STANDARD_LEAF[k],q="q",t="t"))
                if val!=expected or q!=TEST:raise ValueError("Unexpected loopback reply for "+ref)
                result.append(dict(ref=ref,kind=k,value=val,quality=quality_name(q),sourceTime=ts))
        finally:reader.close()
        detail="Four typed objects returned expected values and IEC test quality via loopback."
        if self.pair is None:self.event(None,"MMS test",detail)
        elif self.pair.active:
            try:
                with self.pair.authority():self.event(None,"MMS test",detail)
            except ValueError:pass  # The diagnostic still completed locally during a role change.
        return result

    def close(self):
        if self.running:self.acquire(False)
        with self.lock:
            if self.mirror:self.mirror.close();self.mirror=None
            self.accounts.close();self.db.close()
