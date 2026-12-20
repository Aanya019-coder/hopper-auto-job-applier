import asyncio, html, json, re
import httpx
from . import db

def strip(h):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html.unescape(h or ""))).strip()

async def _greenhouse(c, t, company=None, source="greenhouse"):
    try:
        r = await c.get(f"https://boards-api.greenhouse.io/v1/boards/{t}/jobs", params={"content": "true"})
        r.raise_for_status()
        return [dict(source=source, ext_id=f"{t}:{j['id']}", company=company or t.title(), title=j["title"],
                     location=(j.get("location") or {}).get("name", ""), url=j["absolute_url"],
                     description=strip(j.get("content"))[:6000], apply_email=None)
                for j in r.json().get("jobs", [])]
    except Exception as e:
        print("greenhouse", t, "failed:", e); return []

async def _lever(c, t, company=None, source="lever"):
    try:
        r = await c.get(f"https://api.lever.co/v0/postings/{t}", params={"mode": "json"})
        r.raise_for_status()
        return [dict(source=source, ext_id=f"{t}:{j['id']}", company=company or t.title(), title=j["text"],
                     location=(j.get("categories") or {}).get("location", "") or "", url=j["hostedUrl"],
                     description=(j.get("descriptionPlain") or "")[:6000], apply_email=None)
                for j in r.json()]
    except Exception as e:
        print("lever", t, "failed:", e); return []

async def fetch_all():
    cfg = json.load(open("companies.json"))
    async with httpx.AsyncClient(timeout=20, follow_redirects=True) as c:
        batches = await asyncio.gather(
            *[_greenhouse(c, t) for t in cfg.get("greenhouse", [])],
            *[_lever(c, t) for t in cfg.get("lever", [])])
    return [j for b in batches for j in b]

def upsert(jobs):
    new = 0
    for j in jobs:
        before = db.q("SELECT id FROM jobs WHERE source=? AND ext_id=?", (j["source"], j["ext_id"]))
        if before: continue
        db.run("INSERT INTO jobs(source,ext_id,company,title,location,url,description,apply_email) VALUES(?,?,?,?,?,?,?,?)",
               (j["source"], j["ext_id"], j["company"], j["title"], j["location"], j["url"], j["description"], j["apply_email"]))
        new += 1
    return new
