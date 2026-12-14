"""Workstation HMI endpoint. The desk always talks to the server on the same PC."""
import argparse
import contextlib
import hashlib
import hmac
import json
import os
import sys
import threading
from http.cookies import SimpleCookie, CookieError
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs,urlsplit
from configuration import APP, HTTP_PORT, MMS_PORT, PRODUCT, node_config, profile_dir
from pair import NodePair
from station import Station

class Service(ThreadingHTTPServer):
    daemon_threads=True
    allow_reuse_address=os.name!="nt"
    def server_bind(self):
        if os.name=="nt":
            import socket
            self.socket.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
        super().server_bind()

class Handler(BaseHTTPRequestHandler):
    server_version="StationHMI"
    def log_message(self,*args):pass

    def send(self,code,body,ctype="application/json; charset=utf-8",attachment=None,cookie=None):
        if not isinstance(body,bytes):body=json.dumps(body,separators=(",",":"),ensure_ascii=False,allow_nan=False).encode()
        self.send_response(code);self.send_header("Content-Type",ctype);self.send_header("Content-Length",str(len(body)))
        self.send_header("X-Content-Type-Options","nosniff");self.send_header("Cache-Control","no-store")
        self.send_header("Content-Security-Policy","default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'")
        self.send_header("Referrer-Policy","no-referrer")
        if cookie is not None:self.send_header("Set-Cookie",("kgs_session_"+str(self.server.server_port)+"=")+cookie+"; HttpOnly; SameSite=Strict; Path=/"+("; Max-Age=0" if not cookie else ""))
        if attachment:self.send_header("Content-Disposition",'attachment; filename="'+attachment+'"')
        self.end_headers()
        try:self.wfile.write(body)
        except (BrokenPipeError,ConnectionResetError):pass

    def host_ok(self):return self.headers.get("Host")==f"127.0.0.1:{self.server.server_port}"

    def token(self):
        cookies=SimpleCookie()
        try:cookies.load(self.headers.get("Cookie",""))
        except CookieError:return ""
        name="kgs_session_"+str(self.server.server_port)
        return cookies[name].value if name in cookies else ""

    def do_GET(self):
        if not self.host_ok():return self.send(403,{"error":"Local host required"})
        s=self.server.station;url=urlsplit(self.path);path=url.path;q=parse_qs(url.query)
        if path=="/api/health":return self.send(200,{"product":PRODUCT,"revision":s.info["revision"],"demo":s.demo})
        if path=="/api/session":
            token=self.token();user=s.accounts.session(token)
            if not user and s.demo:
                token=s.accounts.demo_session()
                return self.send(200,{"name":"FAT operator","role":"engineer","demo":True},cookie=token)
            return self.send(200,user or {"name":"","role":"viewer"})
        if path=="/api/model":return self.send(200,s.info)
        if path=="/api/points":return self.send(200,self.server.catalog)
        if path=="/api/state":return self.send(200,s.state())
        if path=="/api/alarms":return self.send(200,s.ops.alarms(q.get("history",[""])[0]=="1"))
        if path=="/api/commands":return self.send(200,s.ops.command_log())
        if path=="/api/events":
            v=q.get("point",[""])[0]
            return self.send(200,s.history(point=int(v) if v.isascii() and v.isdigit() and len(v)<9 else None))
        if path in ("/api/export/points","/api/export/events","/api/export/commands"):
            key=path.rsplit("/",1)[1];return self.send(200,s.export(key),"text/csv; charset=utf-8","Kangsiyali_"+key+".csv")
        if path.startswith("/drawing/"):
            ident=path[9:]
            if ident not in self.server.drawings:return self.send(404,{"error":"Unknown drawing"})
            return self.send(200,(APP/"data"/"drawings"/(ident+".svg")).read_bytes(),"image/svg+xml")
        static={"/":("index.html","text/html; charset=utf-8"),"/app.js":("app.js","application/javascript; charset=utf-8"),"/desk.js":("desk.js","application/javascript; charset=utf-8"),"/style.css":("style.css","text/css; charset=utf-8")}
        if path in static:
            f,ctype=static[path];return self.send(200,(APP/"ui"/f).read_bytes(),ctype)
        self.send(404,{"error":"Unknown page"})

    def do_POST(self):
        s=self.server.station
        if not self.host_ok() or self.headers.get("Origin")!=f"http://127.0.0.1:{self.server.server_port}" or not hmac.compare_digest(self.headers.get("X-Station-Session",""),s.token):
            return self.send(403,{"error":"Open this action from the local HMI."})
        if self.headers.get_content_type()!="application/json":return self.send(415,{"error":"Expected JSON"})
        try:
            n=int(self.headers.get("Content-Length","0"))
            if not 0<n<=4096:raise ValueError("Invalid request length")
            b=json.loads(self.rfile.read(n))
            if not isinstance(b,dict):raise ValueError("Expected a JSON object")
            if self.path=="/api/login":
                token,user=s.accounts.login(b.get("name"),b.get("password"));return self.send(200,user,cookie=token)
            if self.path=="/api/logout":
                s.accounts.logout(self.token());return self.send(200,{},cookie="")
            if self.path=="/api/bench":return self.send(200,s.bench())
            user=s.accounts.session(self.token())
            if not user:return self.send(401,{"error":"Sign in as an operator or engineer to use this action."})
            actor=user["name"];owner=hashlib.sha256(self.token().encode()).hexdigest()
            engineer={"/api/watch","/api/endpoint","/api/acquire","/api/resume","/api/transfer","/api/shutdown"}
            if self.path in engineer and user["role"]!="engineer":return self.send(403,{"error":"An engineer account is required."})
            if self.path=="/api/shutdown":
                if s.service_mode:raise ValueError("Use Windows Services to stop the station service.")
                threading.Thread(target=self.server.shutdown,daemon=True).start();return self.send(200,{"stopping":True})
            with self.server.actions, (s.pair.authority() if s.pair else contextlib.nullcontext("standalone")) as term:
                if self.path=="/api/watch":out=s.set_watch(self.integer(b,"point"),self.boolean(b,"add"))
                elif self.path=="/api/endpoint":out=s.choose_endpoint(self.string(b,"ied"),self.string(b,"choice"))
                elif self.path=="/api/acquire":out=s.acquire(self.boolean(b,"start"))
                elif self.path=="/api/resume":s.set_resume(self.boolean(b,"enable"),actor);out=s.state()
                elif self.path=="/api/alarm/action":s.ops.alarm_action(self.integer(b,"id"),self.string(b,"action"),actor);out=s.ops.counts()
                elif self.path=="/api/alarm/training":s.ops.training_alarm(self.boolean(b,"on"),actor);out=s.ops.counts()
                elif self.path=="/api/command/select":out=s.ops.select(self.integer(b,"point"),self.string(b,"action"),self.string(b,"scenario"),actor,owner,term)
                elif self.path=="/api/command/confirm":out=s.ops.decide(self.string(b,"ref"),True,actor,owner,term)
                elif self.path=="/api/command/cancel":out=s.ops.decide(self.string(b,"ref"),False,actor,owner,term)
                elif self.path=="/api/transfer":out=s.pair.transfer()
                else:return self.send(404,{"error":"Unknown action"})
            self.send(200,out)
        except (ValueError,OSError,RuntimeError) as exc:self.send(400,{"error":str(exc)})

    @staticmethod
    def integer(b,key):
        if type(b.get(key)) is not int:raise ValueError("Expected a numeric "+key)
        return b[key]
    @staticmethod
    def string(b,key):
        if not isinstance(b.get(key),str) or len(b[key])>256:raise ValueError("Invalid "+key)
        return b[key]
    @staticmethod
    def boolean(b,key):
        if type(b.get(key)) is not bool:raise ValueError("Invalid "+key)
        return b[key]

def serve(profile,http_port=HTTP_PORT,mms_port=MMS_PORT,stack_path=None,stop=None,ready=None,service_mode=False):
    cfg=node_config(profile)
    with Service(("127.0.0.1",http_port),Handler) as srv:
        station=Station(APP,profile,stack_path,mms_port);srv.station=station;srv.actions=threading.RLock()
        station.demo=bool(cfg.get("demo"));station.service_mode=service_mode
        try:
            if service_mode and (cfg["role"]=="Standalone" or station.demo):raise RuntimeError("Configure a machine node with Station Administration before starting the service.")
            if service_mode and not station.mirror:raise RuntimeError("Station MMS startup failed: "+station.mms_error)
            srv.catalog=json.dumps(station.model["points"],separators=(",",":"),ensure_ascii=False).encode()
            srv.drawings={m["id"] for m in station.model["mimics"]}
            station.pair=NodePair(station,cfg)
            if ready:ready()
            if sys.stdout:print(f"{PRODUCT} | {cfg['role']} | http://127.0.0.1:{srv.server_port} | MMS {mms_port}",flush=True)
            if stop:
                def wait_service():stop.wait();srv.shutdown()
                threading.Thread(target=wait_service,daemon=True).start()
            try:srv.serve_forever(poll_interval=.2)
            except KeyboardInterrupt:pass
        finally:
            with srv.actions:
                if station.pair:station.pair.close()
                station.close()

if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("--state",type=Path,default=profile_dir())
    p.add_argument("--http-port",type=int,default=HTTP_PORT);p.add_argument("--mms-port",type=int,default=MMS_PORT)
    p.add_argument("--stack",type=Path,default=None);a=p.parse_args();serve(a.state,a.http_port,a.mms_port,a.stack)
