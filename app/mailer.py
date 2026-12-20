import os, smtplib
from email.message import EmailMessage
from email.utils import make_msgid

def send(to, subject, body, attachment=None, sender_name="", in_reply_to=None):
    """-> (status, message_id). status: applied | dry_run"""
    user, pw = os.getenv("SMTP_USER"), os.getenv("SMTP_PASS")
    mid = make_msgid(domain=(user or "hopper.local").split("@")[-1])
    if os.getenv("DRY_RUN", "true").lower() != "false" or not (user and pw):
        print(f"[DRY RUN] to={to} subject={subject}\n{body}\n")
        return "dry_run", mid
    m = EmailMessage()
    m["From"], m["To"], m["Subject"], m["Message-ID"] = f"{sender_name} <{user}>".strip(), to, subject, mid
    if in_reply_to: m["In-Reply-To"] = m["References"] = in_reply_to
    m.set_content(body)
    if attachment and os.path.exists(attachment):
        m.add_attachment(open(attachment, "rb").read(), maintype="application", subtype="pdf",
                         filename=os.path.basename(attachment))
    with smtplib.SMTP_SSL("smtp.gmail.com", 465) as s:
        s.login(user, pw); s.send_message(m)
    return "applied", mid
