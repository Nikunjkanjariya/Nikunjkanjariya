"""Local workstation accounts. Credentials and sessions stay on the individual PC."""
import hashlib
import hmac
import secrets
import sqlite3
import threading
import time

class Accounts:
    def __init__(self, profile):
        self.lock = threading.RLock()
        self.db = sqlite3.connect(profile / "accounts.sqlite3", check_same_thread=False)
        self.db.execute("CREATE TABLE IF NOT EXISTS account(name TEXT PRIMARY KEY COLLATE NOCASE,salt BLOB,digest BLOB,role TEXT,failed INTEGER DEFAULT 0,retry_after INTEGER DEFAULT 0)")
        self.sessions = {}
        self.unknown_attempts = []
        self.dummy_salt = secrets.token_bytes(16)

    @staticmethod
    def digest(password, salt):
        return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 600000)

    def provision(self, name, password, role):
        name = name.strip()
        if not 1 <= len(name) <= 64 or not name.isprintable() or role not in ("operator", "engineer"):
            raise ValueError("Enter a valid account name and role.")
        if not 12 <= len(password) <= 256:
            raise ValueError("Use a passphrase of 12 to 256 characters.")
        salt = secrets.token_bytes(16)
        with self.lock, self.db:
            self.db.execute("INSERT INTO account(name,salt,digest,role) VALUES(?,?,?,?) ON CONFLICT(name) DO UPDATE SET salt=excluded.salt,digest=excluded.digest,role=excluded.role,failed=0,retry_after=0",
                            (name,salt,self.digest(password,salt),role))
            self.sessions = {k:v for k,v in self.sessions.items() if v[0].casefold()!=name.casefold()}

    def login(self, name, password):
        if not isinstance(name,str) or not isinstance(password,str) or len(name)>64 or len(password)>256:
            raise ValueError("Invalid account or passphrase.")
        with self.lock, self.db:
            row = self.db.execute("SELECT name,salt,digest,role,failed,retry_after FROM account WHERE name=?", (name.strip(),)).fetchone()
            now = time.time()
            self.unknown_attempts = [t for t in self.unknown_attempts if t > now-30]
            if (row and row[5]>now) or (not row and len(self.unknown_attempts)>=6):
                raise ValueError("Sign-in temporarily delayed. Try again in a moment.")
            given = self.digest(password,row[1] if row else self.dummy_salt)
            if not row or not hmac.compare_digest(given,row[2]):
                if row:
                    fails=row[4]+1
                    self.db.execute("UPDATE account SET failed=?,retry_after=? WHERE name=?", (fails,int(now)+min(60,2**min(fails-4,6)) if fails>=5 else 0,row[0]))
                    self.db.commit()
                else:self.unknown_attempts.append(now)
                raise ValueError("Invalid account or passphrase.")
            self.db.execute("UPDATE account SET failed=0,retry_after=0 WHERE name=?",(row[0],))
            token=secrets.token_urlsafe(32)
            self.sessions={k:v for k,v in self.sessions.items() if v[2]>now}
            self.sessions[token]=(row[0],row[3],now+8*3600,row[1])
            return token,{"name":row[0],"role":row[3]}

    def demo_session(self):
        with self.lock:
            now=time.time()
            self.sessions={k:v for k,v in self.sessions.items() if v[2]>now}
            token=secrets.token_urlsafe(32)
            self.sessions[token]=("FAT operator","engineer",now+8*3600,None)
            return token

    def session(self, token):
        with self.lock:
            row=self.sessions.get(token)
            if row and row[2]>time.time():
                if row[3] is None:return {"name":row[0],"role":row[1],"demo":True}
                current=self.db.execute("SELECT salt,role FROM account WHERE name=?",(row[0],)).fetchone()
                if current and hmac.compare_digest(current[0],row[3]) and current[1]==row[1]:
                    return {"name":row[0],"role":row[1]}
            self.sessions.pop(token,None)
            return None

    def logout(self, token):
        with self.lock:self.sessions.pop(token,None)

    def close(self):
        with self.lock:self.db.close()
