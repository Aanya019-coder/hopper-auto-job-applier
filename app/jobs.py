import asyncio
import html
import json
import re
import httpx
from . import db

EMAIL_RX = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", re.I)


def strip(h):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html.unescape(h or ""))).strip()


def _explicit_email(text):
    """Extract an email ONLY if explicitly published inside the job posting text."""
    for m in EMAIL_RX.findall(text or ""):
        low = m.lower()
        if not any(bad in low for bad in ("example.com", "noreply", "no-reply", "sentry.io", "greenhouse.io", "lever.co")):
            return low
    return None


async def _greenhouse(c, t, company=None, source="greenhouse"):
    try:
        r = await c.get(f"https://boards-api.greenhouse.io/v1/boards/{t}/jobs", params={"content": "true"})
        r.raise_for_status()
        out = []
        for j in r.json().get("jobs", []):
            desc = strip(j.get("content"))[:6000]
            out.append(dict(
                source=source,
                ext_id=f"{t}:{j['id']}",
                company=company or t.title(),
                title=j["title"],
                location=(j.get("location") or {}).get("name", ""),
                url=j["absolute_url"],
                description=desc,
                apply_email=_explicit_email(desc),
            ))
        return out
    except Exception as e:
        print("greenhouse", t, "failed:", e)
        return []


async def _lever(c, t, company=None, source="lever"):
    try:
        r = await c.get(f"https://api.lever.co/v0/postings/{t}", params={"mode": "json"})
        r.raise_for_status()
        out = []
        for j in r.json():
            desc = (j.get("descriptionPlain") or "")[:6000]
            out.append(dict(
                source=source,
                ext_id=f"{t}:{j['id']}",
                company=company or t.title(),
                title=j["text"],
                location=(j.get("categories") or {}).get("location", "") or "",
                url=j["hostedUrl"],
                description=desc,
                apply_email=_explicit_email(desc),
            ))
        return out
    except Exception as e:
        print("lever", t, "failed:", e)
        return []


async def _ashby(c, t, company=None, source="ashby"):
    try:
        r = await c.get(f"https://api.ashbyhq.com/posting-api/job-board/{t}")
        r.raise_for_status()
        out = []
        for j in r.json().get("jobs", []):
            desc = (j.get("descriptionPlain") or strip(j.get("descriptionHtml")))[:6000]
            loc = j.get("location") or ("Remote" if j.get("isRemote") else "")
            out.append(dict(
                source=source,
                ext_id=f"{t}:{j['id']}",
                company=company or t.title(),
                title=j["title"],
                location=loc,
                url=j.get("jobUrl") or j.get("applyUrl") or "",
                description=desc,
                apply_email=_explicit_email(desc),
            ))
        return out
    except Exception as e:
        print("ashby", t, "failed:", e)
        return []


async def _remotive(c):
    try:
        r = await c.get("https://remotive.com/api/remote-jobs", params={"limit": 100})
        r.raise_for_status()
        out = []
        for j in r.json().get("jobs", []):
            desc = strip(j.get("description"))[:6000]
            out.append(dict(
                source="remotive",
                ext_id=f"remotive:{j['id']}",
                company=j.get("company_name") or "Remote Startup",
                title=j.get("title") or "Role",
                location=j.get("candidate_required_location") or "Remote",
                url=j.get("url") or "",
                description=desc,
                apply_email=_explicit_email(desc),
            ))
        return out
    except Exception as e:
        print("remotive failed:", e)
        return []


async def _arbeitnow(c):
    try:
        r = await c.get("https://www.arbeitnow.com/api/job-board-api")
        r.raise_for_status()
        out = []
        for j in (r.json().get("data") or [])[:150]:
            desc = strip(j.get("description"))[:6000]
            loc = "Remote" if j.get("remote") and not j.get("location") else (j.get("location") or ("Remote" if j.get("remote") else ""))
            out.append(dict(
                source="arbeitnow",
                ext_id=f"arbeitnow:{j['slug']}",
                company=j.get("company_name") or "Company",
                title=j.get("title") or "Role",
                location=loc,
                url=j.get("url") or "",
                description=desc,
                apply_email=_explicit_email(desc),
            ))
        return out
    except Exception as e:
        print("arbeitnow failed:", e)
        return []


async def fetch_all():
    cfg = json.load(open("companies.json"))
    feeds = set(cfg.get("public_feeds", []))
    async with httpx.AsyncClient(timeout=20, follow_redirects=True) as c:
        coros = [
            *[_greenhouse(c, t) for t in cfg.get("greenhouse", [])],
            *[_lever(c, t) for t in cfg.get("lever", [])],
            *[_ashby(c, t) for t in cfg.get("ashby", [])],
        ]
        if "remotive" in feeds:
            coros.append(_remotive(c))
        if "arbeitnow" in feeds:
            coros.append(_arbeitnow(c))
        batches = await asyncio.gather(*coros)
    return [j for b in batches for j in b]


def upsert(jobs):
    new = 0
    for j in jobs:
        before = db.q("SELECT id FROM jobs WHERE source=? AND ext_id=?", (j["source"], j["ext_id"]))
        if before:
            continue
        db.run(
            "INSERT INTO jobs(source,ext_id,company,title,location,url,description,apply_email) VALUES(?,?,?,?,?,?,?,?)",
            (j["source"], j["ext_id"], j["company"], j["title"], j["location"], j["url"], j["description"], j["apply_email"]),
        )
        new += 1
    return new
