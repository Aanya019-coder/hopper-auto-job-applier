from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app import applier, autoapply, db, followups, gmail_oauth, jobs, llm, mailer, matching, replies, yc
from app.main import app


@pytest.fixture(autouse=True)
def isolated_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    test_db = tmp_path / "hopper_test.db"
    monkeypatch.setattr(db, "DB_PATH", str(test_db))
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("DRY_RUN", "true")
    monkeypatch.setenv("AUTOAPPLY", "false")
    db.init()
    yield test_db


def _seed_profile():
    profile = {
        "name": "Aarav Sharma",
        "email": "aarav@example.com",
        "phone": "+91-9999999999",
        "linkedin": "https://linkedin.com/in/aarav",
        "github": "https://github.com/aarav",
        "location": "Bengaluru",
        "university": "IILM University",
        "skills": ["python", "fastapi", "sql"],
        "roles": ["Backend Intern"],
        "cities": ["Bengaluru", "Remote"],
        "summary": "Final-year CS student building Python backends.",
        "authorized": "Yes",
        "sponsorship": "No",
    }
    db.run(
        "INSERT INTO profile(id,data,resume_path) VALUES(1,?,?) ON CONFLICT(id) DO UPDATE SET data=excluded.data",
        (json.dumps(profile), None),
    )
    return profile


def test_matching_scores_title_skills_and_fresher_bonus():
    jobs.upsert([
        {
            "source": "greenhouse",
            "ext_id": "g1",
            "company": "Acme",
            "title": "Senior Staff Architect",
            "location": "Mumbai",
            "url": "https://example.com/1",
            "description": "Manage distributed systems.",
            "apply_email": None,
        },
        {
            "source": "yc:lever",
            "ext_id": "y1",
            "company": "FastYC (YC W25)",
            "title": "Python Backend Intern",
            "location": "Bengaluru",
            "url": "https://example.com/2",
            "description": "Build FastAPI and SQL services in Python.",
            "apply_email": None,
        },
    ])
    rows = matching.search("python", location="Bengaluru", skills=["python", "fastapi"], yc_only=True)
    assert len(rows) == 1
    assert rows[0]["company"] == "FastYC (YC W25)"
    assert rows[0]["match"] == 100


def test_api_posts_dedupe_contacts_chat_and_apply():
    _seed_profile()
    client = TestClient(app)

    post_text = "Hiring Python Intern at NovaLabs Bengaluru! Send CV to jobs@novalabs.in"
    r1 = client.post("/api/posts", json={"text": post_text})
    assert r1.status_code == 200
    d1 = r1.json()
    assert d1["duplicate"] is False
    assert d1["apply_email"] == "jobs@novalabs.in"

    # Pasting again with different whitespace must dedupe
    r2 = client.post("/api/posts", json={"text": "Hiring  Python   Intern at NovaLabs Bengaluru! Send CV to jobs@novalabs.in"})
    assert r2.status_code == 200
    d2 = r2.json()
    assert d2["duplicate"] is True
    assert d2["job_id"] == d1["job_id"]

    # Contacts CSV
    rc = client.post("/api/contacts", json={"csv": "priya@startup.in, Priya, StartupX, SWE Intern"})
    assert rc.status_code == 200
    assert rc.json()["queued"] == 1

    # Chat fallback without LLM key
    chat_resp = client.post("/api/chat", json={"message": "python intern"})
    assert chat_resp.status_code == 200
    assert len(chat_resp.json()["jobs"]) >= 1

    # Apply in review mode -> draft, then send in DRY_RUN
    ra = client.post("/api/apply", json={"job_id": d1["job_id"], "mode": "review"})
    assert ra.status_code == 200
    app_id = ra.json()["application_id"]
    assert ra.json()["status"] == "draft"

    rs = client.post(f"/api/applications/{app_id}/send")
    assert rs.status_code == 200
    assert rs.json()["status"] == "dry_run"


def test_yc_pipeline_with_mocked_http():
    class FakeResp:
        def __init__(self, status_code=200, text="", data=None):
            self.status_code = status_code
            self.text = text
            self._data = data

        def raise_for_status(self):
            if self.status_code >= 400:
                raise RuntimeError("http error")

        def json(self):
            return self._data

    class FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, url, params=None):
            if "hiring.json" in url:
                return FakeResp(
                    data=[
                        {
                            "slug": "coolai",
                            "name": "CoolAI",
                            "website": "https://coolai.example.com",
                            "one_liner": "AI tools",
                            "batch": "Winter 2025",
                            "all_locations": "Bengaluru",
                        }
                    ]
                )
            if "coolai.example.com" in url:
                return FakeResp(text='<a href="https://jobs.lever.co/coolai">Jobs</a>')
            if "api.lever.co/v0/postings/coolai" in url:
                return FakeResp(
                    data=[
                        {
                            "id": "r1",
                            "text": "Software Engineer Intern",
                            "categories": {"location": "Bengaluru"},
                            "hostedUrl": "https://jobs.lever.co/coolai/r1",
                            "descriptionPlain": "Python and FastAPI internship.",
                        }
                    ]
                )
            return FakeResp(status_code=404, text="")

    with patch("app.yc.httpx.AsyncClient", return_value=FakeClient()):
        asyncio.run(yc.refresh(limit=5))

    assert yc.status["stage"] == "Done"
    assert yc.status["new_jobs"] == 1
    rows = db.q("SELECT * FROM jobs WHERE source='yc:lever'")
    assert len(rows) == 1
    assert "CoolAI (YC Winter 2025)" in rows[0]["company"]


def test_replies_classification_and_bounce_detection():
    assert replies.classify("Let's schedule an interview next week") == "interview"
    assert replies.classify("Unfortunately we are not moving forward") == "rejected"
    assert replies.classify("Thanks for reaching out!") == "replied"

    assert replies.is_bounce("mailer-daemon@googlemail.com", "Delivery Status Notification (Failure)") is True
    assert replies.is_bounce("recruiter@acme.com", "Interview invite") is False

    known = {"hr@broken-domain.in", "jobs@acme.com"}
    bounced = replies.extract_bounced_recipient("550 5.1.1 The email account hr@broken-domain.in does not exist", known)
    assert bounced == "hr@broken-domain.in"


def test_followups_due_and_send(monkeypatch: pytest.MonkeyPatch):
    profile = _seed_profile()
    jid = db.run(
        "INSERT INTO jobs(source,ext_id,company,title,location,url,description,apply_email) VALUES('post','p1','Acme','SWE Intern','Remote','','Desc','hr@acme.com')"
    )
    db.run(
        "INSERT INTO applications(job_id,status,subject,body,msgid,last_sent,followups) VALUES(?,'applied','Subj','Body','<m1>',datetime('now','-6 days'),0)",
        (jid,),
    )
    monkeypatch.setenv("FOLLOWUP_DAYS", "5")
    monkeypatch.setenv("MAX_FOLLOWUPS", "2")
    monkeypatch.setattr(followups, "in_window", lambda: True)

    assert len(followups.due()) == 1
    with patch("app.followups.mailer.send", return_value=("applied", "<m2>")) as mock_send:
        sent = followups.run()
    assert sent == 1
    assert mock_send.called
    row = db.q("SELECT followups FROM applications")[0]
    assert row["followups"] == 1


def test_autoapply_plan_never_guesses_authorization_or_sponsorship():
    profile_incomplete = {
        "name": "Aarav Sharma",
        "email": "aarav@example.com",
        "authorized": "",
        "sponsorship": "",
    }
    auth_field = {
        "id": "1",
        "tag": "select",
        "label": "Are you legally authorized to work?",
        "name": "auth",
        "required": True,
        "options": [{"id": "yes", "label": "Yes"}, {"id": "no", "label": "No"}],
    }
    act, _, _ = autoapply.plan(auth_field, profile_incomplete, {"title": "Intern", "company": "X"}, "cover", "resume.pdf")
    assert act == "unknown"

    spons_field = {
        "id": "2",
        "tag": "select",
        "label": "Will you require visa sponsorship?",
        "name": "spons",
        "required": True,
        "options": [{"id": "yes", "label": "Yes"}, {"id": "no", "label": "No"}],
    }
    act2, _, _ = autoapply.plan(spons_field, profile_incomplete, {"title": "Intern", "company": "X"}, "cover", "resume.pdf")
    assert act2 == "unknown"

    resume_field = {"id": "3", "tag": "file", "label": "Resume/CV", "name": "resume", "required": True}
    act3, val3, _ = autoapply.plan(resume_field, profile_incomplete, {"title": "Intern", "company": "X"}, "cover", "resume.pdf")
    assert act3 == "file"
    assert val3 == "resume.pdf"


def test_llm_provider_switching_and_no_tools_mode(monkeypatch: pytest.MonkeyPatch):
    _seed_profile()
    jobs.upsert([
        {
            "source": "greenhouse",
            "ext_id": "g_llm",
            "company": "QwenCorp",
            "title": "Python Intern",
            "location": "Remote",
            "url": "https://example.com/qwen",
            "description": "Python FastAPI intern role.",
            "apply_email": None,
        }
    ])

    monkeypatch.setenv("LLM_BASE_URL", "http://localhost:11434/v1")
    monkeypatch.setenv("LLM_MODEL", "qwen2.5:7b-instruct")
    monkeypatch.setenv("LLM_TOOLS", "false")

    kind, base, _, model = llm._provider()
    assert kind == "openai"
    assert base == "http://localhost:11434/v1"
    assert model == "qwen2.5:7b-instruct"

    with patch("app.llm._openai_chat", return_value={"choices": [{"message": {"content": "Found a Python Intern role at QwenCorp."}}]}):
        reply, cards = llm.chat("python intern", [], {"skills": ["python"]})
    assert "QwenCorp" in reply
    assert len(cards) == 1

    # Bad JSON from weak model falls back cleanly without crashing
    assert llm._json("not json at all") == {}


def test_referral_endpoint_and_fallback():
    _seed_profile()
    client = TestClient(app)
    r_post = client.post("/api/posts", json={"text": "Backend Intern at Acme Bengaluru"}).json()
    client.post("/api/contacts", json={"csv": "priya@acme.com, Priya, Acme, Engineer"})

    resp = client.post("/api/referral", json={"job_id": r_post["job_id"]})
    assert resp.status_code == 200
    data = resp.json()
    assert data["to_email"] == "priya@acme.com"
    assert "Priya" in data["body"]
    assert "Acme" in data["subject"]
    assert "Aarav Sharma" in data["body"]

    send_resp = client.post("/api/referral/send", json={"to_email": "priya@acme.com", "subject": data["subject"], "body": data["body"]})
    assert send_resp.status_code == 200
    assert send_resp.json()["status"] == "dry_run"


def test_resume_extract_profile_parses_links_and_fields():
    resume_text = (
        "Aarav Sharma\n"
        "Bengaluru | +91 9876543210 | aarav@example.com\n"
        "IILM University - B.Tech CSE\n"
        "Skills: Python, FastAPI, React, SQL\n"
    )
    extra_links = [
        "https://linkedin.com/in/aarav-sharma",
        "https://github.com/aaravsharma",
        "https://aarav.dev",
    ]
    prof = llm.extract_profile(resume_text, extra_links=extra_links)
    assert prof["email"] == "aarav@example.com"
    assert prof["linkedin"] == "https://linkedin.com/in/aarav-sharma"
    assert prof["github"] == "https://github.com/aaravsharma"
    assert prof["portfolio"] == "https://aarav.dev"
    assert prof["location"] == "Bengaluru"
    assert "IILM University" in prof["university"]
    assert "python" in prof["skills"]


def test_jobs_fetch_ashby_remotive_and_arbeitnow():
    class FakeResp:
        def __init__(self, data):
            self._data = data

        def raise_for_status(self):
            return None

        def json(self):
            return self._data

    class FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, url, params=None):
            if "ashbyhq.com" in url:
                return FakeResp({"jobs": [{"id": "a1", "title": "SWE Intern", "location": "Remote", "jobUrl": "https://jobs.ashbyhq.com/x/a1", "descriptionPlain": "Email hiring@x.dev to apply."}]})
            if "remotive.com" in url:
                return FakeResp({"jobs": [{"id": 101, "title": "Python Intern", "company_name": "RemCo", "candidate_required_location": "Worldwide", "url": "https://remotive.com/101", "description": "<p>Remote role</p>"}]})
            if "arbeitnow.com" in url:
                return FakeResp({"data": [{"slug": "be-intern", "title": "Backend Intern", "company_name": "ArbCo", "location": "", "remote": True, "url": "https://arbeitnow.com/be", "description": "<p>FastAPI role</p>"}]})
            return FakeResp({"jobs": []} if "greenhouse" in url else [])

    with patch("app.jobs.httpx.AsyncClient", return_value=FakeClient()):
        fetched = asyncio.run(jobs.fetch_all())

    sources = {j["source"] for j in fetched}
    assert {"ashby", "remotive", "arbeitnow"}.issubset(sources)
    ash = next(j for j in fetched if j["source"] == "ashby")
    assert ash["apply_email"] == "hiring@x.dev"


def test_autopilot_run_once_endpoint():
    _seed_profile()
    client = TestClient(app)
    with patch("app.main.autopilot.cycle") as mock_cycle:
        r = client.post("/api/autopilot/run")
    assert r.status_code == 200
    assert r.json()["started"] is True


def test_gmail_oauth_flow_mailer_and_replies(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "test-cid")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "test-csec")
    monkeypatch.setenv("DRY_RUN", "false")

    client = TestClient(app)
    st = client.get("/api/gmail/status").json()
    assert st["configured"] is True
    assert st["connected"] is False

    login_resp = client.get("/api/gmail/login", follow_redirects=False)
    assert login_resp.status_code in (302, 307)
    assert "accounts.google.com" in login_resp.headers["location"]
    assert "test-cid" in login_resp.headers["location"]

    # Simulate OAuth token stored in kv
    gmail_oauth.save_tokens({
        "access_token": "tok123",
        "refresh_token": "ref123",
        "expires_at": 9999999999,
        "email": "student@gmail.com",
    })
    assert client.get("/api/gmail/status").json()["connected"] is True

    # Send via mocked Gmail API
    with patch("app.gmail_oauth.send_raw_message", return_value={"id": "msg1"}) as mock_send:
        status, _ = mailer.send("hr@acme.com", "Application", "Hello!", sender_name="Aarav")
    assert status == "applied"
    assert mock_send.called

    # Scan replies via mocked Gmail API
    jid = db.run(
        "INSERT INTO jobs(source,ext_id,company,title,location,url,description,apply_email) VALUES('post','g_o','Acme','SWE','Remote','','Desc','hr@acme.com')"
    )
    db.run(
        "INSERT INTO applications(job_id,status,subject,body,msgid,last_sent,followups) VALUES(?,'applied','Subj','Body','<m1>',datetime('now'),0)",
        (jid,),
    )
    with patch("app.gmail_oauth.list_recent_messages", return_value=[{"from": "hr@acme.com", "subject": "Interview invite", "body": "Let's schedule a quick call"}]):
        n = replies.check()
    assert n == 1
    assert db.q("SELECT status FROM applications WHERE job_id=?", (jid,))[0]["status"] == "interview"

    # Disconnect
    assert client.post("/api/gmail/disconnect").json()["connected"] is False
