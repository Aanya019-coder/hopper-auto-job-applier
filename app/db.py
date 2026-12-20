import os, sqlite3
DB_PATH = os.getenv("DB_PATH", "data/hopper.db")
os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)

SCHEMA = """
CREATE TABLE IF NOT EXISTS profile(id INTEGER PRIMARY KEY CHECK(id=1), data TEXT NOT NULL, resume_path TEXT);
CREATE TABLE IF NOT EXISTS jobs(
  id INTEGER PRIMARY KEY AUTOINCREMENT, source TEXT, ext_id TEXT, company TEXT, title TEXT,
  location TEXT, url TEXT, description TEXT, apply_email TEXT,
  created TEXT DEFAULT CURRENT_TIMESTAMP, UNIQUE(source, ext_id));
CREATE TABLE IF NOT EXISTS applications(
  id INTEGER PRIMARY KEY AUTOINCREMENT, job_id INTEGER, status TEXT, subject TEXT, body TEXT,
  created TEXT DEFAULT CURRENT_TIMESTAMP, updated TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS yc_companies(
  slug TEXT PRIMARY KEY, name TEXT, website TEXT, one_liner TEXT, batch TEXT, locations TEXT,
  ats TEXT, token TEXT, checked INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS kv(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS messages(
  id INTEGER PRIMARY KEY AUTOINCREMENT, role TEXT, content TEXT, created TEXT DEFAULT CURRENT_TIMESTAMP);
"""

def conn():
    c = sqlite3.connect(DB_PATH)
    c.row_factory = sqlite3.Row
    return c

def init():
    c = conn(); c.executescript(SCHEMA)
    for col in ("note TEXT", "msgid TEXT", "last_sent TEXT", "followups INTEGER DEFAULT 0"):
        try: c.execute("ALTER TABLE applications ADD COLUMN " + col)
        except sqlite3.OperationalError: pass
    c.commit(); c.close()

def q(sql, args=()):
    c = conn()
    try:
        return [dict(r) for r in c.execute(sql, args).fetchall()]
    finally:
        c.close()

def run(sql, args=()):
    c = conn()
    try:
        cur = c.execute(sql, args); c.commit()
        return cur.lastrowid
    finally:
        c.close()
