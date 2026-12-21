import os
import smtplib
from email.message import EmailMessage
from email.utils import make_msgid
from . import gmail_oauth


def _build_message(sender, to, subject, body, attachment=None, sender_name="", in_reply_to=None, mid=None):
    m = EmailMessage()
    m["From"] = f"{sender_name} <{sender}>".strip() if sender_name else sender
    m["To"] = to
    m["Subject"] = subject
    if mid:
        m["Message-ID"] = mid
    if in_reply_to:
        m["In-Reply-To"] = m["References"] = in_reply_to
    m.set_content(body)
    if attachment and os.path.exists(attachment):
        m.add_attachment(
            open(attachment, "rb").read(),
            maintype="application",
            subtype="pdf",
            filename=os.path.basename(attachment),
        )
    return m


def send(to, subject, body, attachment=None, sender_name="", in_reply_to=None):
    """-> (status, message_id). status: applied | dry_run"""
    user, pw = os.getenv("SMTP_USER"), os.getenv("SMTP_PASS")
    oauth_tok = gmail_oauth.get_tokens() if gmail_oauth.is_connected() else None
    sender_addr = (oauth_tok or {}).get("email") or user or "hopper.local"
    mid = make_msgid(domain=sender_addr.split("@")[-1])

    if os.getenv("DRY_RUN", "true").lower() != "false":
        print(f"[DRY RUN] to={to} subject={subject}\n{body}\n")
        return "dry_run", mid

    if oauth_tok:
        m = _build_message(sender_addr, to, subject, body, attachment, sender_name, in_reply_to, mid)
        gmail_oauth.send_raw_message(m.as_bytes())
        return "applied", mid

    if user and pw:
        m = _build_message(user, to, subject, body, attachment, sender_name, in_reply_to, mid)
        with smtplib.SMTP_SSL("smtp.gmail.com", 465) as s:
            s.login(user, pw)
            s.send_message(m)
        return "applied", mid

    print(f"[DRY RUN - NO GMAIL/SMTP] to={to} subject={subject}\n{body}\n")
    return "dry_run", mid
