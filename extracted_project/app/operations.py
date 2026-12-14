"""Station annunciation and an isolated FAT command desk. This module has no IED transport."""
import json
import secrets
import time

def ms():
    return time.time_ns()//1_000_000

def rows(cursor):
    keys=[d[0] for d in cursor.description]
    return [dict(zip(keys,row)) for row in cursor]

SCENARIOS = {"normal":"Ready / normal feedback","local":"Local control selected","interlocked":"Permissive denied",
             "bad-quality":"Feedback unavailable","no-feedback":"Feedback timeout","negative-feedback":"Negative feedback"}
TEST_POINT = -1000
TEST_RULE = "FAT.Contact.Set"

class Operations:
    def __init__(self, station):
        self.s=station
        self.db=station.db
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS alarm_occurrence(
                seq INTEGER PRIMARY KEY, rule TEXT, point INTEGER, label TEXT, state TEXT, source TEXT,
                appeared INTEGER, first_source INTEGER, returned INTEGER, return_source INTEGER,
                acked INTEGER, ack_by TEXT, cleared INTEGER, clear_by TEXT, audible INTEGER, gravity TEXT);
            CREATE UNIQUE INDEX IF NOT EXISTS one_active_alarm ON alarm_occurrence(rule) WHERE returned IS NULL;
            CREATE TABLE IF NOT EXISTS command_run(
                ref TEXT PRIMARY KEY, point INTEGER, label TEXT, bay TEXT, action TEXT, who TEXT, owner TEXT,
                term TEXT, scenario TEXT, status TEXT, created INTEGER, expires INTEGER, due INTEGER, finished INTEGER);
            CREATE UNIQUE INDEX IF NOT EXISTS one_command_selection ON command_run(point) WHERE status IN ('Selected','Awaiting feedback');
            CREATE TABLE IF NOT EXISTS virtual_equipment(point INTEGER PRIMARY KEY,feedback TEXT,updated INTEGER);
            CREATE TABLE IF NOT EXISTS last_sample(point INTEGER PRIMARY KEY,body TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS station_option(key TEXT PRIMARY KEY,value TEXT NOT NULL);
        """)
        self.commands={p["n"]:p for p in station.points.values() if p.get("command")}
        self.rules={}
        for n,p in station.points.items():
            if (p["read"] or {}).get("kind")!="SPS":continue
            verified=[r for r in p["rules"] if r["state"] in ("SET","RESET") and r.get("generation") in ("Appearance","AppearanceDisappearance") and
                      r.get("clearing")=="Manual" and r.get("delay")=="0" and r.get("dependent") is False and r.get("ruleId")]
            if verified:self.rules[n]=verified
        self.rule_count=sum(len(group) for group in self.rules.values())

    def log(self,n,category,detail,when=None):
        p=self.s.points.get(n,{})
        self.db.execute("INSERT INTO events(received,point,label,category,detail) VALUES(?,?,?,?,?)",
                        (ms() if when is None else when,n,p.get("label","FAT annunciator" if n==TEST_POINT else ""),category,detail))

    def option(self,key,default=""):
        row=self.db.execute("SELECT value FROM station_option WHERE key=?",(key,)).fetchone()
        return row[0] if row else default

    def set_option(self,key,value):
        self.db.execute("INSERT INTO station_option VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",(key,value))

    def reset_pending(self,why):
        now=ms()
        with self.db:
            for ref,n,status in list(self.db.execute("SELECT ref,point,status FROM command_run WHERE status IN ('Selected','Awaiting feedback')")):
                end="Cancelled on role change" if status=="Selected" else "Feedback indeterminate"
                self.db.execute("UPDATE command_run SET status=?,finished=? WHERE ref=?",(end,now,ref))
                self.log(n,"FAT command",end+" · "+why,now)

    def observe(self,n,sample):
        # Unknown, old, substituted and test data cannot create or return a field alarm.
        if sample.get("q")!=0 or sample.get("status")!="MMS read" or type(sample.get("value")) is not bool:return
        for rule in self.rules.get(n,()):
            self.evaluate(n,self.s.points[n]["label"],rule,"Station",sample["value"]==(rule["state"]=="SET"),sample.get("sourceTime"),sample["received"])

    def evaluate(self,n,label,rule,source,asserted,source_ts,received):
        existing=self.db.execute("SELECT seq FROM alarm_occurrence WHERE rule=? AND returned IS NULL",(rule["ruleId"],)).fetchone()
        if asserted and not existing:
            self.db.execute("""INSERT INTO alarm_occurrence(rule,point,label,state,source,appeared,first_source,audible,gravity)
                            VALUES(?,?,?,?,?,?,?,?,?)""",(rule["ruleId"],n,label,rule["state"],source,received,source_ts,int(rule["audible"]),rule["gravity"]))
            self.log(n,"Alarm appeared",label+" · "+rule["state"],received)
        elif not asserted and existing:
            self.db.execute("UPDATE alarm_occurrence SET returned=?,return_source=? WHERE seq=?",(received,source_ts,existing[0]))
            self.log(n,"Alarm returned",label,received)

    def training_alarm(self,asserted,actor):
        now=ms()
        with self.s.lock,self.db:
            self.evaluate(TEST_POINT,"FAT annunciator",{"ruleId":TEST_RULE,"state":"SET","audible":True,"gravity":"1"},
                          "FAT",asserted,now,now)
            self.log(TEST_POINT,"FAT contact",("Set" if asserted else "Reset")+" · "+actor)

    def alarm_action(self,seq,action,actor):
        with self.s.lock,self.db:
            row=self.db.execute("SELECT point,acked,returned,cleared FROM alarm_occurrence WHERE seq=?",(seq,)).fetchone()
            if not row:raise ValueError("Alarm occurrence was not found.")
            n,acked,returned,cleared=row
            if action=="ack":
                if acked or cleared:raise ValueError("This occurrence has already been acknowledged.")
                self.db.execute("UPDATE alarm_occurrence SET acked=?,ack_by=? WHERE seq=?",(ms(),actor,seq))
            elif action=="clear":
                if not acked or not returned or cleared:raise ValueError("Manual clear requires an acknowledged alarm that has returned.")
                self.db.execute("UPDATE alarm_occurrence SET cleared=?,clear_by=? WHERE seq=?",(ms(),actor,seq))
            else:raise ValueError("Unknown alarm action.")
            self.log(n,"Alarm "+("acknowledged" if action=="ack" else "cleared"),f"Occurrence {seq} · {actor}")

    def alarms(self,history=False):
        with self.s.lock:
            clause="" if history else "WHERE cleared IS NULL"
            items=rows(self.db.execute("SELECT * FROM alarm_occurrence "+clause+" ORDER BY (returned IS NULL) DESC,(acked IS NULL) DESC,seq DESC LIMIT 750"))
            for item in items:
                sample=self.s.samples.get(item["point"],{})
                item["inputQuality"]="Virtual contact" if item["source"]=="FAT" else sample.get("quality","Awaiting fresh source")
            return items

    def counts(self):
        with self.s.lock:
            row=self.db.execute("SELECT COUNT(*),COUNT(CASE WHEN acked IS NULL THEN 1 END) FROM alarm_occurrence WHERE cleared IS NULL").fetchone()
        return {"open":row[0],"unack":row[1],"enabledRules":self.rule_count}

    def tick(self,now=None):
        now=ms() if now is None else now
        with self.s.lock,self.db:
            query="""SELECT ref,point,action,who,scenario,status FROM command_run
                     WHERE (status='Selected' AND expires<=?) OR (status='Awaiting feedback' AND due<=?)"""
            for ref,n,action,who,scenario,status in self.db.execute(query,(now,now)).fetchall():
                if status=="Selected":end="Selection expired"
                elif scenario=="no-feedback":end="Feedback timeout"
                elif scenario=="negative-feedback":end="Negative feedback"
                else:
                    end="FAT feedback confirmed"
                    self.db.execute("INSERT INTO virtual_equipment VALUES(?,?,?) ON CONFLICT(point) DO UPDATE SET feedback=excluded.feedback,updated=excluded.updated",(n,action,now))
                self.db.execute("UPDATE command_run SET status=?,finished=? WHERE ref=?",(end,now,ref))
                self.log(n,"FAT command",f"{action} · {end} · {who}",now)

    def select(self,n,action,scenario,actor,session,term):
        self.tick()
        p=self.commands.get(n)
        if not p or action not in {a["label"] for a in p["command"]["actions"]}:raise ValueError("Choose an operation configured for this point.")
        if scenario not in SCENARIOS:raise ValueError("Unknown test equipment condition.")
        if scenario in ("local","interlocked","bad-quality"):
            with self.s.lock,self.db:self.log(n,"FAT selection blocked",SCENARIOS[scenario]+" · "+actor)
            raise ValueError("Selection blocked · "+SCENARIOS[scenario])
        now=ms();ref=secrets.token_urlsafe(16)
        with self.s.lock,self.db:
            if self.db.execute("SELECT 1 FROM command_run WHERE point=? AND status IN ('Selected','Awaiting feedback')",(n,)).fetchone():raise ValueError("This point has a pending command.")
            self.db.execute("INSERT INTO command_run VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (ref,n,p["label"],p["bay"],action,actor,session,term,scenario,"Selected",now,now+30000,None,None))
            self.log(n,"FAT command",f"Selected {action} · {actor}",now)
        return {"ref":ref,"expires":now+30000,"action":action,"label":p["label"],"bay":p["bay"],"status":"Selected"}

    def decide(self,ref,confirm,actor,session,term):
        self.tick();now=ms()
        with self.s.lock,self.db:
            r=self.db.execute("SELECT point,who,owner,term,scenario,status,action FROM command_run WHERE ref=?",(ref,)).fetchone()
            if not r or r[1]!=actor or r[2]!=session or r[3]!=term:raise ValueError("Selection belongs to another session or server term.")
            if r[5]!="Selected":raise ValueError("The selection is already finished or expired.")
            state="Awaiting feedback" if confirm else "Cancelled"
            due=now+(5000 if r[4]=="no-feedback" else 1000) if confirm else None
            self.db.execute("UPDATE command_run SET status=?,due=?,finished=? WHERE ref=?",(state,due,None if confirm else now,ref))
            self.log(r[0],"FAT command",r[6]+" · "+state+" · "+actor,now)
            return {"ref":ref,"status":state}

    def command_log(self):
        with self.s.lock:
            return rows(self.db.execute("""SELECT created,point,label,bay,action,who,scenario,status,finished,
                    (SELECT feedback FROM virtual_equipment v WHERE v.point=c.point) AS feedback FROM command_run c ORDER BY created DESC,rowid DESC LIMIT 120"""))
