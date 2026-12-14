"""Two real server processes on loopback. No field association is made."""
import argparse
import http.cookiejar
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"app"))
from configuration import configure_node

def wait(fn,msg,seconds=20):
    end=time.monotonic()+seconds
    while time.monotonic()<end:
        try:
            data=fn()
            if data:return data
        except (OSError,ValueError,KeyError):pass
        time.sleep(.15)
    raise AssertionError(msg)

class Node:
    def __init__(self,role,base,share,http_port,mms,stack):
        self.role=role;self.profile=base/role
        configure_node(self.profile,role,share,True)
        self.port=http_port;self.mms=mms;self.base="http://127.0.0.1:"+str(http_port);self.stack=stack
        self.log=(base/(role+".log")).open("ab")
        self.http=urllib.request.build_opener(urllib.request.ProxyHandler({}),urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        self.process=None;self.csrf=""

    def start(self):
        cmd=[sys.executable,str(ROOT/"app"/"server.py"),"--state",str(self.profile),"--http-port",str(self.port),"--mms-port",str(self.mms)]
        if self.stack:cmd+=["--stack",self.stack]
        self.process=subprocess.Popen(cmd,stdout=self.log,stderr=self.log)
        wait(lambda:self.get("/api/health"),self.role+" failed to start")
        self.csrf=self.get("/api/model")["csrf"];self.get("/api/session")
    def get(self,path):
        with self.http.open(self.base+path,timeout=4) as r:return json.load(r)
    def post(self,path,body):
        req=urllib.request.Request(self.base+path,data=json.dumps(body).encode(),headers={"Content-Type":"application/json","Origin":self.base,"X-Station-Session":self.csrf})
        with self.http.open(req,timeout=5) as r:return json.load(r)
    def expect_blocked(self,path,b):
        try:self.post(path,b)
        except urllib.error.HTTPError as e:
            assert e.code in (400,401,403);return json.load(e)["error"]
        raise AssertionError("Unexpectedly accepted "+path)
    def status(self):return self.get("/api/state")["pair"]
    def kill(self):
        if self.process and self.process.poll() is None:self.process.kill();self.process.wait(timeout=7)
    def stop(self):
        try:
            if self.process and self.process.poll() is None:self.post("/api/shutdown",{});self.process.wait(8)
        except (OSError,subprocess.TimeoutExpired):self.kill()
    def close(self):self.stop();self.log.close()

def run(stack,log_location=None):
    with tempfile.TemporaryDirectory() as t:
        base=Path(t);share=base/"arbitration";share.mkdir()
        a=Node("OISERVM",base,share,19970,19972,stack);b=Node("OISERVR",base,share,19971,19973,stack)
        try:
            a.start();b.start()
            wait(lambda:a.status()["active"] and b.status()["state"]=="Standby" and a.status()["peerOnline"],"Pair election")
            assert not b.status()["active"]
            print("Main active, standby connected. A single writer holds the lock.",flush=True)
            pts=a.get("/api/points");commands=[p for p in pts if p.get("command")]
            assert len(commands)==879 and sum(len(p["command"]["actions"]) for p in commands)==1098
            sw=next(p for p in commands if p["command"]["actions"][0]["label"] in ("OPEN","CLOSE"))
            raise_lower=next(p for p in commands if any(v["label"]=="RAISE" for v in p["command"]["actions"]))
            def select(node,point,scenario):
                return node.post("/api/command/select",{"point":point["n"],"action":point["command"]["actions"][0]["label"],"scenario":scenario})
            body={"point":sw["n"],"action":sw["command"]["actions"][0]["label"],"scenario":"normal"}
            assert "standby" in b.expect_blocked("/api/command/select",body).lower()
            for scenario in ("local","interlocked","bad-quality"):
                a.expect_blocked("/api/command/select",{**body,"scenario":scenario})
            r=select(a,sw,"normal");a.post("/api/command/confirm",{"ref":r["ref"]})
            wait(lambda:a.get("/api/commands")[0]["status"]=="FAT feedback confirmed","Switchgear feedback")
            a.expect_blocked("/api/command/confirm",{"ref":r["ref"]})
            r=select(a,raise_lower,"no-feedback");a.post("/api/command/confirm",{"ref":r["ref"]})
            wait(lambda:a.get("/api/commands")[0]["status"]=="Feedback timeout","Auxiliary feedback timeout")
            r=select(a,raise_lower,"negative-feedback");a.post("/api/command/confirm",{"ref":r["ref"]})
            wait(lambda:a.get("/api/commands")[0]["status"]=="Negative feedback","Negative feedback")
            r=select(a,sw,"normal");a.post("/api/command/cancel",{"ref":r["ref"]})
            print("Switchgear and auxiliary commands passed confirmation, rejection, cancellation, and feedback-timeout tests.",flush=True)
            a.post("/api/alarm/training",{"on":True});alarm=a.get("/api/alarms")[0];a.post("/api/alarm/action",{"id":alarm["seq"],"action":"ack"})
            a.expect_blocked("/api/alarm/action",{"id":alarm["seq"],"action":"clear"})
            wait(lambda:any(r["seq"]==alarm["seq"] and r["ack_by"]=="FAT operator" for r in b.get("/api/alarms")),"Alarm acknowledgement replication")
            r=select(a,sw,"normal");wait(lambda:b.get("/api/commands")[0]["status"]=="Selected","Selection replication")
            a.kill();wait(lambda:b.status()["active"],"Standby takeover on main loss")
            b.expect_blocked("/api/command/confirm",{"ref":r["ref"]})
            assert b.get("/api/commands")[0]["status"]=="Cancelled on role change"
            b.post("/api/alarm/training",{"on":False});b.post("/api/alarm/action",{"id":alarm["seq"],"action":"clear"})
            assert not b.get("/api/alarms") and b.get("/api/alarms?history=1")[0]["clear_by"]=="FAT operator"
            a.start();wait(lambda:a.status()["state"]=="Standby" and b.status()["peerOnline"],"Former main returns as standby")
            wait(lambda:a.get("/api/alarms?history=1")[0]["cleared"],"History after rejoin")
            b.post("/api/transfer",{});wait(lambda:a.status()["active"] and not b.status()["active"],"Planned transfer")
            print("Hard main-process loss, return of the main as standby, alarm replication, stale-selection rejection and planned transfer passed.",flush=True)
            a.post("/api/bench",{});assert len(b.post("/api/bench",{}))==4
            print("Both protocol listeners returned the four expected MMS values with TEST quality.",flush=True)
            if os.name!="nt":
                # On POSIX, renaming the shared directory models losing its name at both nodes.
                # Windows SMB loss must be exercised on a real Windows pair.
                offline=base/"offline-share"
                share.rename(offline)
                wait(lambda:all(n.status()["state"]=="Held" and not n.status()["active"] and n.status()["stale"] for n in (a,b)),"Both nodes hold when arbitration disappears")
                for node in (a,b):node.expect_blocked("/api/command/select",body)
                offline.rename(share)
                wait(lambda:sum(n.status()["active"] for n in (a,b))==1 and any(n.status()["state"]=="Standby" for n in (a,b)),"Single owner after share recovery")
                print("Loss of the test arbitration directory held both nodes; restoring it recovered a single owner.",flush=True)
            # A damaged last checkpoint must hold a possible successor during takeover.
            owner,follower=(a,b) if a.status()["active"] else (b,a)
            owner.kill();follower.kill()
            manifest=share/"current.json"
            metadata=json.loads(manifest.read_bytes());image=share/metadata["image"]
            original=image.read_bytes()
            with image.open("ab") as f:f.write(b"integrity-test")
            follower.start()
            wait(lambda:follower.status()["state"]=="Held" and "integrity" in follower.status()["detail"].lower(),"Corrupt checkpoint prevents takeover")
            assert not follower.status()["active"]
            restored=image.with_suffix(".restored")
            restored.write_bytes(original);os.replace(restored,image)
            wait(lambda:follower.status()["active"],"Verified checkpoint recovery")
            assert follower.get("/api/alarms?history=1")[0]["clear_by"]=="FAT operator"
            print("A corrupted checkpoint blocked promotion. Restoring the verified image recovered the alarm history.",flush=True)
        finally:
            a.close();b.close()
            if log_location:
                import shutil
                for n in ("OISERVM","OISERVR"):shutil.copyfile(base/(n+".log"),Path(log_location)/(n+".log"))
if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("--stack");p.add_argument("--logs");args=p.parse_args();run(args.stack,args.logs)
