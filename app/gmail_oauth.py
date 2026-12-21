"""Gmail OAuth 2.0 (Web Application) helper using httpx + SQLite kv store."""

from __future__ import annotations

import base64
import glob
import json
import os
import time
from urllib.parse import urlencode
import httpx
from . import db

SCOPES = "https://www.googleapis.com/auth/gmail.send https://www.googleapis.com/auth/gmail.readonly"
KV_KEY = "gmail_oauth"


def get_client_config():
    """Load OAuth client config from env vars or local client_secret*.json."""
    cid = (os.getenv("GOOGLE_CLIENT_ID") or "").strip()
    csec = (os.getenv("GOOGLE_CLIENT_SECRET") or "").strip()
    if cid and csec:
        return {
            "client_id": cid,
            "client_secret": csec,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
        }
    path = (os.getenv("GOOGLE_CLIENT_SECRET_FILE") or "").strip()
    candidates = [path] if path and os.path.exists(path) else sorted(glob.glob("client_secret*.json"))
    for p in candidates:
        try:
            raw = json.loads(open(p, encoding="utf-8").read())
            cfg = raw.get("web") or raw.get("installed") or {}
            if cfg.get("client_id") and cfg.get("client_secret"):
                return cfg
        except Exception:
            pass
    return None


def get_tokens():
    rows = db.q("SELECT value FROM kv WHERE key=?", (KV_KEY,))
    if not rows:
        return None
    try:
        return json.loads(rows[0]["value"])
    except Exception:
        return None


def save_tokens(data):
    db.run(
        "INSERT INTO kv(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (KV_KEY, json.dumps(data)),
    )


def disconnect():
    db.run("DELETE FROM kv WHERE key=?", (KV_KEY,))


def is_connected():
    tok = get_tokens()
    return bool(tok and (tok.get("refresh_token") or tok.get("access_token")))


def status():
    cfg = get_client_config()
    tok = get_tokens()
    return {
        "configured": bool(cfg),
        "connected": bool(tok and (tok.get("refresh_token") or tok.get("access_token"))),
        "email": (tok or {}).get("email") or "",
    }


def auth_url(redirect_uri, state="hopper"):
    cfg = get_client_config()
    if not cfg:
        raise RuntimeError("Google OAuth client not configured")
    params = {
        "client_id": cfg["client_id"],
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": SCOPES,
        "access_type": "offline",
        "prompt": "consent",
        "include_granted_scopes": "true",
        "state": state,
    }
    base = cfg.get("auth_uri") or "https://accounts.google.com/o/oauth2/auth"
    return f"{base}?{urlencode(params)}"


def exchange_code(code, redirect_uri):
    cfg = get_client_config()
    if not cfg:
        raise RuntimeError("Google OAuth client not configured")
    token_uri = cfg.get("token_uri") or "https://oauth2.googleapis.com/token"
    with httpx.Client(timeout=15.0) as c:
        r = c.post(
            token_uri,
            data={
                "code": code,
                "client_id": cfg["client_id"],
                "client_secret": cfg["client_secret"],
                "redirect_uri": redirect_uri,
                "grant_type": "authorization_code",
            },
        )
        r.raise_for_status()
        tok = r.json()
        access_token = tok["access_token"]
        email_addr = ""
        try:
            pr = c.get(
                "https://gmail.googleapis.com/gmail/v1/users/me/profile",
                headers={"Authorization": f"Bearer {access_token}"},
            )
            if pr.status_code == 200:
                email_addr = pr.json().get("emailAddress") or ""
        except Exception:
            pass

    existing = get_tokens() or {}
    saved = {
        "access_token": access_token,
        "refresh_token": tok.get("refresh_token") or existing.get("refresh_token") or "",
        "expires_at": time.time() + int(tok.get("expires_in", 3600)),
        "email": email_addr or existing.get("email") or "",
    }
    save_tokens(saved)
    return saved


def get_valid_access_token():
    tok = get_tokens()
    if not tok:
        return None
    if tok.get("access_token") and time.time() < float(tok.get("expires_at", 0)) - 60:
        return tok["access_token"]
    refresh_token = tok.get("refresh_token")
    cfg = get_client_config()
    if not (refresh_token and cfg):
        return tok.get("access_token")
    token_uri = cfg.get("token_uri") or "https://oauth2.googleapis.com/token"
    with httpx.Client(timeout=15.0) as c:
        r = c.post(
            token_uri,
            data={
                "client_id": cfg["client_id"],
                "client_secret": cfg["client_secret"],
                "refresh_token": refresh_token,
                "grant_type": "refresh_token",
            },
        )
        r.raise_for_status()
        fresh = r.json()
    tok["access_token"] = fresh["access_token"]
    tok["expires_at"] = time.time() + int(fresh.get("expires_in", 3600))
    save_tokens(tok)
    return tok["access_token"]


def send_raw_message(raw_bytes):
    token = get_valid_access_token()
    if not token:
        raise RuntimeError("Gmail OAuth not connected")
    raw_b64 = base64.urlsafe_b64encode(raw_bytes).decode("ascii")
    with httpx.Client(timeout=20.0) as c:
        r = c.post(
            "https://gmail.googleapis.com/gmail/v1/users/me/messages/send",
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            json={"raw": raw_b64},
        )
        r.raise_for_status()
        return r.json()


def list_recent_messages(days=14, max_results=50):
    token = get_valid_access_token()
    if not token:
        return []
    headers = {"Authorization": f"Bearer {token}"}
    out = []
    with httpx.Client(timeout=20.0) as c:
        r = c.get(
            "https://gmail.googleapis.com/gmail/v1/users/me/messages",
            headers=headers,
            params={"q": f"newer_than:{int(days)}d", "maxResults": max_results},
        )
        r.raise_for_status()
        for item in r.json().get("messages", []):
            mr = c.get(
                f"https://gmail.googleapis.com/gmail/v1/users/me/messages/{item['id']}",
                headers=headers,
                params={"format": "full"},
            )
            if mr.status_code != 200:
                continue
            payload = mr.json().get("payload") or {}
            hdrs = {h["name"].lower(): h["value"] for h in payload.get("headers", [])}
            body = mr.json().get("snippet") or ""
            for part in payload.get("parts") or [payload]:
                if part.get("mimeType") in ("text/plain", "message/delivery-status"):
                    data = (part.get("body") or {}).get("data")
                    if data:
                        padded = data + "=" * (-len(data) % 4)
                        body += "\n" + base64.urlsafe_b64decode(padded).decode("utf-8", errors="ignore")
            out.append({
                "from": hdrs.get("from", ""),
                "subject": hdrs.get("subject", ""),
                "body": body[:4000],
            })
    return out
