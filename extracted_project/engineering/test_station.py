"""Offline acceptance checks. All network reads use a local synthetic IEC 61850 server."""
import argparse
import csv
import gzip
import io
import json
import os
import sys
import tempfile
import time
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT/"app"))
from mms import Stack, Mirror, Reader, BENCH, TEST, INVALID_OLD, STANDARD_LEAF
from station import Station
from server import Service, Handler

def wait_until(condition, timeout=14):
    until=time.monotonic()+timeout
    while time.monotonic()<until:
        if condition():return
        time.sleep(.08)
    raise AssertionError("Timed out waiting for a local test condition")

STACK=None

class StationTest(unittest.TestCase):
    def test_full_session(self):
        with tempfile.TemporaryDirectory() as directory:
            profile=Path(directory)
            station=Station(ROOT/"app",profile,STACK,19312)
            self.addCleanup(lambda: station.close() if station.mirror else None)
            self.assertTrue(station.mirror,station.mms_error)
            self.assertEqual(len(station.points),6530);self.assertEqual(station.model["localAlarms"],3264)
            self.assertEqual(len(station.info["mimics"]),46);self.assertEqual(station.info["counts"]["CO"],879)
            self.assertEqual(len([p for p in station.points.values() if p["read"]]),5380)
            pts=station.points.values();self.assertFalse(any(p["read"] for p in pts if p["fc"]=="CO"))
            self.assertEqual(station.state()["watch"],[]);self.assertFalse(station.state()["running"])
            self.assertEqual(len(station.bench()),4)
            conflict={k for k,d in station.devices.items() if d["backupHost"] and d["surveyHost"] and d["backupHost"]!=d["surveyHost"]}
            self.assertEqual(len(conflict),1)
            cp=next(p for p in pts if p["ied"] in conflict and p["read"])
            with self.assertRaises(ValueError):station.set_watch(cp["n"],True)
            selected=station.choose_endpoint(cp["ied"],"backup")
            self.assertEqual(selected["host"],station.devices[cp["ied"]]["backupHost"])
            station.set_watch(cp["n"],True)
            station.choose_endpoint(cp["ied"],"hold")
            self.assertNotIn(cp["n"],station.watch)
            register=list(csv.reader(io.StringIO(station.export("points").decode("utf-8-sig"))))
            self.assertEqual(len(register)-1,6530);self.assertEqual(len({r[0] for r in register[1:]}),6530)
            # Only in-memory test fixtures are pointed at the local peer. The shipped project remains byte-for-byte untouched.
            peer=Mirror(station.stack,[],19313);self.addCleanup(peer.close)
            p=next(p for p in pts if p["read"] and p["read"]["kind"]=="MV" and station.devices[p["ied"]]["host"])
            n=p["n"];p["read"]={"ref":"KGSMONBench/GGIO1.AnIn1","kind":"MV","fc":"MX","leaf":"mag.f","q":"q","t":"t"}
            station.devices[p["ied"]].update(host="127.0.0.1",port=19313)
            mirror_read=dict(p["read"],ref=p["mirror"])
            monitor=Reader(station.stack,"127.0.0.1",19312);self.addCleanup(monitor.close)
            self.assertEqual(monitor.read(mirror_read)[1],INVALID_OLD)
            station.set_watch(n,True);station.acquire(True)
            wait_until(lambda: station.state()["samples"].get(n,{}).get("value")==66.25)
            value,q,ts,raw=monitor.read(mirror_read);self.assertEqual((value,q),(66.25,TEST))
            sample=station.state()["samples"][n];self.assertEqual(ts,sample["sourceTime"]);self.assertEqual(raw[-1],sample["timeFlags"])
            self.assertEqual(len([r for r in station.history(point=n) if r["category"]=="Sample change"]),1)
            peer.close();wait_until(lambda: (station.state()["samples"][n]["q"]&3)==2)
            self.assertEqual(monitor.read(mirror_read)[1]&(128|3),INVALID_OLD)
            recovered=Mirror(station.stack,[],19313)
            self.addCleanup(recovered.close)
            wait_until(lambda: station.state()["samples"][n]["q"]==TEST,timeout=20)
            self.assertEqual(monitor.read(mirror_read)[:2],(66.25,TEST))
            station.acquire(False)
            self.assertEqual(monitor.read(mirror_read)[1]&(128|3),INVALID_OLD)
            monitor.close();recovered.close();station.close()
            reopened=Station(ROOT/"app",profile,STACK,19312)
            try:
                self.assertFalse(reopened.running);self.assertIn(n,reopened.watch);self.assertEqual(reopened.samples,{})
                self.assertTrue(any(r["category"]=="Sample change" for r in reopened.history(point=n)))
                self.assertEqual(reopened.bench()[2]["value"],66.25)
                with Service(("127.0.0.1",0),Handler) as http:
                    http.station=reopened;http.catalog=b"[]";http.actions=threading.RLock();http.drawings={m["id"] for m in reopened.info["mimics"]}
                    th=threading.Thread(target=http.serve_forever,daemon=True);th.start()
                    base="http://127.0.0.1:"+str(http.server_port)
                    get=urllib.request.build_opener(urllib.request.ProxyHandler({})).open
                    try:
                        with get(base+"/api/model") as r:self.assertEqual(json.load(r)["total"],6530)
                        denied=urllib.request.Request(base+"/api/bench",data=b"{}",headers={"Content-Type":"application/json"})
                        with self.assertRaises(urllib.error.HTTPError) as blocked:get(denied)
                        self.assertEqual(blocked.exception.code,403)
                        req=urllib.request.Request(base+"/api/bench",data=b"{}",headers={"Content-Type":"application/json","Origin":base,"X-Station-Session":reopened.token})
                        with get(req) as r:self.assertEqual(len(json.load(r)),4)
                        with get(base+"/drawing/Wnd-1.Mim-6") as r:self.assertIn(b"data-point=",r.read())
                        with get(base+"/api/export/events") as r:self.assertIn(b"Source UTC",r.read())
                    finally:http.shutdown();th.join()
            finally:reopened.close()

if __name__=="__main__":
    parser=argparse.ArgumentParser();parser.add_argument("--stack",default=None);a=parser.parse_args();STACK=a.stack
    unittest.main(argv=[sys.argv[0]],verbosity=2)
