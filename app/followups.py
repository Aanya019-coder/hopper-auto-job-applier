import datetime, os
from . import db, llm, mailer, applier

def emails_today():
    return db.q("SELECT COUNT(*) n FROM applications WHERE date(last_sent)=date('now')")[0]["n"]

def cap_left():
    return int(os.getenv("EMAIL_DAILY_CAP", "30")) - emails_today()

def in_window():
    a, b = (os.getenv("SEND_HOURS", "9-18").split("-") + ["18"])[:2]
    return int(a) <= datetime.datetime.now().hour < int(b)

def due():
    return db.q("""SELECT a.*, j.title, j.company, j.apply_email, j.location, j.source FROM applications a
        JOIN jobs j ON j.id=a.job_id
        WHERE a.status='applied' AND COALESCE(j.apply_email,'')!='' AND COALESCE(a.followups,0)<?
        AND a.last_sent IS NOT NULL AND julianday('now')-julianday(a.last_sent)>=? ORDER BY a.last_sent""",
        (int(os.getenv("MAX_FOLLOWUPS", "2")), float(os.getenv("FOLLOWUP_DAYS", "5"))))

def run():
    """Send due follow-ups as replies in the original thread. Returns number sent."""
    if not in_window(): return 0
    profile, _ = applier._profile(); sent = 0
    for a in due():
        if cap_left() <= 0: break
        body = llm.followup(a, profile, (a["followups"] or 0) + 1)
        status, mid = mailer.send(a["apply_email"], "Re: " + a["subject"], body, None, profile.get("name", ""), a["msgid"])
        if status == "applied":
            db.run("UPDATE applications SET followups=COALESCE(followups,0)+1, last_sent=CURRENT_TIMESTAMP, updated=CURRENT_TIMESTAMP WHERE id=?", (a["id"],))
            sent += 1
    return sent
