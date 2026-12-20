"""Fill and (optionally) submit Greenhouse / Lever / Ashby application forms with Playwright.
Guardrails: answers come only from the profile (or an LLM constrained to it); unknown required fields,
visible captchas and validation errors stop the run and send the job to the manual queue with a screenshot."""
import os, re
from . import llm

SHOTS = "data/shots"; os.makedirs(SHOTS, exist_ok=True)
SUCCESS = re.compile(r"thank you|application (has been )?(received|submitted)|we.ve received|successfully submitted|thanks for applying", re.I)

JS = """() => {
 const out=[], groups={}; let n=0;
 const vis=e=>!!(e.offsetWidth||e.offsetHeight||e.getClientRects().length);
 const txt=e=>((e&&(e.innerText||e.textContent))||"").replace(/\\s+/g," ").trim();
 const labelOf=e=>{let l=e.getAttribute("aria-label");
  if(!l&&e.id){const x=document.querySelector('label[for="'+CSS.escape(e.id)+'"]');if(x)l=txt(x);}
  if(!l){const x=e.closest("label");if(x)l=txt(x);}
  if(!l&&e.getAttribute("aria-labelledby"))l=e.getAttribute("aria-labelledby").split(" ").map(i=>txt(document.getElementById(i))).join(" ");
  if(!l){const f=e.closest("fieldset,.field,.application-field,[class*=field],[class*=question]");const x=f&&f.querySelector("label,legend");if(x)l=txt(x);}
  return (l||e.placeholder||e.name||"").trim();};
 for(const e of document.querySelectorAll("input,textarea,select")){
  const t=(e.type||e.tagName).toLowerCase();
  if(["hidden","submit","button","image","reset","search"].includes(t))continue;
  if(t!=="file"&&!vis(e))continue;
  const id=String(n++);e.setAttribute("data-hop",id);
  const lab=labelOf(e),req=e.required||e.getAttribute("aria-required")==="true"||/\\*|required/i.test(lab);
  if(t==="radio"){const g=groups[e.name]=groups[e.name]||{id:"g"+e.name,tag:"radio",name:e.name,required:req,options:[],
    label:txt(e.closest("fieldset")&&e.closest("fieldset").querySelector("legend"))||txt(e.closest("[class*=field],[class*=question]")&&e.closest("[class*=field],[class*=question]").querySelector("label,legend,.label"))||e.name};
   g.options.push({id,label:txt(e.closest("label"))||lab});continue;}
  const o={id,tag:e.tagName==="SELECT"?"select":(e.tagName==="TEXTAREA"?"textarea":t),label:lab,required:req,name:e.name||"",
    combo:e.getAttribute("role")==="combobox"||!!e.getAttribute("aria-autocomplete")};
  if(e.tagName==="SELECT")o.options=[...e.options].map(x=>({id:x.value,label:txt(x)}));
  out.push(o);}
 return out.concat(Object.values(groups));}"""

CAPTCHA_JS = """() => [...document.querySelectorAll("iframe[src*='recaptcha/api2/anchor'],iframe[src*='hcaptcha.com']")]
  .some(f=>f.offsetWidth>100&&f.offsetHeight>40&&!/size=invisible/.test(f.src))"""

def apply_url(job):
    u, src = job["url"] or "", job["source"] or ""
    if src.endswith("lever") and not u.rstrip("/").endswith("/apply"): return u.rstrip("/") + "/apply"
    if src.endswith("ashby") and not u.rstrip("/").endswith("/application"): return u.rstrip("/") + "/application"
    return u

def _known(lab, p, cover):
    L, name = lab.lower(), (p.get("name") or "").strip()
    first, last = (name.split(" ", 1) + [""])[:2]
    for rx, val in [(r"first name|given name", first), (r"last name|surname|family name", last),
                    (r"full name|^name\b|your name|legal name", name), (r"e-?mail", p.get("email")),
                    (r"phone|mobile|contact number", p.get("phone")), (r"linkedin", p.get("linkedin")),
                    (r"github", p.get("github")),
                    (r"portfolio|website|personal (site|page)|\burl\b", p.get("portfolio") or p.get("github") or p.get("linkedin")),
                    (r"current (company|employer)|most recent (company|employer)", "Student"),
                    (r"university|college|school", p.get("university")),
                    (r"location|city|where are you|reside", p.get("location") or (p.get("cities") or [""])[0]),
                    (r"cover letter|additional information|anything else|message to|comments", cover)]:
        if val and re.search(rx, L): return ("text", val)
    if re.search(r"authori[sz]ed to work|legally (authori|eligible)|right to work|work authori", L): return ("yn", p.get("authorized"))
    if re.search(r"sponsor", L): return ("yn", p.get("sponsorship"))
    if re.search(r"gender|race|ethnic|veteran|disabilit|hispanic|pronoun|sexual orientation", L): return ("decline", None)
    if re.search(r"how did you (hear|find)|where did you (hear|find)", L): return ("hear", None)
    return None

def _pick(options, kind, val):
    pats = {"decline": r"decline|prefer not|don.?t wish|do not wish|not to (say|answer|disclose)|rather not",
            "hear": r"company (web)?site|career|job board|linkedin|other"}
    for o in options:
        l = (o["label"] or "").strip()
        if not l or re.match(r"^(select|choose|please|--)", l, re.I): continue
        if kind == "yn" and val and l.lower().startswith(str(val).lower()): return o
        if kind in pats and re.search(pats[kind], l, re.I): return o
        if kind == "text" and val and str(val).lower() in l.lower(): return o
    return None

def plan(c, p, job, cover, resume):
    """-> (action, value, option). action: fill | select | radio | check | file | skip | unknown"""
    lab, tag = (c["label"] or c.get("name") or ""), c["tag"]
    if tag == "file":
        if re.search(r"resume|cv", (lab + c.get("name", "")).lower()): return ("file", resume, None)
        return ("unknown", None, None) if c["required"] else ("skip", None, None)
    if tag == "checkbox":
        return ("check", True, None) if re.search(r"agree|acknowledg|consent|privacy|terms|certify|confirm", lab.lower()) else ("skip", None, None)
    k = _known(lab, p, cover)
    if tag in ("select", "radio"):
        if not k:
            return ("unknown", None, None) if c["required"] else ("skip", None, None)
        o = _pick(c.get("options", []), k[0], k[1])
        return ("select" if tag == "select" else "radio", None, o) if o else (("unknown", None, None) if c["required"] else ("skip", None, None))
    if k and k[0] == "text": return ("fill", k[1], None)
    if c["required"]:
        a = llm.answer(lab, p, job)
        return ("fill", a, None) if a else ("unknown", None, None)
    return ("skip", None, None)

def submit(job, app, profile, resume):
    from playwright.sync_api import sync_playwright
    shot = f"{SHOTS}/app{app['id']}.png"
    with sync_playwright() as pw:
        b = pw.chromium.launch(headless=os.getenv("HEADLESS", "true").lower() != "false")
        page = b.new_context(viewport={"width": 1280, "height": 2000}).new_page()
        try:
            page.goto(apply_url(job), wait_until="domcontentloaded", timeout=45000); page.wait_for_timeout(3000)
            fr = page.query_selector("iframe#grnhse_iframe")
            t = fr.content_frame() if fr else page
            if t.evaluate(CAPTCHA_JS) or page.evaluate(CAPTCHA_JS):
                page.screenshot(path=shot, full_page=True); return ("needs_manual", "Captcha on form")
            missing = []
            for c in t.evaluate(JS):
                act, val, opt = plan(c, profile, job, app["body"], resume)
                try:
                    if act == "unknown": missing.append(c["label"] or c["name"])
                    elif act == "file": t.locator(f'[data-hop="{c["id"]}"]').set_input_files(val)
                    elif act == "fill":
                        loc = t.locator(f'[data-hop="{c["id"]}"]'); loc.fill(val)
                        if c.get("combo"): page.wait_for_timeout(900); loc.press("ArrowDown"); loc.press("Enter")
                    elif act == "select": t.locator(f'[data-hop="{c["id"]}"]').select_option(label=opt["label"])
                    elif act == "radio": t.locator(f'[data-hop="{opt["id"]}"]').check(force=True)
                    elif act == "check": t.locator(f'[data-hop="{c["id"]}"]').check(force=True)
                except Exception as e:
                    if c["required"]: missing.append(f'{c["label"]} ({type(e).__name__})')
            if missing:
                page.screenshot(path=shot, full_page=True); return ("needs_manual", "Needs you: " + "; ".join(missing)[:300])
            if os.getenv("AUTO_SUBMIT", "false").lower() != "true":
                page.screenshot(path=shot, full_page=True); return ("dry_run", f"Filled, not submitted. Screenshot: {shot}")
            t.locator("button[type=submit], input[type=submit], button:has-text('Submit')").first.click()
            page.wait_for_timeout(6000)
            page.screenshot(path=shot, full_page=True)
            if SUCCESS.search(page.content()): return ("applied", "Submitted via form")
            errs = " | ".join(page.locator("[role=alert], [class*=error]").all_inner_texts())[:250]
            return ("needs_manual", f"Not confirmed. {errs}")
        except Exception as e:
            return ("needs_manual", f"Form error: {type(e).__name__}: {str(e)[:150]}")
        finally:
            b.close()
