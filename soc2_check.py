"""SOC 2 Type II fit checker: one re-runnable stage of the outbound pipeline.

Input : CSV with columns  company,domain   (one row per account)
Output: CSV + JSON with, per account:
          status            confirmed | type1_only | in_progress | js_trust_center | not_found | fetch_error
          evidence_url      page where the statement was found
          excerpt           the sentence(s) around "SOC 2 Type II", copied verbatim from that page
          checked_at_utc    when this run looked at the page
          trust_platform    e.g. vanta / drata / safebase / conveyor, if the trust page is hosted on one
          questionnaire_tool_signal   a competing questionnaire/RFP tool linked from the trust page
          pages_tried, pages_fetched, seconds
Usage : python soc2_check.py accounts.csv out/   [--workers 6]

It only reads public pages the company published itself (plus its own trust centre).
It never guesses: if no first-party statement is found, the status says so and a person checks it.
"""
import argparse, csv, json, re, sys, time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from urllib.parse import urljoin, urlparse

import httpx
from lxml import html as lhtml

UA = "Mozilla/5.0 (compatible; soc2-fit-checker/0.1; outbound research prototype)"
PATHS = ["", "/security", "/trust", "/trust-center", "/trustcenter", "/compliance", "/security-compliance",
         "/security-and-compliance", "/legal/security", "/privacy-security", "/data-security", "/soc-2", "/soc2"]
SUBDOMAINS = ["trust", "security"]
BUDGET_S = 75  # stop looking at one company after this many seconds
LINK_HINT = re.compile(r"secur|trust|complian|soc[-_ ]?2|privacy", re.I)

# "SOC 2 Type II", "SOC 2® Type 2", "SOC2 Type-II", "Type II SOC 2"
TYPE2 = re.compile(r"soc\s?2(?:®|\(r\))?[\s,-]*(?:type|typ)\s?[-]?\s?(?:ii|2)\b|type\s?(?:ii|2)\s+soc\s?2", re.I)
TYPE1 = re.compile(r"soc\s?2(?:®)?[\s,-]*type\s?[-]?\s?(?:i|1)\b", re.I)
SOC2_ANY = re.compile(r"soc\s?2", re.I)
PENDING = re.compile(r"in progress|underway|pursuing|working (?:towards|toward|on)|expect(?:ed|s)? to|"
                     r"preparing for|plan(?:s|ning)? to|scheduled|upcoming|currently undergoing", re.I)

TRUST_PLATFORMS = {  # host fragment / page marker -> platform name
    "safebase": "safebase", "trust.page": "vanta", "vanta.com": "vanta", "trustcenter.drata": "drata",
    "drata.com": "drata", "conveyor.com": "conveyor", "secureframe.com": "secureframe", "whistic": "whistic",
    "sprinto": "sprinto", "trustarc": "trustarc", "oneleet": "oneleet", "delve.co": "delve", "hyperproof": "hyperproof",
}
# Tools that already automate questionnaire answers: a buyer using one is an exclusion / low priority.
QUESTIONNAIRE_TOOLS = ["conveyor", "safebase", "loopio", "responsive.io", "rfpio", "hypercomply", "whistic",
                       "vendict", "inventive.ai", "1up.ai", "arphie", "trustcloud"]


def page_text(doc):
    for bad in doc.xpath("//script|//style|//noscript|//svg"):
        bad.getparent().remove(bad)
    t = " ".join(doc.itertext())
    return re.sub(r"\s+", " ", t).strip()


def excerpt(text, m, width=220):
    a, b = max(0, m.start() - width), min(len(text), m.end() + width)
    # widen to sentence boundaries where possible
    s = text.rfind(". ", a - 120, m.start()); a = s + 2 if s != -1 else a
    e = text.find(". ", m.end(), b + 160); b = e + 1 if e != -1 else b
    return text[a:b].strip()


CLAIM = re.compile(r"\b(we|our|has|have|completed|achiev|attest|audit|maintain|compliant|certif|examination|report)", re.I)


def sentence_score(ex):
    """Higher = reads like a statement, not a menu. Used only to pick the best excerpt."""
    words = ex.split()
    caps = sum(w[:1].isupper() for w in words) / max(1, len(words))
    return len(CLAIM.findall(ex)) + ex.count(". ") - (4 if caps > 0.6 else 0)


def sitemap_urls(client, base, limit=400):
    """Security/trust/SOC pages listed in the site's own sitemap (one level of sitemap index)."""
    out, todo = [], [base + "/sitemap.xml", base + "/sitemap_index.xml"]
    for _ in range(6):
        if not todo:
            break
        try:
            r = client.get(todo.pop(0))
        except httpx.HTTPError:
            continue
        if r.status_code != 200:
            continue
        locs = re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", r.text)[:limit]
        for u in locs:
            if u.endswith(".xml") and len(todo) < 6:
                todo.append(u)
            elif re.search(r"soc-?2|security|trust|complian", u, re.I):
                out.append(u)
    return out[:12]


def same_site(url, domain):
    h = (urlparse(url).hostname or "").lower()
    return h == domain or h.endswith("." + domain)


def check(company, domain, client):
    domain = domain.lower().strip().removeprefix("https://").removeprefix("http://").removeprefix("www.").strip("/")
    t0 = time.time()
    rec = dict(company=company, domain=domain, status="not_found", evidence_url="", excerpt="",
               checked_at_utc="", trust_platform="", questionnaire_tool_signal="", soc2_mentions_without_type="",
               pages_tried=0, pages_fetched=0, seconds=0.0, note="")
    base = None
    for b in (f"https://{domain}", f"https://www.{domain}"):
        try:
            r0 = client.get(b)
            if r0.status_code < 400:
                base = f"{urlparse(str(r0.url)).scheme}://{urlparse(str(r0.url)).hostname}"
                break
        except httpx.HTTPError:
            pass
    rec["pages_tried"] += 1
    if base is None:
        rec.update(status="fetch_error", note="homepage blocked or unreachable from this machine: check manually",
                   checked_at_utc=datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"), seconds=round(time.time() - t0, 1))
        return rec
    queue = [f"{base}{p}" for p in PATHS] + [f"https://{s}.{domain}" for s in SUBDOMAINS] + sitemap_urls(client, base)
    seen, best, weak = set(), None, None
    while queue and rec["pages_tried"] < 30 and time.time() - t0 < BUDGET_S:
        url = queue.pop(0)
        if url in seen:
            continue
        seen.add(url); rec["pages_tried"] += 1
        try:
            r = client.get(url)
        except httpx.HTTPError:
            continue
        if r.status_code >= 400 or "html" not in r.headers.get("content-type", ""):
            continue
        final = str(r.url); rec["pages_fetched"] += 1
        raw = r.text
        low = raw.lower()
        for frag, name in TRUST_PLATFORMS.items():
            if frag in (urlparse(final).hostname or "") or (("trust" in final or "security" in final) and frag in low):
                rec["trust_platform"] = rec["trust_platform"] or name
        if "trust" in final or "security" in final:
            tools = [t for t in QUESTIONNAIRE_TOOLS if t in low]
            if tools:
                rec["questionnaire_tool_signal"] = ",".join(sorted(set(tools)))
        try:
            doc = lhtml.fromstring(raw)
        except Exception:
            continue
        # follow security/trust links found on the homepage and on security pages (first party or trust platform)
        if rec["pages_tried"] <= 3 or LINK_HINT.search(final):
            for a in doc.xpath("//a[@href]"):
                href = urljoin(final, a.get("href")); label = (a.text_content() or "") + " " + href
                host = urlparse(href).hostname or ""
                if LINK_HINT.search(label) and (same_site(href, domain) or any(f in host for f in TRUST_PLATFORMS)):
                    queue.append(href.split("#")[0])
        text = page_text(doc)
        ms = list(TYPE2.finditer(text))
        if ms:
            ex = max((excerpt(text, m) for m in ms[:12]), key=sentence_score)
            pending = bool(PENDING.search(ex))
            cand = dict(url=final, excerpt=ex, pending=pending, score=sentence_score(ex) + (3 if same_site(final, domain) else 0))
            if best is None or (best["pending"] and not pending) or (best["pending"] == pending and cand["score"] > best["score"]):
                best = cand
            if not pending and same_site(final, domain) and cand["score"] >= 4:
                break  # a clear first-party statement is the evidence we want
        elif weak is None:
            m1 = TYPE1.search(text) or SOC2_ANY.search(text)
            if m1:
                weak = dict(url=final, excerpt=excerpt(text, m1), type1=bool(TYPE1.search(text)))
    rec["checked_at_utc"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    if best:
        rec.update(evidence_url=best["url"], excerpt=best["excerpt"][:600],
                   status="in_progress" if best["pending"] else "confirmed")
    elif weak:
        rec.update(evidence_url=weak["url"], excerpt=weak["excerpt"], soc2_mentions_without_type="yes",
                   status="type1_only" if weak["type1"] else "not_found",
                   note="mentions SOC 2 without saying Type II: check manually")
    elif rec["trust_platform"]:
        rec.update(status="js_trust_center", note="trust centre renders in JavaScript: open it and check manually")
    elif rec["pages_fetched"] == 0:
        rec.update(status="fetch_error", note="site blocked or unreachable from this machine")
    if rec["evidence_url"] and not (same_site(rec["evidence_url"], domain) or rec["trust_platform"]):
        rec["note"] = (rec["note"] + "; " if rec["note"] else "") + "evidence is off-domain: verify it is the company's own statement"
    if rec["trust_platform"] in ("safebase", "vanta", "drata", "conveyor", "whistic", "secureframe"):
        rec["note"] = (rec["note"] + "; " if rec["note"] else "") + \
            f"trust centre on {rec['trust_platform']}: that vendor sells questionnaire automation, so they may already have it (unknown)"
    rec["seconds"] = round(time.time() - t0, 1)
    return rec


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("accounts"); ap.add_argument("outdir"); ap.add_argument("--workers", type=int, default=6)
    a = ap.parse_args()
    rows = list(csv.DictReader(open(a.accounts, newline="", encoding="utf-8")))
    seen, uniq = set(), []
    for r in rows:  # quality check: drop duplicate domains
        d = r["domain"].lower().strip()
        if d and d not in seen:
            seen.add(d); uniq.append(r)
    t0 = time.time()
    with httpx.Client(headers={"User-Agent": UA}, follow_redirects=True, timeout=httpx.Timeout(12, connect=6)) as client, \
            ThreadPoolExecutor(a.workers) as ex:
        out = list(ex.map(lambda r: check(r["company"], r["domain"], client), uniq))
    import os; os.makedirs(a.outdir, exist_ok=True)
    with open(os.path.join(a.outdir, "soc2_results.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(out[0])); w.writeheader(); w.writerows(out)
    json.dump(out, open(os.path.join(a.outdir, "soc2_results.json"), "w"), indent=1, ensure_ascii=False)
    from collections import Counter
    c = Counter(r["status"] for r in out)
    summary = dict(accounts_in=len(rows), duplicates_dropped=len(rows) - len(uniq), by_status=dict(c),
                   http_requests=sum(r["pages_tried"] for r in out), wall_seconds=round(time.time() - t0, 1))
    json.dump(summary, open(os.path.join(a.outdir, "run_summary.json"), "w"), indent=1)
    print(json.dumps(summary, indent=1))


if __name__ == "__main__":
    sys.exit(main())
