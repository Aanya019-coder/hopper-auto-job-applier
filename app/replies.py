"""Read-only inbox scan (IMAP). Marks applications replied / interview / rejected, or needs_manual on bounce, so follow-ups stop."""
import datetime
import email
import imaplib
import os
import re
from email.utils import parseaddr
from . import db, gmail_oauth

GENERIC = {"gmail.com", "yahoo.com", "outlook.com", "hotmail.com", "icloud.com", "proton.me"}
POS = re.compile(r"interview|schedule|availability|next steps|assessment|take-home|quick call|chat with", re.I)
NEG = re.compile(r"unfortunately|regret to|not (be )?moving forward|other candidates|will not be proceeding|decided not to", re.I)
BOUNCE_SENDER = re.compile(r"mailer-daemon|postmaster|mail-daemon", re.I)
BOUNCE_SUBJ = re.compile(r"delivery status notification|undeliverable|returned mail|failure notice|address not found|user unknown", re.I)
EMAIL_RX = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")


def classify(text):
    return "rejected" if NEG.search(text) else "interview" if POS.search(text) else "replied"


def is_bounce(sender, subject):
    return bool(BOUNCE_SENDER.search(sender or "") or BOUNCE_SUBJ.search(subject or ""))


def extract_bounced_recipient(body, known_emails):
    for m in EMAIL_RX.findall((body or "").lower()):
        if m in known_emails:
            return m
    return None


def _body(m):
    parts = []
    for part in (m.walk() if m.is_multipart() else [m]):
        if part.get_content_type() in ("text/plain", "message/delivery-status"):
            parts.append((part.get_payload(decode=True) or b"").decode(errors="ignore")[:2500])
    return "\n".join(parts)[:4000]


def _process_message(sender, subj, body, my_email, by_addr, by_dom):
    if is_bounce(sender, subj):
        bounced_to = extract_bounced_recipient(body + " " + subj, by_addr)
        if bounced_to and bounced_to in by_addr:
            a = by_addr[bounced_to]
            db.run(
                "UPDATE applications SET status='needs_manual', note=?, updated=CURRENT_TIMESTAMP WHERE id=? AND status='applied'",
                (f"Bounced email to {bounced_to}", a["id"]),
            )
            return 1
        return 0
    if not sender or (my_email and sender == my_email.lower()):
        return 0
    a = by_addr.get(sender) or by_dom.get(sender.split("@")[-1])
    if not a:
        return 0
    status = classify(subj + " " + body)
    db.run(
        "UPDATE applications SET status=?, note=?, updated=CURRENT_TIMESTAMP WHERE id=? AND status='applied'",
        (status, f"Reply from {sender}", a["id"]),
    )
    return 1


def check(days=14):
    apps = db.q(
        """SELECT a.id, a.msgid, a.subject, LOWER(j.apply_email) em FROM applications a JOIN jobs j ON j.id=a.job_id
           WHERE a.status='applied' AND COALESCE(j.apply_email,'')!=''"""
    )
    if not apps:
        return 0
    by_addr = {a["em"]: a for a in apps}
    by_dom = {a["em"].split("@")[-1]: a for a in apps if a["em"].split("@")[-1] not in GENERIC}
    n = 0

    if gmail_oauth.is_connected():
        my_email = (gmail_oauth.get_tokens() or {}).get("email", "")
        try:
            for item in gmail_oauth.list_recent_messages(days=days):
                sender = parseaddr(item.get("from", ""))[1].lower()
                n += _process_message(sender, item.get("subject", ""), item.get("body", ""), my_email, by_addr, by_dom)
        except Exception as e:
            print("gmail oauth check failed:", e)
        return n

    user, pw = os.getenv("SMTP_USER"), os.getenv("SMTP_PASS")
    if not (user and pw):
        return 0
    try:
        M = imaplib.IMAP4_SSL("imap.gmail.com")
        M.login(user, pw)
        M.select("INBOX", readonly=True)
        since = (datetime.date.today() - datetime.timedelta(days=days)).strftime("%d-%b-%Y")
        ids = M.search(None, f'(SINCE "{since}")')[1][0].split()[-200:]
        for i in ids:
            msg = email.message_from_bytes(M.fetch(i, "(BODY.PEEK[])")[1][0][1])
            sender = parseaddr(msg.get("From", ""))[1].lower()
            subj = str(msg.get("Subject", ""))
            body = _body(msg)
            n += _process_message(sender, subj, body, user, by_addr, by_dom)
        M.logout()
    except Exception as e:
        print("imap check failed:", e)
    return n
