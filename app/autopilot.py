import asyncio, json, random, re, time
from . import applier, db, followups, jobs, matching, replies, yc

DEFAULT = {"enabled": False, "query": "intern", "locations": "", "yc_only": False,
           "min_match": 30, "daily_limit": 40, "interval_min": 60}
state = {"running": False, "log": []}
_task = None

def cfg():
    r = db.q("SELECT value FROM kv WHERE key='autopilot'")
    return {**DEFAULT, **(json.loads(r[0]["value"]) if r else {})}

def save(c):
    db.run("INSERT INTO kv(key,value) VALUES('autopilot',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (json.dumps(c),))

def log(m): state["log"] = (state["log"] + [f"{time.strftime('%H:%M')} {m}"])[-40:]

def today():
    return db.q("SELECT COUNT(*) n FROM applications WHERE status IN ('applied','dry_run') AND date(updated)=date('now')")[0]["n"]

def candidates(c, skills):
    done = {r["job_id"] for r in db.q("SELECT job_id FROM applications")}
    found = {}
    for loc in [l.strip() for l in c["locations"].split(",") if l.strip()] or [None]:
        for j in matching.search(c["query"], loc, 300, skills, c["yc_only"]):
            if j["id"] in done or j["match"] < c["min_match"]: continue
            if not (j["apply_email"] or re.search(r"(greenhouse|lever|ashby)$", j["source"] or "")): continue
            found[j["id"]] = j
    # Contacts and hiring posts you added yourself always get an email, regardless of query/match.
    for j in db.q("SELECT * FROM jobs WHERE source IN ('contact','post') AND COALESCE(apply_email,'')!=''"):
        if j["id"] not in done: found[j["id"]] = {**j, "match": 100}
    return sorted(found.values(), key=lambda j: -j["match"])

async def cycle():
    c = cfg(); profile, _ = applier._profile()
    if not profile: log("Upload your resume first"); return
    log("Refreshing jobs")
    try:
        jobs.upsert(await jobs.fetch_all())
        if not yc.status["running"]: await yc.refresh(100)
    except Exception as e: log(f"Refresh failed: {e}")
    todo = candidates(c, profile.get("skills"))
    log(f"{len(todo)} new matches, {today()}/{c['daily_limit']} applied today")
    n = await asyncio.to_thread(replies.check)
    if n: log(f"{n} replies found in inbox")
    f = await asyncio.to_thread(followups.run)
    if f: log(f"{f} follow-ups sent")
    for j in todo:
        if not state["running"] or today() >= c["daily_limit"]: break
        if j["apply_email"] and followups.cap_left() <= 0: continue
        r = await asyncio.to_thread(applier.apply, j["id"], "auto")
        log(f"{j['title'][:40]} @ {j['company'][:25]}: {r.get('status') or r.get('error')}")
        await asyncio.sleep(random.randint(20, 60))

async def loop():
    while state["running"]:
        try: await cycle()
        except Exception as e: log(f"Cycle error: {type(e).__name__}: {e}")
        for _ in range(cfg()["interval_min"] * 6):
            if not state["running"]: return
            await asyncio.sleep(10)

def start():
    global _task
    if state["running"]: return
    state["running"] = True; _task = asyncio.create_task(loop())

def stop(): state["running"] = False
