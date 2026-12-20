# Hopper: AI job hunter MVP

Chat for jobs, auto-apply by email, track everything.

## Run
```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
playwright install chromium
cp .env.example .env        # add ANTHROPIC_API_KEY (works without it, with basic search + template emails)
uvicorn app.main:app --reload
```
Open http://localhost:8000, then: upload resume, Refresh jobs, chat.

## How it works
- `app/jobs.py`: pulls jobs from Greenhouse and Lever public APIs (edit `companies.json`; find a company's token in its careers URL).
- `app/matching.py`: keyword + skills + fresher-title scoring.
- `app/llm.py`: Claude with tools (`search_jobs`, `apply_to_job`, `list_applications`), resume parsing, hiring-post extraction, tailored emails.
- `app/applier.py`: draft, review, send. Roles with an email get emailed; ATS roles get a ready note plus the apply link.
- `app/mailer.py`: Gmail SMTP with App Password. `DRY_RUN=true` by default, so nothing is sent until you set `DRY_RUN=false`.

## YC startup jobs and internships
`Find YC startup jobs` (or `POST /api/yc/refresh`) loads YC companies marked as hiring from the public `yc-oss` directory,
finds each company's Greenhouse / Lever / Ashby board on its site, and pulls open roles. Companies with no detectable board get one
entry linking to their Work at a Startup page. Each click checks up to 200 new companies (newest batches first), so click again to go deeper.
Ask in chat for "YC internships" or "YC python roles in Bengaluru". YC drafts use a short founder-style note.
Applying: these boards have no email, so Hopper prepares the note and opens the apply link. It does not log in to Work at a Startup or fill ATS forms.

## Autopilot
Sidebar > Autopilot: set roles (e.g. `intern`), cities, per-day limit, then Start. Every hour it refreshes jobs (+YC), applies to new
matches by email or by filling the ATS form with Playwright (20-60s random gap between applications), and logs each result.
Anything it can't do honestly (unknown required question, captcha, validation error) lands in Applications as `needs_manual`
with a note and a screenshot in `data/shots`. Fill the profile fields (phone, links, work authorization, sponsorship): it never guesses those.
First runs: keep `AUTO_SUBMIT=false` (fills forms, screenshots, no submit), check `data/shots`, then set `AUTO_SUBMIT=true` and `DRY_RUN=false`.

## Email automation
Autopilot also: sends application emails (cap `EMAIL_DAILY_CAP`), scans your inbox read-only over IMAP (same Gmail App Password) and marks
`replied` / `interview` / `rejected`, and sends up to `MAX_FOLLOWUPS` follow-ups in the same thread after `FOLLOWUP_DAYS` of silence (only inside
`SEND_HOURS`; replies stop them). Paste contacts (`email, name, company, role`) under Autopilot to queue cold emails to people you chose.
Keep `DRY_RUN=true` until you've read a few drafts in the console.

## Next steps
Gmail OAuth instead of App Password, Playwright form-filling for ATS roles, embeddings for matching, WhatsApp Cloud API alerts, scheduled job drops, auth for multiple users.
