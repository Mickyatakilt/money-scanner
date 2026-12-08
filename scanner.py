#!/usr/bin/env python3
"""Daily money scanner. Free sources only, stdlib only.
Finds paid jobs >= MIN_PAY, certifies them with strict rules, scores real odds,
optionally has Gemini/OpenAI double-check, writes report.html, emails it."""
import json, os, re, sys, time, smtplib, urllib.request, urllib.parse
from datetime import datetime, timezone
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart

MIN_PAY = float(os.environ.get("MIN_PAY", 10))
UA = {"User-Agent": "money-scanner/1.0"}

def get(url, headers=None, timeout=25):
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers={**UA, **(headers or {})})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode())
        except Exception:
            if attempt == 2: raise
            time.sleep(3)

# ---------- SOURCES: each returns list of dict items ----------
def src_superteam():
    out = []
    for t in ("bounty", "project"):
        try:
            data = get(f"https://superteam.fun/api/listings?take=60&type={t}&status=open")
        except Exception as e:
            print("superteam err", e, file=sys.stderr); continue
        for d in data:
            if d.get("type") != "project": continue   # bounties = contests: winner picked later, no instant pay
            if d.get("token") not in ("USDC", "USDT", "USDG"):  # only stablecoins = real dollars
                continue
            amt = d.get("rewardAmount") or d.get("maxRewardAsk") or 0
            subs = (d.get("_count") or {}).get("Submission", 0)
            out.append(dict(
                source="Superteam Earn", id=d["id"], title=d["title"], pay=float(amt),
                kind="freelance project",
                url=f"https://superteam.fun/earn/listing/{d['slug']}",
                deadline=d.get("deadline"), competition=subs,
                sponsor=(d.get("sponsor") or {}).get("name"),
                sponsor_verified=bool((d.get("sponsor") or {}).get("isVerified")),
                pay_note=f"{amt} {d.get('token')} = TOTAL PRIZE POOL for all winners, not your share (stablecoin = $1). Payout in crypto: needs a wallet, you set it up.",
                paid_upfront=False, platform_terms=True, human_only=d.get("agentAccess") == "HUMAN_ONLY",
                winners_announced=bool(d.get("isWinnersAnnounced")),
                fixed_pay=d.get("compensationType") == "fixed", payout_style="winner(s) only"))
    return out

def src_freelancer():
    out = []
    qs = urllib.parse.urlencode({"limit": 100, "full_description": "true", "min_avg_price": 10,
                                 "sort_field": "time_submitted", "project_types[]": "fixed",
                                 "languages[]": "en"})
    try:
        data = get(f"https://www.freelancer.com/api/projects/0.1/projects/active/?{qs}")["result"]["projects"]
    except Exception as e:
        print("freelancer err", e, file=sys.stderr); return out
    for p in data:
        b = p.get("budget") or {}
        rate = (p.get("currency") or {}).get("exchange_rate") or 1
        lo, hi = (b.get("minimum") or 0) * rate, (b.get("maximum") or 0) * rate
        up = p.get("upgrades") or {}
        bids = (p.get("bid_stats") or {}).get("bid_count", 0)
        out.append(dict(
            source="Freelancer.com", id=str(p["id"]), title=p["title"], pay=round(lo, 2), pay_max=round(hi, 2),
            currency=(p.get("currency") or {}).get("code","USD"), pay_hi_raw=hi,
            kind="freelance gig", url="https://www.freelancer.com/projects/" + p.get("seo_url", ""),
            deadline=None, competition=bids, sponsor=None, sponsor_verified=False,
            pay_note=f"budget ~${lo:.0f}-${hi:.0f} USD (often just Freelancer default tiers; real price is whatever the client accepts). Payment via Freelancer milestone/escrow.",
            paid_upfront=False, platform_terms=True, human_only=True, winners_announced=False,
            fixed_pay=True, payout_style="hired bidder", nda=bool(up.get("NDA") or up.get("nonpublic")),
            description=(p.get("description") or p.get("preview_description") or "")[:800]))
    return out

def src_github_bounties():
    out = []
    hdr = {"Accept": "application/vnd.github+json"}
    tok = os.environ.get("GITHUB_TOKEN")
    if tok: hdr["Authorization"] = f"Bearer {tok}"
    q = urllib.parse.quote('label:"💎 Bounty" state:open type:issue comments:<6')
    try:
        data = get(f"https://api.github.com/search/issues?q={q}&sort=created&per_page=25", hdr)["items"]
    except Exception as e:
        print("github err", e, file=sys.stderr); return out
    for it in data:
        text = (it.get("title", "") + " " + (it.get("body") or ""))
        m = re.search(r"\$\s?([0-9][0-9,]*)", text)
        amt = float(m.group(1).replace(",", "")) if m else 0
        repo = it["repository_url"].split("repos/")[-1]
        out.append(dict(
            source="GitHub/Algora bounty", id=it["html_url"], title=f"{repo}: {it['title']}", pay=amt,
            kind="open-source bounty", url=it["html_url"], deadline=None,
            competition=it.get("comments", 0), sponsor=repo, sponsor_verified=False,
            pay_note=f"${amt:.0f} read from issue text. Label can be added by anyone: verify the Algora bot comment before working.",
            paid_upfront=False, platform_terms=bool(m), human_only=True, winners_announced=False,
            fixed_pay=bool(m), payout_style="first merged PR"))
    return out

SOURCES = [src_freelancer, src_superteam]  # src_github_bounties disabled: label is unverified, spam repo fills results

# ---------- CERTIFICATION (strict, deterministic) ----------
SCAM_TERMS = [r"research papers?", r"political", r"(ticket|booking|tatkal|irctc|sneaker|appointment) (bot|software|automation|script)", r"tatkal", r"irctc",
  r"bulk e?mail\w*", r"email (platform|blast)", r"mass (email|dm|message)", r"solana", r"web3", r"smart contract", r"contests?", r"competitions?", r"prizes?", r"winners?", r"challenges?", r"hackathons?", r"bount(y|ies)", r"giveaways?",
  r"rev(enue)?.?share", r"royalt(y|ies)", r"equity", r"exposure", r"(free|unpaid|paid) (trial|test)", r"test (task|project|sample)",
  r"paid (after|upon|once) (sales?|results?|launch|approval by)", r"per (sale|lead|signup|install)", r"performance.based",
  r"pay(ment)? (is )?(pending|later|after \d+ (days|weeks|months))", r"net ?(30|45|60)", r"payment on (completion of )?the (project|campaign) ends",
  r"sample (work|video)s? (first|required)", r"audition", r"pay (a )?(fee|deposit)", r"registration fee", r"send (me )?(gift ?card|crypto)", r"whatsapp", r"telegram me",
  r"outside (of )?(the )?(platform|freelancer)", r"western union", r"cash ?app", r"zelle", r"investments?", r"forex",
  r"crypto (trading|investment)", r"bank (login|details)", r"ssn", r"passport", r"bet(ting)?", r"casino", r"gambling",
  r"adult", r"nsfw", r"fake (review|account)s?", r"buy\w* .{0,20}(accounts|followers)", r"recover\w*\W+(\w+\W+){0,4}(account|password)s?",
  r"hack(ing|er)?", r"crack(ed|ing)?", r"bypass", r"account (for sale|rental)", r"rent\w* .{0,15}accounts?",
  r"trusted freelancer", r"freshers? needed", r"no experience needed", r"collaboration needed", r"long.?term partner",
  r"commission.only", r"referral.{0,20}recruit", r"mlm", r"captcha", r"plagiari[sz]e[sd]?", r"essays?", r"homework", r"exams?",
  r"thesis", r"dissertation", r"assignments?",
  # supervisor-found categories
  r"reddit (community|posts?|accounts?|karma)", r"organic (reddit|accounts?)", r"content partner", r"undisclosed", r"affiliate partners?", r"sweepstakes", r"leads?", r"email (database|list)",
  r"scrap(e|ing) emails?", r"phone numbers?", r"data ?base of", r"nft", r"(\d+|multi).?level", r"referral (platform|system|program) (build|develop)",
  r"apply to \d+", r"outreach", r"cold (call|email)", r"call (center|outreach)", r"dm (people|users)", r"engagement (pod|farm)"]
SCAM = re.compile(r"\b(" + "|".join(SCAM_TERMS) + r")\b", re.I)

DOABLE = re.compile(r"\b(pdf|word|docx?|convert\w*|conversion|ocr|reformat\w*|format\w*|clean ?up|deduplicat\w*|list building|lead list|data collection|data cleaning|copy.?paste|web research|excel|csv|json|xml|resize|batch|tagging|labell?ing|categoriz\w*|translat\w*|transcri\w*|data entry|article|translat\w*|transcri\w*|data entry|research|seo|"
  r"spreadsheet|excel|google sheets?|scrap\w*|automat\w*|"
  r"python|javascript|react|website|landing page|chatbot|bot|api|plugin|wordpress|shopify|logo|banner|thumbnail|"
  r"presentation|slides|powerpoint|listing|virtual assistant|ai)\b", re.I)
PHYSICAL = re.compile(r"\b(draft(ing|er)|electrical|diagrams?|schematics?|hypnosis|meditation|music production|audio production|sound design|songs?|tracks?|voice.?over|mixing|mastering|medical|legal|lawyer|tax|accounting|bookkeeping|nursing|therapy|dress|sewing|fashion|music(ian)?|oud|singer|dj|keynote|speaker|speech|on.?site|in.?person|physical|"
  r"print(ed|ing)?|resin|furniture|construction|architect\w*|barndominium|structural|blueprint|cad|solidworks|autocad|revit|"
  r"3d print\w*|photograph\w*|videograph\w*|filming|delivery|driver|mechanic\w*|plumb\w*|electrician|cleaning|"
  r"data ?center layout|engineer(ing)? review|floor ?plan|interior)\b", re.I)

WRITING = re.compile(r"\b(writ(e|er|ers|ing|ten)|copy ?writ\w*|copy|article|articles|blog|blogs|content (writ|creat|manag)\w*|ghost ?writ\w*|"
  r"script ?writ\w*|captions?|newsletters?|product descriptions?|descriptions?|ebook|e-book|proofread\w*|editing (text|articles?)|"
  r"rewrit\w*|paraphras\w*|essays?|resume|cv|cover letter|press release|social media (posts?|content|manager)|threads?|"
  r"seo (content|article)|story|stories|poem|lyrics|speech|course (content|creation|outline)|curriculum|lesson|lectures?|notes)\b", re.I)

def laptop_ok(it):
    if it["source"] == "Superteam Earn": return True, ""   # all digital
    if WRITING.search(it["title"]): return False, "writing job (Mike: no writing)"
    txt = it["title"] + " " + (it.get("description") or "")
    if PHYSICAL.search(it["title"]) or len(PHYSICAL.findall(txt)) >= 2: return False, "needs physical/in-person/special-license work"
    if len(WRITING.findall(txt)) >= 3: return False, "mostly a writing job (Mike: no writing)"
    if not DOABLE.search(txt): return False, "not clearly a laptop + AI task"
    return True, ""

def certify(it):
    why_fail, notes = [], []
    if it["pay"] < MIN_PAY: why_fail.append(f"pay ${it['pay']:.0f} is under the ${MIN_PAY:.0f} minimum")
    if not it.get("platform_terms"): why_fail.append("no written payout amount")
    if it.get("paid_upfront"): why_fail.append("asks for upfront payment")
    if it["source"] == "Freelancer.com" and it.get("currency", "USD") != "USD":
        notes.append(f"priced in {it['currency']}: converted to USD, double-check")
        if it["pay"] > 500: why_fail.append("non-USD price converts to a suspiciously big amount (likely typo)")
    if it["source"] == "Freelancer.com" and it["pay"] > 2000: why_fail.append("pay over $2,000 for a quick gig: likely typo or too big")
    if it.get("nda"): why_fail.append("NDA/hidden project (can't verify)")
    if it.get("winners_announced"): why_fail.append("winners already announced")
    ok, why = laptop_ok(it)
    if not ok: why_fail.append(why)
    if it["source"] == "Freelancer.com" and len(it.get("description") or "") < 120:
        why_fail.append("task description too vague to judge")
    blob = " ".join(str(it.get(k) or "") for k in ("title", "description", "pay_note"))
    if SCAM.search(blob): why_fail.append("scam keyword in listing text")
    if it.get("deadline"):
        try:
            dl = datetime.fromisoformat(it["deadline"].replace("Z", "+00:00"))
            left = (dl - datetime.now(timezone.utc)).total_seconds() / 3600
            it["hours_left"] = round(left)
            if left < 6: why_fail.append("deadline under 6 hours away")
        except Exception: pass
    # odds: expected value ~ pay * P(win). Winner-takes-all => P ~ 1/(competition+1)
    comp = max(it.get("competition", 0), 0)
    n_winners = 1
    it["win_chance"] = round(min(1.0, n_winners / (comp + 1)), 3)
    it["expected_value"] = round(it["pay"] * it["win_chance"], 2)
    if comp >= 100: notes.append(f"{comp} competitors: low odds")
    if it["source"] == "Freelancer.com": notes.append("Freelancer: never move chat/payment off-platform; pay only via milestone")
    if it["source"] == "Superteam Earn": notes.append("paid in USDC to a crypto wallet; Mike must set up the wallet/profile himself")
    if it["source"].startswith("GitHub"): notes.append("needs coding: AI can draft the fix, you review before submitting")
    if not it.get("sponsor_verified") and it["source"] == "Superteam Earn": notes.append("sponsor not verified: read past winners first")
    if why_fail: it["tier"] = "REJECTED"
    elif it["win_chance"] >= 0.05 and not notes_has_risk(notes) and it["source"] == "Superteam Earn" and it.get("sponsor_verified"): it["tier"] = "VERIFIED"
    else: it["tier"] = "MAYBE" if it["win_chance"] >= 0.01 else "REJECTED"
    if it["tier"] == "REJECTED" and not why_fail: why_fail.append(f"odds too low (~{it['win_chance']*100:.1f}% chance)")
    it["why_fail"], it["notes"] = why_fail, notes
    return it

def notes_has_risk(notes): return any("verify the Algora" in n for n in notes)

# ---------- AI SECOND CHECK (batched) + PROPOSAL DRAFTS ----------
def gemini(prompt, tries=4):
    key = os.environ.get("GEMINI_API_KEY")
    models = [os.environ.get("GEMINI_MODEL", "gemini-3.6-flash"), "gemini-3.5-flash-lite"]
    body = json.dumps({"contents": [{"parts": [{"text": prompt}]}],
                       "generationConfig": {"responseMimeType": "application/json"}}).encode()
    err = ""
    for model in models:
        for attempt in range(tries):
            try:
                req = urllib.request.Request(
                    f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={key}",
                    data=body, headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=60) as r:
                    return json.loads(json.loads(r.read())["candidates"][0]["content"]["parts"][0]["text"]), ""
            except Exception as e:
                err = str(e)[:80]; time.sleep(8 * (attempt + 1))
    return None, err

def slim(i, n):
    return {"i": n, "title": i["title"], "source": i["source"], "pay_usd": i["pay"], "currency": i.get("currency", "USD"),
            "competition": i["competition"], "description": (i.get("description") or "")[:600]}

def ai_check(items, batch=8):
    if not os.environ.get("GEMINI_API_KEY") or not items: return
    for b in range(0, len(items), batch):
        chunk = items[b:b + batch]
        prompt = ("You are a strict checker for quick paid online jobs. The worker sits at a laptop with AI tools, wants a FIXED price "
                  "job of $10+ paid right when the work is delivered (within ~7 days), NO contests, NO prizes, NO revenue share, NO commission, "
                  "NO trial/test work, NO pay-later, NO work needing professional expertise, a license, engineering/medical/legal skill, or specialist audio/music/CAD tools, no scams, nothing that breaks a website's terms, no academic cheating, no spam. "
                  "For EACH job reply with a JSON array of objects "
                  '{"i":int,"verdict":"ok|risky|scam","laptop_ai_doable":bool,"pays_on_delivery":bool,"pay_looks_real":bool,"ai_can_produce_deliverable":bool,"is_writing_job":bool,"minutes_to_finish":int,"reason":"<=20 words"}. '
                  "pays_on_delivery is TRUE only if it reads like a normal fixed-price job paid when delivered. pay_looks_real is FALSE if the budget looks like a typo.\n"
                  + json.dumps([slim(i, n) for n, i in enumerate(chunk)]))
        res, err = gemini(prompt)
        by = {r.get("i"): r for r in res} if isinstance(res, list) else {}
        for n, it in enumerate(chunk):
            r = by.get(n)
            if not r:
                it["ai"] = {"verdict": "unchecked", "reason": f"AI check failed: {err or 'no answer'}"}
                if it["tier"] == "VERIFIED": it["tier"] = "MAYBE"
                continue
            it["ai"] = r
            if r.get("verdict") == "scam": it["tier"] = "REJECTED"; it["why_fail"].append("AI check: scam - " + str(r.get("reason", "")))
            elif r.get("pays_on_delivery") is False: it["tier"] = "REJECTED"; it["why_fail"].append("AI check: payment not clearly on delivery")
            elif r.get("is_writing_job") is True: it["tier"] = "REJECTED"; it["why_fail"].append("AI check: writing job (Mike: no writing)")
            elif r.get("ai_can_produce_deliverable") is False: it["tier"] = "REJECTED"; it["why_fail"].append("AI check: AI cannot produce the finished work by itself")
            elif r.get("laptop_ai_doable") is False: it["tier"] = "REJECTED"; it["why_fail"].append("AI check: not doable from a laptop")
            elif r.get("pay_looks_real") is False: it["tier"] = "REJECTED"; it["why_fail"].append("AI check: pay looks like a typo")
            elif r.get("verdict") == "ok" and r.get("pays_on_delivery") is True and r.get("ai_can_produce_deliverable") is True and it["win_chance"] >= 0.05 and it["source"] == "Freelancer.com": it["tier"] = "VERIFIED"
            elif it["tier"] == "VERIFIED" and r.get("verdict") != "ok": it["tier"] = "MAYBE"
        time.sleep(6)

def draft_proposals(items):
    if not os.environ.get("GEMINI_API_KEY") or not items: return
    prompt = ("Write a short bid message (max 110 words) for each job, from a freelancer. Rules: honest, specific to the job, no invented "
              "credentials or past clients, NEVER claim samples, portfolio, experience, or past work (the sender has none yet): instead describe exactly how the job will be done step by step, state a delivery time, ask ONE useful question, "
              "and say you start once a milestone for the full amount is funded. Friendly, plain English, no hype. Do not mention AI. "
              'Reply JSON array of {"i":int,"proposal":"..."}.\n' + json.dumps([slim(i, n) for n, i in enumerate(items)]))
    res, err = gemini(prompt)
    for r in (res if isinstance(res, list) else []):
        if isinstance(r.get("i"), int) and 0 <= r["i"] < len(items): items[r["i"]]["proposal"] = r.get("proposal")

# ---------- REPORT ----------
def esc(s): return (str(s) or "").replace("&", "&amp;").replace("<", "&lt;")

def render(items, counts):
    good = [i for i in items if i["tier"] in ("VERIFIED", "MAYBE") and (i.get("ai") or {}).get("verdict") == "ok"]
    unchecked = [i for i in items if i["tier"] in ("VERIFIED", "MAYBE") and (i.get("ai") or {}).get("verdict") != "ok"]
    good.sort(key=lambda i: (i["tier"] != "VERIFIED", -i["expected_value"]))
    rej = [i for i in items if i["tier"] == "REJECTED"]
    h = [f"<h2>Money scan {datetime.now().strftime('%a %b %d')}</h2>",
         f"<p>Scanned {len(items)} listings: {sum(i['tier']=='VERIFIED' for i in items)} verified, "
         f"{sum(i['tier']=='MAYBE' for i in items)} maybe, {len(rej)} rejected. Sources: " +
         ", ".join(f"{k} {v}" for k, v in counts.items()) + "</p>"]
    if not good: h.append("<p><b>Nothing passed today.</b> That is normal; the filter is strict on purpose.</p>")
    for i in good[:8]:
        ai = i.get("ai") or {}
        h.append(f"<div style='border:1px solid #ccc;border-radius:8px;padding:10px;margin:8px 0'>"
                 f"<b>[{i['tier']}] ${i['pay']:.0f}</b> &middot; {esc(i['kind'])} &middot; {esc(i['source'])}<br>"
                 f"<a href='{esc(i['url'])}'>{esc(i['title'])}</a><br>"
                 f"Real odds: ~{i['win_chance']*100:.0f}% ({i['competition']} competing) &middot; expected value ${i['expected_value']:.1f}"
                 + (f" &middot; {i['hours_left']}h left" if i.get('hours_left') else "") + "<br>"
                 f"<small>{esc(i['pay_note'])}<br>" + "<br>".join("&bull; " + esc(n) for n in i["notes"]) +
                 (f"<br>AI: {esc(ai.get('verdict'))}, ~{ai.get('minutes_to_finish','?')} min: {esc(ai.get('reason',''))}" if ai else "") +
                 "</small>" + (f"<details open><summary><b>Ready-to-send bid (edit the [LINK])</b></summary><pre style='white-space:pre-wrap;font-family:inherit'>{esc(i['proposal'])}</pre></details>" if i.get("proposal") else "") + "</div>")
    if unchecked: h.append(f"<p><small>{len(unchecked)} more jobs passed the filters but the AI second check did not confirm them, so they are not shown.</small></p>")
    h.append("<p style='background:#fff3cd;padding:8px;border-radius:6px'><b>Get-paid rule:</b> on Freelancer, do NOT start until the client has created AND funded a milestone (you will see it as 'funded' in the project). Deliver, request release, and the money is yours. Never accept payment or chat outside the platform. Payment time is not guaranteed by the data; the client releases it.</p>")
    h.append("<details><summary>Rejected (top 15, why)</summary><ul>")
    for i in sorted(rej, key=lambda i: -i["pay"])[:15]:
        h.append(f"<li>${i['pay']:.0f} {esc(i['title'][:70])}: {esc('; '.join(i['why_fail']))}</li>")
    h.append("</ul></details><p><small>Nothing here is guaranteed income. Verify terms on the platform before you start. Never pay a fee to get work.</small></p>")
    return "\n".join(h)

def send_email(html, subject):
    user, pw, to = os.environ.get("SMTP_USER"), os.environ.get("SMTP_PASS"), os.environ.get("REPORT_TO")
    if not (user and pw and to):
        print("email not configured; report.html written only"); return False
    m = MIMEMultipart("alternative"); m["Subject"], m["From"], m["To"] = subject, user, to
    m.attach(MIMEText(html, "html"))
    with smtplib.SMTP_SSL("smtp.gmail.com", 465) as s:
        s.login(user, pw); s.sendmail(user, [to], m.as_string())
    return True

def main():
    items, counts = [], {}
    for fn in SOURCES:
        got = fn(); counts[fn.__name__.replace("src_", "")] = len(got); items += got
    seen = set(); uniq = []
    for i in items:
        key = (i["source"], re.sub(r"\W+", " ", i["title"].lower()).strip())
        if i["id"] in seen or key in seen: continue
        seen.add(i["id"]); seen.add(key); uniq.append(i)
    for i in uniq: certify(i)
    cand = sorted([i for i in uniq if i["tier"] in ("VERIFIED", "MAYBE")], key=lambda i: (i["tier"] != "VERIFIED", -i["expected_value"]))
    ai_check(cand)
    top = sorted([i for i in uniq if i["tier"] in ("VERIFIED", "MAYBE") and (i.get("ai") or {}).get("verdict") == "ok"],
                 key=lambda i: (i["tier"] != "VERIFIED", -i["expected_value"]))[:5]
    draft_proposals(top)
    html = render(uniq, counts)
    open("report.html", "w").write(html)
    json.dump(uniq, open("last_scan.json", "w"), indent=1)
    v = sum(i["tier"] == "VERIFIED" for i in uniq)
    print(f"scanned {len(uniq)} | verified {v} | maybe {sum(i['tier']=='MAYBE' for i in uniq)} | rejected {sum(i['tier']=='REJECTED' for i in uniq)}")
    if "--no-email" not in sys.argv:
        send_email(html, f"Money scan: {v} verified picks")

if __name__ == "__main__": main()
