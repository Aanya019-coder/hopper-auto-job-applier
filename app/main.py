import asyncio, hashlib, json, os
from typing import Optional
from dotenv import load_dotenv
load_dotenv()
from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, RedirectResponse
from pydantic import BaseModel
from . import applier, db, gmail_oauth, jobs, llm, matching, yc, autopilot

db.init()
app = FastAPI(title="Hopper")
RESUME = "data/resume.pdf"

class Chat(BaseModel): message: str
class Apply(BaseModel): job_id: int; mode: str = "review"
class Referral(BaseModel): job_id: int; contact_name: str = ""
class ReferralSend(BaseModel): to_email: str; subject: str; body: str
class Post(BaseModel): text: str
class Edit(BaseModel): subject: Optional[str] = None; body: Optional[str] = None; status: Optional[str] = None

def profile():
    r = db.q("SELECT data FROM profile WHERE id=1")
    return json.loads(r[0]["data"]) if r else {}

@app.get("/")
def index(): return FileResponse("frontend/index.html")

@app.post("/api/resume")
async def resume(file: UploadFile = File(...)):
    from pypdf import PdfReader
    open(RESUME, "wb").write(await file.read())
    try:
        reader = PdfReader(RESUME)
        text = "\n".join(p.extract_text() or "" for p in reader.pages)
        links = []
        for page in reader.pages:
            for annot in page.get("/Annots") or []:
                try:
                    obj = annot.get_object()
                    uri = (obj.get("/A") or {}).get("/URI")
                    if uri and str(uri) not in links:
                        links.append(str(uri))
                except Exception:
                    pass
    except Exception:
        raise HTTPException(400, "Could not read this PDF")
    if len(text.strip()) < 50: raise HTTPException(400, "No text found in this PDF. Upload a text-based resume.")
    p = llm.extract_profile(text, extra_links=links)
    db.run("INSERT INTO profile(id,data,resume_path) VALUES(1,?,?) ON CONFLICT(id) DO UPDATE SET data=excluded.data, resume_path=excluded.resume_path",
           (json.dumps(p), RESUME))
    return p

@app.get("/api/profile")
def get_profile(): return profile()

@app.put("/api/profile")
def put_profile(p: dict):
    db.run("INSERT INTO profile(id,data,resume_path) VALUES(1,?,?) ON CONFLICT(id) DO UPDATE SET data=excluded.data",
           (json.dumps(p), RESUME if os.path.exists(RESUME) else None))
    return p

@app.post("/api/jobs/refresh")
async def refresh():
    fetched = await jobs.fetch_all()
    return {"fetched": len(fetched), "new": jobs.upsert(fetched)}

@app.get("/api/jobs")
def list_jobs(q: str = "", location: str = "", yc_only: bool = False):
    return matching.search(q, location or None, 30, profile().get("skills"), yc_only)

@app.post("/api/posts")
def add_post(p: Post):
    norm = " ".join((p.text or "").split()).lower()
    ext_id = hashlib.sha256(norm.encode("utf-8")).hexdigest()[:24]
    existing = db.q("SELECT id, company, title, location, apply_email FROM jobs WHERE source='post' AND ext_id=?", (ext_id,))
    if existing:
        row = existing[0]
        return {"job_id": row["id"], "duplicate": True, "company": row["company"],
                "title": row["title"], "location": row["location"], "apply_email": row["apply_email"]}
    d = llm.extract_post(p.text)
    jid = db.run("INSERT INTO jobs(source,ext_id,company,title,location,url,description,apply_email) VALUES('post',?,?,?,?,?,?,?)",
                 (ext_id, d.get("company") or "Unknown", d.get("title") or "Role",
                  d.get("location") or "", "", d.get("description") or p.text, d.get("apply_email")))
    return {"job_id": jid, "duplicate": False, **d}

@app.post("/api/contacts")
def add_contacts(body: dict):
    """CSV lines: email,name,company,role. Name is stored in `location` for greeting."""
    n = 0
    for line in (body.get("csv") or "").splitlines():
        parts = [x.strip() for x in line.split(",")] + ["", "", ""]
        if "@" not in parts[0]: continue
        db.run("INSERT OR IGNORE INTO jobs(source,ext_id,company,title,location,url,description,apply_email) VALUES('contact',?,?,?,?,?,?,?)",
               (parts[0].lower(), parts[2] or parts[0].split("@")[-1], parts[3] or "Internship", parts[1], "",
                f"Outreach to {parts[1]} at {parts[2]}", parts[0].lower())); n += 1
    return {"queued": n}

@app.post("/api/chat")
def chat(c: Chat):
    hist = db.q("SELECT role, content FROM messages ORDER BY id DESC LIMIT 10")[::-1]
    reply, cards = llm.chat(c.message, hist, profile())
    db.run("INSERT INTO messages(role,content) VALUES('user',?)", (c.message,))
    db.run("INSERT INTO messages(role,content) VALUES('assistant',?)", (reply,))
    return {"reply": reply, "jobs": cards}

@app.post("/api/apply")
def apply(a: Apply): return applier.apply(a.job_id, a.mode)

@app.post("/api/referral")
def referral(r: Referral):
    job = (db.q("SELECT * FROM jobs WHERE id=?", (r.job_id,)) or [None])[0]
    if not job: raise HTTPException(404, "job not found")
    p = profile()
    if not p: raise HTTPException(400, "upload your resume first")
    contact = (db.q(
        "SELECT apply_email, location FROM jobs WHERE source='contact' AND LOWER(company)=LOWER(?) AND COALESCE(apply_email,'')!='' ORDER BY id DESC LIMIT 1",
        (job["company"],),
    ) or [None])[0]
    to_email = (contact["apply_email"] if contact else "") or (job["apply_email"] or "")
    contact_name = r.contact_name or (contact["location"] if contact else "")
    d = llm.draft_referral(job, p, contact_name)
    return {"job_id": r.job_id, "company": job["company"], "title": job["title"], "url": job["url"],
            "to_email": to_email, "contact_name": contact_name, **d}

@app.post("/api/referral/send")
def referral_send(r: ReferralSend):
    from . import followups, mailer
    if "@" not in (r.to_email or ""): raise HTTPException(400, "Enter a valid recipient email")
    if followups.cap_left() <= 0: raise HTTPException(429, "Daily email cap reached")
    p, resume = applier._profile()
    status, _ = mailer.send(r.to_email.strip(), r.subject, r.body, resume, p.get("name", ""))
    note = "Referral email sent!" if status == "applied" else "Dry run: referral drafted (set DRY_RUN=false & SMTP creds to send)"
    return {"status": status, "note": note, "to_email": r.to_email.strip()}

@app.post("/api/applications/{app_id}/send")
def send(app_id: int, e: Optional[Edit] = None):
    if e: applier.update(app_id, e.subject, e.body)
    return applier.send(app_id)

@app.patch("/api/applications/{app_id}")
def patch(app_id: int, e: Edit):
    applier.update(app_id, e.subject, e.body, e.status); return {"ok": True}

@app.get("/api/applications")
def apps(): return applier.listing()

@app.post("/api/yc/refresh")
async def yc_refresh(limit: int = 200):
    if not yc.status["running"]:
        asyncio.create_task(yc.refresh(limit))
    return yc.status

@app.get("/api/yc/status")
def yc_status(): return yc.status

@app.on_event("startup")
async def _resume_autopilot():
    if db.q("SELECT COUNT(*) n FROM jobs")[0]["n"] == 0:
        async def _seed():
            try:
                jobs.upsert(await jobs.fetch_all())
            except Exception as e:
                print("startup job seed failed:", e)
        asyncio.create_task(_seed())
    if autopilot.cfg()["enabled"]: autopilot.start()

@app.get("/api/autopilot")
def ap_get(): return {**autopilot.cfg(), "running": autopilot.state["running"], "log": autopilot.state["log"], "today": autopilot.today()}

@app.post("/api/autopilot")
def ap_set(body: dict):
    c = {**autopilot.cfg(), **body}; autopilot.save(c)
    autopilot.start() if c["enabled"] else autopilot.stop()
    return ap_get()

@app.post("/api/autopilot/run")
async def ap_run_once():
    if not profile(): raise HTTPException(400, "upload your resume first")
    asyncio.create_task(autopilot.cycle())
    return {"started": True}

def _gmail_redirect_uri(request: Request):
    env_uri = (os.getenv("GOOGLE_REDIRECT_URI") or "").strip()
    if env_uri: return env_uri
    uri = str(request.url_for("gmail_callback"))
    if request.headers.get("x-forwarded-proto") == "https" and uri.startswith("http://"):
        uri = "https://" + uri[7:]
    return uri

@app.get("/api/gmail/status")
def gmail_status():
    return gmail_oauth.status()

@app.get("/api/gmail/login")
def gmail_login(request: Request):
    if not gmail_oauth.get_client_config():
        raise HTTPException(400, "Google OAuth client not configured")
    return RedirectResponse(gmail_oauth.auth_url(_gmail_redirect_uri(request)))

@app.get("/api/gmail/callback", name="gmail_callback")
def gmail_callback(request: Request, code: str = "", error: str = ""):
    if error:
        raise HTTPException(400, f"Google OAuth error: {error}")
    if not code:
        raise HTTPException(400, "Missing OAuth code")
    gmail_oauth.exchange_code(code, _gmail_redirect_uri(request))
    return RedirectResponse("/")

@app.post("/api/gmail/disconnect")
def gmail_disconnect():
    gmail_oauth.disconnect()
    return gmail_oauth.status()
