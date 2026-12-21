import json, os, re
from . import db, llm, mailer

def _profile():
    r = db.q("SELECT data, resume_path FROM profile WHERE id=1")
    return (json.loads(r[0]["data"]), r[0]["resume_path"]) if r else ({}, None)

def apply(job_id, mode="review"):
    job = (db.q("SELECT * FROM jobs WHERE id=?", (job_id,)) or [None])[0]
    if not job: return {"error": "job not found"}
    profile, _ = _profile()
    if not profile: return {"error": "upload your resume first"}
    d = llm.draft(job, profile)
    status = "draft"
    app_id = db.run("INSERT INTO applications(job_id,status,subject,body) VALUES(?,?,?,?)",
                    (job_id, status, d["subject"], d["body"]))
    if mode == "auto":
        return send(app_id)
    return {"application_id": app_id, "status": "draft", "subject": d["subject"], "body": d["body"],
            "can_email": bool(job["apply_email"]), "url": job["url"]}

def send(app_id):
    a = (db.q("SELECT * FROM applications WHERE id=?", (app_id,)) or [None])[0]
    if not a: return {"error": "application not found"}
    job = db.q("SELECT * FROM jobs WHERE id=?", (a["job_id"],))[0]
    profile, resume = _profile()
    if not job["apply_email"] and re.search(r"(greenhouse|lever|ashby)$", job["source"] or "") and resume \
            and os.getenv("AUTOAPPLY", "true").lower() == "true":
        from . import autoapply
        status, note = autoapply.submit(job, a, profile, resume)
        _set(app_id, status, note)
        return {"application_id": app_id, "status": status, "note": note, "url": job["url"],
                "subject": a["subject"], "body": a["body"]}
    if not job["apply_email"]:
        # No email and no supported form: hand the user the ready package and the apply link.
        _set(app_id, "needs_manual", "No email or supported form")
        return {"application_id": app_id, "status": "needs_manual", "url": job["url"],
                "subject": a["subject"], "body": a["body"],
                "note": "No email on this role. Apply at the link; your cover note is ready."}
    from . import followups
    if followups.cap_left() <= 0:
        return {"application_id": app_id, "status": "draft", "note": "Daily email cap reached", "subject": a["subject"], "body": a["body"]}
    status, mid = mailer.send(job["apply_email"], a["subject"], a["body"], resume, profile.get("name", ""))
    note = None
    if status == "dry_run":
        if os.getenv("DRY_RUN", "true").lower() != "false":
            note = "Dry run: draft saved (set DRY_RUN=false to email)"
        else:
            note = "Connect Gmail (or set SMTP_USER / SMTP_PASS) — draft saved only"
    db.run("UPDATE applications SET msgid=?, last_sent=CURRENT_TIMESTAMP WHERE id=?", (mid, app_id))
    _set(app_id, status, note)
    return {"application_id": app_id, "status": status, "note": note, "to_email": job["apply_email"],
            "url": job["url"], "subject": a["subject"], "body": a["body"]}

def update(app_id, subject=None, body=None, status=None):
    if subject is not None or body is not None:
        db.run("UPDATE applications SET subject=COALESCE(?,subject), body=COALESCE(?,body) WHERE id=?", (subject, body, app_id))
    if status: _set(app_id, status)

def _set(app_id, status, note=None):
    db.run("UPDATE applications SET status=?, note=COALESCE(?,note), updated=CURRENT_TIMESTAMP WHERE id=?", (status, note, app_id))

def listing():
    return db.q("""SELECT a.id, a.status, a.note, a.subject, a.body, a.created, j.title, j.company, j.url, j.apply_email FROM applications a
                   JOIN jobs j ON j.id=a.job_id ORDER BY a.id DESC""")
