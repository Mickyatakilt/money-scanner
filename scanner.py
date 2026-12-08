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
            if d.get("token") not in ("USDC", "USDT", "USDG"):  # only stablecoins = real dollars
                continue
            amt = d.get("rewardAmount") or d.get("maxRewardAsk") or 0
            subs = (d.get("_count") or {}).get("Submission", 0)
            out.append(dict(
                source="Superteam Earn", id=d["id"], title=d["title"], pay=float(amt),
                kind="bounty/contest" if t == "bounty" else "freelance project",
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

SOURCES = [src_superteam, src_freelancer]  # src_github_bounties disabled: label is unverified, spam repo fills results

# ---------- CERTIFICATION (strict, deterministic) ----------
SCAM_TERMS = [r"pay (a )?(fee|deposit)", r"registration fee", r"send (me )?(gift ?card|crypto)", r"whatsapp", r"telegram me",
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

DOABLE = re.compile(r"\b(writ\w*|article|blog|copy\w*|content|translat\w*|transcri\w*|data entry|research|summar\w*|proofread\w*|edit\w*|seo|"
  r"social media|thread|script|captions?|newsletter|email (copy|sequence)|spreadsheet|excel|google sheets?|scrap\w*|automat\w*|"
  r"python|javascript|react|website|landing page|chatbot|bot|api|plugin|wordpress|shopify|logo|banner|thumbnail|"
  r"presentation|slides|powerpoint|resume|cv|product descriptions?|listing|virtual assistant|prompt|ai)\b", re.I)
PHYSICAL = re.compile(r"\b(dress|sewing|fashion|music(ian)?|oud|singer|dj|keynote|speaker|speech|on.?site|in.?person|physical|"
  r"print(ed|ing)?|resin|furniture|construction|architect\w*|barndominium|structural|blueprint|cad|solidworks|autocad|revit|"
  r"3d print\w*|photograph\w*|videograph\w*|filming|delivery|driver|mechanic\w*|plumb\w*|electrician|cleaning|"
  r"data ?center layout|engineer(ing)? review|floor ?plan|interior)\b", re.I)

def laptop_ok(it):
    if it["source"] == "Superteam Earn": return True, ""   # all digital
    txt = it["title"] + " " + (it.get("description") or "")
    if PHYSICAL.search(it["title"]) or len(PHYSICAL.findall(txt)) >= 2: return False, "needs physical/in-person/special-license work"
    if not DOABLE.search(txt): return False, "not clearly a laptop + AI task"
    return True, ""

def certify(it):
    why_fail, notes = [], []
    if it["pay"] < MIN_PAY: why_fail.append(f"pay ${it['pay']:.0f} is under the ${MIN_PAY:.0f} minimum")
    if not it.get("platform_terms"): why_fail.append("no written payout amount")
    if it.get("paid_upfront"): why_fail.append("asks for upfront payment")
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

# ---------- AI SECOND CHECK (optional, free Gemini tier) ----------
def ai_check(items):
    key = os.environ.get("GEMINI_API_KEY")
    if not key or not items: return
    model = os.environ.get("GEMINI_MODEL", "gemini-3.6-flash")
    for it in items:
        prompt = ("You are a strict scam/fit checker. A person at a laptop wants quick paid online jobs of $10+ "
                  "with written payout terms and no upfront cost. Judge this listing. Reply JSON only: "
                  '{"verdict":"ok|risky|scam","laptop_ai_doable":true|false,"minutes_to_finish":int,"reason":"<=25 words"}. laptop_ai_doable = a person at a laptop with AI tools can fully finish it with no physical work, license, or special degree.\n'
                  + json.dumps({k: it.get(k) for k in ("title", "source", "pay", "kind", "pay_note", "description", "competition")}))
        body = json.dumps({"contents": [{"parts": [{"text": prompt}]}],
                           "generationConfig": {"responseMimeType": "application/json"}}).encode()
        txt = None
        for attempt in range(4):   # Google sometimes answers 503 (busy): wait and retry
            try:
                req = urllib.request.Request(
                    f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={key}",
                    data=body, headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=40) as r:
                    txt = json.loads(r.read())["candidates"][0]["content"]["parts"][0]["text"]
                break
            except Exception as e:
                err = str(e)[:80]
                time.sleep(10 * (attempt + 1))
        if txt is None:
            it["ai"] = {"verdict": "unchecked", "reason": f"AI check failed: {err}"}
            if it["tier"] == "VERIFIED": it["tier"] = "MAYBE"   # never VERIFIED without the second check
            continue
        try:
            it["ai"] = json.loads(txt)
            if it["ai"].get("laptop_ai_doable") is False: it["tier"] = "REJECTED"; it["why_fail"].append("AI check: not doable from a laptop")
            elif it["ai"].get("verdict") == "scam": it["tier"] = "REJECTED"; it["why_fail"].append("AI check: scam - " + it["ai"].get("reason", ""))
            elif it["ai"].get("verdict") == "risky" and it["tier"] == "VERIFIED": it["tier"] = "MAYBE"
            elif it["ai"].get("verdict") == "ok" and it["tier"] == "MAYBE" and it["win_chance"] >= 0.05 and it["source"] == "Freelancer.com": it["tier"] = "VERIFIED"
        except Exception as e:
            it["ai"] = {"verdict": "unchecked", "reason": f"bad AI reply: {e}"[:80]}
            if it["tier"] == "VERIFIED": it["tier"] = "MAYBE"
        time.sleep(5)  # stay under free-tier rate limit

# ---------- REPORT ----------
def esc(s): return (str(s) or "").replace("&", "&amp;").replace("<", "&lt;")

def render(items, counts):
    good = [i for i in items if i["tier"] in ("VERIFIED", "MAYBE")]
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
                 "</small></div>")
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
    ai_check([i for i in uniq if i["tier"] in ("VERIFIED", "MAYBE")][:12])
    html = render(uniq, counts)
    open("report.html", "w").write(html)
    json.dump(uniq, open("last_scan.json", "w"), indent=1)
    v = sum(i["tier"] == "VERIFIED" for i in uniq)
    print(f"scanned {len(uniq)} | verified {v} | maybe {sum(i['tier']=='MAYBE' for i in uniq)} | rejected {sum(i['tier']=='REJECTED' for i in uniq)}")
    if "--no-email" not in sys.argv:
        send_email(html, f"Money scan: {v} verified picks")

if __name__ == "__main__": main()
