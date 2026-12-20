"""Y Combinator hiring startups -> jobs.
Source of companies: yc-oss public directory (companies currently marked as hiring).
For each company we look for its job board (Greenhouse / Lever / Ashby) on its site and pull open roles from
those public APIs. Companies with no detectable board get one 'open roles' entry linking to Work at a Startup."""
import asyncio, re
import httpx
from . import db, jobs

HIRING = "https://yc-oss.github.io/api/companies/hiring.json"
PATTERNS = [
    ("greenhouse", re.compile(r"greenhouse\.io/(?:embed/job_board\?for=)?([a-z0-9_-]+)", re.I)),
    ("lever", re.compile(r"jobs\.lever\.co/([a-z0-9_-]+)", re.I)),
    ("ashby", re.compile(r"jobs\.ashbyhq\.com/([a-z0-9_.%-]+)", re.I)),
]
BAD = {"embed", "js", "jobs", "api", "v1", "boards", "job_board"}
status = {"running": False, "stage": "", "done": 0, "total": 0, "new_jobs": 0, "error": None}

def _batch_key(b):
    m = re.search(r"(\d{4})", b or "")
    season = {"winter": 0, "spring": 1, "summer": 2, "fall": 3}.get((b or "").split(" ")[0].lower(), 0)
    return (int(m.group(1)) if m else 0, season)

async def _text(c, url):
    try:
        r = await c.get(url)
        return r.text if r.status_code == 200 else ""
    except Exception:
        return ""

async def detect(c, website):
    base = (website or "").rstrip("/")
    if not base: return None, None
    for path in ("", "/careers", "/jobs"):
        html = await _text(c, base + path)
        for ats, rx in PATTERNS:
            for m in rx.finditer(html):
                if m.group(1).lower() not in BAD:
                    return ats, m.group(1)
    return None, None

async def _ashby(c, tok, name):
    try:
        r = await c.get(f"https://api.ashbyhq.com/posting-api/job-board/{tok}")
        r.raise_for_status()
        return [dict(source="yc:ashby", ext_id=f"{tok}:{j['id']}", company=name, title=j["title"],
                     location=j.get("location") or ("Remote" if j.get("isRemote") else ""),
                     url=j.get("jobUrl") or j.get("applyUrl") or "", apply_email=None,
                     description=(j.get("descriptionPlain") or "")[:6000]) for j in r.json().get("jobs", [])]
    except Exception as e:
        print("ashby", tok, "failed:", e); return []

async def _roles(c, co):
    name = f"{co['name']} (YC {co['batch']})" if co["batch"] else co["name"]
    t = co["token"]
    if co["ats"] == "greenhouse": return await jobs._greenhouse(c, t, name, "yc:greenhouse")
    if co["ats"] == "lever": return await jobs._lever(c, t, name, "yc:lever")
    if co["ats"] == "ashby": return await _ashby(c, t, name)
    return [dict(source="yc:waas", ext_id=co["slug"], company=name, title="Open roles (Work at a Startup)",
                 location=co["locations"] or "", url=f"https://www.workatastartup.com/companies/{co['slug']}",
                 description=co["one_liner"] or "", apply_email=None)]

async def _load_directory(c):
    r = await c.get(HIRING); r.raise_for_status()
    return r.json()

async def refresh(limit=200):
    status.update(running=True, stage="Loading YC directory", done=0, total=0, new_jobs=0, error=None)
    try:
        async with httpx.AsyncClient(timeout=15, follow_redirects=True, headers={"User-Agent": "Mozilla/5.0 hopper"}) as c:
            for co in await _load_directory(c):
                if not co.get("slug"): continue
                loc = co.get("all_locations") or ", ".join(co.get("locations") or [])
                db.run("INSERT OR IGNORE INTO yc_companies(slug,name,website,one_liner,batch,locations) VALUES(?,?,?,?,?,?)",
                       (co["slug"], co.get("name"), co.get("website"), co.get("one_liner"), co.get("batch"), loc))
            todo = sorted(db.q("SELECT * FROM yc_companies WHERE checked=0"), key=lambda r: _batch_key(r["batch"]), reverse=True)[:limit]
            status.update(stage="Finding job boards", total=len(todo))
            sem = asyncio.Semaphore(8)

            async def one(co):
                async with sem:
                    ats, tok = await detect(c, co["website"])
                db.run("UPDATE yc_companies SET ats=?, token=?, checked=1 WHERE slug=?", (ats, tok, co["slug"]))
                status["done"] += 1
            await asyncio.gather(*[one(co) for co in todo])

            allco = db.q("SELECT * FROM yc_companies WHERE checked=1")
            status.update(stage="Fetching roles", done=0, total=len(allco))
            async def roles(co):
                async with sem:
                    found = await _roles(c, co)
                status["new_jobs"] += jobs.upsert(found); status["done"] += 1
            await asyncio.gather(*[roles(co) for co in allco])
        status["stage"] = "Done"
    except Exception as e:
        status["error"] = f"{type(e).__name__}: {e}"; status["stage"] = "Failed"
    finally:
        status["running"] = False
