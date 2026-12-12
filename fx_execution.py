import sqlite3
class Intents:
    def __init__(self,path):
        self.db=sqlite3.connect(path)
        self.db.execute("CREATE TABLE IF NOT EXISTS intents(id TEXT PRIMARY KEY, strategy TEXT NOT NULL, payload TEXT NOT NULL, status TEXT NOT NULL)")
    def reserve(self,id,strategy,payload):
        with self.db:
            cur=self.db.execute("INSERT OR IGNORE INTO intents VALUES(?,?,?,?)",(id,strategy,payload,"UNKNOWN"))
            return cur.rowcount==1
