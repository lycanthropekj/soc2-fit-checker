# SOC 2 Type II fit checker

One stage of an outbound research pipeline, built so it can be re-run on any list of companies:
**qualification / fit verification**. Given company domains, it finds the company's own public statement
of a SOC 2 Type II report and records the evidence: the page URL, a verbatim excerpt and the time it was checked.
It also flags trust centres hosted on platforms that sell their own questionnaire automation.

This is the pass/fail gate for the pilot's baseline criterion ("a public statement by the company itself confirming
that it has a SOC 2 Type II report"). It runs before anyone spends money on contacts or writes copy.

## Files in this repo

| Path | What it is |
|---|---|
| `soc2_check.py` | the checker (this stage) |
| `test_soc2_check.py` | fixture tests for the verdict rules |
| `data/candidates_round1.csv` | the 37 candidate companies used in the pilot run |
| `out/pilot_run_2026-12-08/` | the measured output of that run (results + run summary) |
| `build_accounts.py` | builds `deliverables/target_accounts.csv` from the checked research and applies the A/B/C scoring |
| `deliverables/` | the 16 target accounts and 5 contacts (also shared as a Google Sheet) |

## How to run

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python soc2_check.py data/candidates_round1.csv out/my_run --workers 10
.venv/bin/python test_soc2_check.py          # fixture tests for the verdict rules
```

Python 3.10+. No API keys, and nothing to pay for.

## Input

CSV with at least `company,domain`. Extra columns (segment, discovery source) are allowed and ignored.
Duplicate domains are dropped before the run (counted in `run_summary.json`).

## Output (`out/<run>/`)

| File | Contents |
|---|---|
| `soc2_results.csv` / `.json` | one row per company: `status`, `evidence_url`, `excerpt`, `checked_at_utc`, `trust_platform`, `questionnaire_tool_signal`, `note`, `pages_tried`, `pages_fetched`, `seconds` |
| `run_summary.json` | input count, duplicates dropped, count by status, total HTTP requests, wall-clock time |

`status` values:

| Status | Meaning | What happens next |
|---|---|---|
| `confirmed` | first-party page states SOC 2 Type II, with no "in progress" wording around it | passes the gate; a person spot-checks the excerpt |
| `in_progress` | Type II mentioned with "working towards / underway / expected" wording | excluded for now; re-check in 90 days |
| `type1_only` | only SOC 2 Type I found | excluded |
| `js_trust_center` | trust centre found, but it renders in JavaScript so the text can't be read | manual check (open the page) |
| `fetch_error` | site blocks automated requests or is unreachable | manual check |
| `not_found` | no statement on the pages checked | manual check of one search query, else excluded |

## How it searches (per company, max 30 pages or 75 seconds)

1. The homepage (bare domain, then `www.`).
2. Common paths: `/security`, `/trust`, `/trust-center`, `/compliance`, `/soc-2`, … and the `trust.` / `security.` subdomains.
3. Security/trust/SOC pages listed in the site's own `sitemap.xml`.
4. Links whose text or URL mentions security, trust, compliance or SOC 2, on the company's domain or a known trust-centre host.

It stops at the first clear first-party statement.

## Quality checks built in

- **Type II only.** The regex accepts "SOC 2 Type II / Type 2 / Type-II / SOC2 Type2 / Type II SOC 2" and rejects Type I, SOC 1 and plain "SOC 2 compliant". All covered by fixture tests.
- **Pending language.** "working towards", "underway", "expect to" and similar near the match → `in_progress`, not `confirmed`.
- **Statement, not menu.** When a page mentions Type II several times, it keeps the excerpt that reads like a claim ("we completed…") over navigation text.
- **First-party preferred.** Evidence on the company's own domain wins. Off-domain evidence is flagged in `note`.
- **Verbatim and dated.** The excerpt is copied from the page text, never generated. Every row records when it was checked.
- **No silent failures.** Blocked sites are `fetch_error`, not `not_found`, so "we couldn't look" is never reported as "they don't have it".

## Manual steps

- Spot-check every `confirmed` excerpt by opening the URL. In the pilot sample that took about 20 seconds per company.
- Open `js_trust_center` and `fetch_error` rows in a browser and fill in the evidence by hand.
- Headcount, HQ, prioritisation facts and contacts come from later stages (see the workflow in the main write-up).

## Limitations

- Some sites (e.g. behind Cloudflare bot protection) answer 403 to any script. In the pilot run, 11 of 37 did. They go to manual review; a headless browser would recover most of them, at more cost and time.
- JavaScript-rendered trust centres (SafeBase, Vanta and similar) can't be read without a browser.
- A public statement is a claim, not the report. The report itself is usually behind an NDA.
- It checks the company's own pages only. It does not search the web for press coverage.

## Measured cost (pilot run, 8 Dec 2026)

| | Measured |
|---|---|
| Companies | 37 |
| HTTP requests | 455 |
| Wall-clock | 121 s with 10 workers (≈3.3 s per company) |
| Paid APIs | none |
| Result | 15 confirmed, 2 JavaScript trust centres, 11 blocked, 9 not found |

At that rate, 1,000 companies is roughly 12,000 requests and about 55 minutes on one small server.
The marginal cost is effectively zero; the real cost is the manual review of blocked and unclear rows (see the cost table in the write-up).
