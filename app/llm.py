import json
import os
import re
import httpx
from . import matching

SKILLS = [
    "python", "java", "javascript", "typescript", "react", "node", "sql", "c++", "machine learning",
    "deep learning", "nlp", "fastapi", "django", "flask", "docker", "aws", "git", "tensorflow",
    "pytorch", "html", "css", "mongodb", "postgresql", "next.js", "algorithms",
]

SYSTEM = (
    "You are Hopper, a job-hunting assistant for freshers and early-career candidates in India. "
    "Use search_jobs to find roles; never invent jobs. Keep replies to 2-3 short sentences; the UI shows job cards. "
    "Use apply_to_job with mode 'review' by default; use 'auto' only if the user explicitly says to apply for them. "
    "Only say an application was sent if the tool returns status 'applied'."
)

TOOLS = [
    {
        "name": "search_jobs",
        "description": "Search stored jobs.",
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "location": {"type": "string"},
                "yc_only": {"type": "boolean", "description": "Only Y Combinator startups"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "apply_to_job",
        "description": "Create/send an application for a job id.",
        "input_schema": {
            "type": "object",
            "properties": {
                "job_id": {"type": "integer"},
                "mode": {"type": "string", "enum": ["review", "auto"]},
            },
            "required": ["job_id"],
        },
    },
    {
        "name": "list_applications",
        "description": "List the user's applications and statuses.",
        "input_schema": {"type": "object", "properties": {}},
    },
]

OPENAI_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": t["name"],
            "description": t["description"],
            "parameters": t["input_schema"],
        },
    }
    for t in TOOLS
]


def _provider():
    """Return ('openai', base_url, api_key, model) or ('anthropic', ...) or (None, ...)."""
    base = (os.getenv("LLM_BASE_URL") or "").strip()
    if base:
        return (
            "openai",
            base.rstrip("/"),
            (os.getenv("LLM_API_KEY") or "ollama").strip(),
            (os.getenv("LLM_MODEL") or "qwen2.5:7b-instruct").strip(),
        )
    akey = (os.getenv("ANTHROPIC_API_KEY") or "").strip()
    if akey:
        return ("anthropic", "", akey, (os.getenv("MODEL") or "claude-sonnet-4-6").strip())
    return (None, "", "", "")


def _tools_enabled():
    return (os.getenv("LLM_TOOLS", "true") or "true").strip().lower() != "false"


def _json(text):
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        return {}
    try:
        val = json.loads(m.group(0))
        return val if isinstance(val, dict) else {}
    except Exception:
        return {}


def _openai_chat(messages, max_tokens=900, tools=None):
    _, base, key, model = _provider()
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    payload = {"model": model, "messages": messages, "max_tokens": max_tokens, "temperature": 0.2}
    if tools:
        payload["tools"] = tools
    with httpx.Client(timeout=30.0) as c:
        r = c.post(f"{base}/chat/completions", headers=headers, json=payload)
        r.raise_for_status()
        return r.json()


def _ask(system, user, max_tokens=900):
    kind, _, key, model = _provider()
    if kind == "openai":
        data = _openai_chat(
            [{"role": "system", "content": system}, {"role": "user", "content": user}],
            max_tokens=max_tokens,
        )
        choices = data.get("choices") or []
        return ((choices[0].get("message") or {}).get("content") or "") if choices else ""
    if kind == "anthropic":
        from anthropic import Anthropic
        cl = Anthropic(api_key=key)
        r = cl.messages.create(
            model=model,
            max_tokens=max_tokens,
            system=system,
            messages=[{"role": "user", "content": user}],
        )
        return "".join(b.text for b in r.content if b.type == "text")
    raise RuntimeError("No LLM provider configured")


URL_RX = re.compile(r"(?:https?://[^\s<>()\"'\]]+|(?:www\.)?(?:linkedin\.com/in|github\.com)/[a-zA-Z0-9_.-]+)", re.I)
PHONE_RX = re.compile(r"(?:\+?\d{1,3}[\s-]?)?(?:\(?\d{3,5}\)?[\s-]?)?\d{3,5}[\s-]?\d{4,5}")
CITY_HINTS = ["Bengaluru", "Bangalore", "Mumbai", "Delhi", "New Delhi", "Hyderabad", "Pune", "Chennai", "Noida", "Gurugram", "Gurgaon", "Kolkata", "Remote"]


def _normalize_url(u):
    u = (u or "").strip().rstrip(".,;)")
    if not u:
        return ""
    if not re.match(r"^https?://", u, re.I):
        u = "https://" + u.lstrip("/")
    return u


def _extract_links(text, extra_links=None):
    found = []
    for raw in list(extra_links or []) + URL_RX.findall(text or ""):
        u = _normalize_url(raw)
        if u and u not in found:
            found.append(u)
    linkedin = next((u for u in found if "linkedin.com/" in u.lower()), "")
    github = next((u for u in found if "github.com/" in u.lower()), "")
    portfolio = next(
        (
            u for u in found
            if "linkedin.com/" not in u.lower()
            and "github.com/" not in u.lower()
            and not any(bad in u.lower() for bad in ("w3.org", "schemas.", "creativecommons.org", "mailto:"))
        ),
        "",
    )
    return {"linkedin": linkedin, "github": github, "portfolio": portfolio, "links": found}


def extract_profile(text, extra_links=None):
    links_info = _extract_links(text, extra_links)
    combined_text = text or ""
    if extra_links:
        combined_text += "\nLinks: " + ", ".join(links_info["links"])

    llm_data = {}
    if _provider()[0]:
        try:
            d = _json(
                _ask(
                    "Extract a candidate profile from this resume. Reply with JSON only: "
                    "{name,email,phone,linkedin,github,portfolio,location,university,education,skills:[...],roles:[target roles inferred from resume],cities:[],summary(2 sentences)}",
                    combined_text[:8000],
                )
            )
            if d and (d.get("name") or d.get("email") or d.get("skills")):
                llm_data = d
        except Exception as e:
            print("extract_profile failed:", e)

    email = re.search(r"[\w.+-]+@[\w-]+\.[\w.]+", combined_text)
    phone = PHONE_RX.search(combined_text)
    low = combined_text.lower()
    uni_line = next(
        (
            ln.strip()[:100]
            for ln in combined_text.splitlines()
            if re.search(r"\b(university|institute|college|iit|nit|iiit|bits)\b", ln, re.I)
        ),
        "",
    )
    city = next((c for c in CITY_HINTS if re.search(rf"\b{re.escape(c)}\b", combined_text, re.I)), "")

    fallback = {
        "name": (combined_text.strip().splitlines() or [""])[0][:60],
        "email": email.group(0) if email else "",
        "phone": phone.group(0).strip() if phone else "",
        "linkedin": links_info["linkedin"],
        "github": links_info["github"],
        "portfolio": links_info["portfolio"],
        "location": city,
        "university": uni_line,
        "education": uni_line,
        "skills": [s for s in SKILLS if s in low],
        "roles": [],
        "cities": [city] if city else [],
        "summary": "",
    }
    if not llm_data:
        return fallback
    for k, v in fallback.items():
        if not llm_data.get(k) and v:
            llm_data[k] = v
    return llm_data


def extract_post(text):
    if _provider()[0]:
        try:
            d = _json(
                _ask(
                    "From this hiring post, reply with JSON only: "
                    "{company,title,location,apply_email (null if none),description}",
                    text[:6000],
                )
            )
            if d and (d.get("company") or d.get("title")):
                return d
        except Exception as e:
            print("extract_post failed:", e)
    email = re.search(r"[\w.+-]+@[\w-]+\.[\w.]+", text)
    first_line = (text.strip().splitlines() or ["Role"])[0][:80]
    m_co = re.search(r"\bat\s+([A-Z][A-Za-z0-9&._-]{1,40})", first_line)
    company = m_co.group(1) if m_co else "Unknown"
    return {
        "company": company,
        "title": first_line,
        "location": "",
        "apply_email": email.group(0) if email else None,
        "description": text,
    }


def draft(job, profile):
    if _provider()[0]:
        try:
            yc = (job.get("source") or "").startswith("yc")
            style = (
                "This is a Y Combinator startup: write like a founder-to-founder note, under 110 words, lead with one concrete "
                "project from the profile, say why this company (use its description), no corporate phrases. "
            ) if yc else ""
            if (job.get("source") or "") == "contact":
                style = (
                    "This is a cold email to one person (not a form). Under 90 words, friendly, ask if they are open to an "
                    "internship conversation, mention one concrete project from the profile, no flattery. "
                )
            d = _json(
                _ask(
                    style
                    + "Write a short, specific job application email (under 150 words) from the candidate to the hiring "
                    "team. No fluff, no invented facts, use only the profile. Reply with JSON only: {subject, body}. "
                    "Sign off with the candidate's name.",
                    f"PROFILE: {json.dumps(profile)}\nJOB: {job['title']} at {job['company']} ({job['location']})\n{(job['description'] or '')[:3000]}",
                )
            )
            if d.get("subject") and d.get("body"):
                return d
        except Exception as e:
            print("draft failed:", e)
    name = profile.get("name", "")
    skills = ", ".join((profile.get("skills") or [])[:6])
    greeting = (
        job["location"]
        if job.get("source") == "contact" and job.get("location")
        else f"{job['company']} team"
    )
    return {
        "subject": f"Application: {job['title']} - {name}",
        "body": (
            f"Hi {greeting},\n\nI'm applying for the {job['title']} role. {profile.get('summary', '')} "
            f"My skills include {skills}. My resume is attached.\n\nThanks,\n{name}"
        ),
    }


def draft_referral(job, profile, contact_name=""):
    """Draft a short, honest referral request note using only profile facts."""
    if _provider()[0]:
        try:
            d = _json(
                _ask(
                    "Write a warm, concise referral request note (under 90 words) from a fresher/intern candidate "
                    "to an employee at the company. Use ONLY facts in the profile, no fluff or invented projects. "
                    "Reply with JSON only: {subject, body}.",
                    f"CONTACT: {contact_name or 'there'}\nPROFILE: {json.dumps(profile)}\n"
                    f"JOB: {job['title']} at {job['company']} ({job.get('location') or ''})\n"
                    f"{(job.get('description') or '')[:1500]}",
                )
            )
            if d.get("subject") and d.get("body"):
                return d
        except Exception as e:
            print("draft_referral failed:", e)
    name = profile.get("name", "")
    skills = ", ".join((profile.get("skills") or [])[:5])
    who = contact_name.strip() or "there"
    return {
        "subject": f"Quick referral request: {job['title']} at {job['company']}",
        "body": (
            f"Hi {who},\n\nI noticed the {job['title']} opening at {job['company']} and would love to be considered. "
            f"I work with {skills} and have attached my resume for quick context.\n\n"
            f"If you're open to referring me, I'd really appreciate it!\n\nThanks,\n{name}"
        ),
    }


def followup(a, profile, n):
    name = profile.get("name", "")
    if _provider()[0]:
        try:
            t = _ask(
                "Write a polite follow-up email body, under 60 words, no pressure, one clear line of continued interest. "
                "Plain text only, sign off with the candidate's name.",
                f"CANDIDATE: {name}\nROLE: {a['title']} at {a['company']}\nFOLLOW-UP NUMBER: {n}",
                200,
            ).strip()
            if t:
                return t
        except Exception as e:
            print("followup failed:", e)
    return (
        f"Hi,\n\nJust following up on my application for the {a['title']} role. I'm still very interested and happy to "
        f"share anything else that helps.\n\nThanks,\n{name}"
    )


def answer(question, profile, job):
    """Answer a screening question from the profile only. None if it can't be answered truthfully."""
    if not _provider()[0]:
        return None
    try:
        a = _ask(
            "Answer a job application question for the candidate in 1-3 sentences (or one short value if it asks for a "
            "number/date/name). Use ONLY facts in the profile. If the profile doesn't support an honest answer, reply exactly SKIP.",
            f"PROFILE: {json.dumps(profile)}\nROLE: {job['title']} at {job['company']}\nQUESTION: {question}",
            300,
        ).strip()
        return None if not a or a.upper().startswith("SKIP") else a
    except Exception:
        return None


def _tool(name, args, cards, profile):
    from . import applier
    if name == "search_jobs":
        rows = matching.search(
            args.get("query", ""),
            args.get("location"),
            6,
            profile.get("skills"),
            bool(args.get("yc_only")),
        )
        cards.extend(rows)
        return [{k: r[k] for k in ("id", "title", "company", "location", "match", "has_email")} for r in rows]
    if name == "apply_to_job":
        return applier.apply(args["job_id"], args.get("mode", "review"))
    if name == "list_applications":
        return applier.listing()
    return {"error": "unknown tool"}


def _fallback_chat(message, profile):
    rows = matching.search(message, None, 6, profile.get("skills"))
    reply = (
        f"Found {len(rows)} matching roles."
        if rows
        else "No matches yet. Hit 'Refresh jobs' or paste a hiring post."
    )
    return reply, rows


def chat(message, history, profile):
    cards = []
    kind, _, key, model = _provider()
    if not kind:
        return _fallback_chat(message, profile)

    msgs = [{"role": h["role"], "content": h["content"]} for h in history[-10:]]
    while msgs and msgs[0]["role"] != "user":
        msgs.pop(0)
    msgs.append({"role": "user", "content": message})
    system = SYSTEM + f"\nCandidate profile: {json.dumps(profile)}"

    if not _tools_enabled():
        rows = matching.search(message, None, 6, profile.get("skills"))
        cards.extend(rows)
        summary = [{k: r[k] for k in ("id", "title", "company", "location", "match", "has_email")} for r in rows]
        try:
            reply = _ask(
                system,
                f"User query: {message}\nTop matching jobs: {json.dumps(summary)}\nReply concisely in 2-3 sentences.",
                400,
            ).strip()
            if reply:
                return reply, cards
        except Exception as e:
            print("chat (no-tools) failed:", e)
        return _fallback_chat(message, profile)

    if kind == "openai":
        oai_msgs = [{"role": "system", "content": system}] + msgs
        try:
            for _ in range(5):
                data = _openai_chat(oai_msgs, max_tokens=800, tools=OPENAI_TOOLS)
                choices = data.get("choices") or []
                if not choices:
                    break
                msg = choices[0].get("message") or {}
                tcalls = msg.get("tool_calls") or []
                if not tcalls:
                    content = (msg.get("content") or "").strip()
                    return (content or "Done."), cards
                oai_msgs.append(msg)
                for tc in tcalls:
                    fn = tc.get("function") or {}
                    try:
                        args = json.loads(fn.get("arguments") or "{}")
                    except Exception:
                        args = {}
                    res = _tool(fn.get("name"), args, cards, profile)
                    oai_msgs.append({
                        "role": "tool",
                        "tool_call_id": tc.get("id", "call_0"),
                        "content": json.dumps(res),
                    })
            return "Done.", cards
        except Exception as e:
            print("openai chat failed:", e)
            return _fallback_chat(message, profile)

    try:
        from anthropic import Anthropic
        cl = Anthropic(api_key=key)
        for _ in range(5):
            r = cl.messages.create(model=model, max_tokens=800, system=system, tools=TOOLS, messages=msgs)
            if r.stop_reason != "tool_use":
                return "".join(b.text for b in r.content if b.type == "text"), cards
            msgs.append({"role": "assistant", "content": r.content})
            msgs.append({
                "role": "user",
                "content": [
                    {"type": "tool_result", "tool_use_id": b.id, "content": json.dumps(_tool(b.name, b.input, cards, profile))}
                    for b in r.content if b.type == "tool_use"
                ],
            })
        return "Done.", cards
    except Exception as e:
        print("anthropic chat failed:", e)
        return _fallback_chat(message, profile)
