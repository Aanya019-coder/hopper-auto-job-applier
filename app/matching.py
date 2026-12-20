import re
from . import db

FRESHER = ("intern", "graduate", "entry", "junior", "trainee", "associate", "fresher", "new grad", "apprentice")
STOP = set("a an the in for of to and or me send show find any anything jobs job roles role openings with at on near my".split())

def _terms(text):
    return [w for w in re.findall(r"[a-z+#.]+", (text or "").lower()) if w not in STOP and len(w) > 1]

def search(query="", location=None, limit=8, skills=None, yc_only=False):
    terms, skills = _terms(query), [s.lower() for s in (skills or [])]
    loc = (location or "").lower().strip()
    out = []
    for j in db.q("SELECT * FROM jobs ORDER BY id DESC LIMIT 5000"):
        if yc_only and not (j["source"] or "").startswith("yc"):
            continue
        title, desc, jloc = j["title"].lower(), (j["description"] or "").lower(), (j["location"] or "").lower()
        if loc and loc not in jloc and not ("remote" in loc and "remote" in jloc):
            continue
        s = sum(3 for t in terms if t in title) + sum(1 for t in terms if t in desc)
        if terms and s == 0:
            continue
        s += sum(0.5 for k in skills if k in desc) + (2 if any(f in title for f in FRESHER) else 0)
        out.append({**j, "score": round(s, 1)})
    out.sort(key=lambda x: x["score"], reverse=True)
    top = out[:limit]
    mx = max([x["score"] for x in top], default=1) or 1
    for x in top:
        x["match"] = round(100 * x["score"] / mx)
        x["has_email"] = bool(x["apply_email"]); x.pop("description", None)
    return top
