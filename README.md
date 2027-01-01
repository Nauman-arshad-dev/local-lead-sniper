# Local Lead Sniper + Live Website Audit — AI agent skill for local-business prospecting

**Find real local businesses that need a better website, prove it with their own site, and send a pitch
that quotes the exact flaw.** Local Lead Sniper is an open-standard agent skill (Claude Code, Cursor, Codex
CLI, Gemini CLI). Tell your agent "find dentists in Dubai who need a new website". It searches for 10-15
real, active businesses, audits each live website, scores every lead 🔥 Hot / 🌤️ Warm / ⏭️ Skip, and writes
a personalised email and WhatsApp message for the top leads, in English, Arabic or both.

**Every claim is checked.** A deterministic Python auditor fetches the real sites and records literal
evidence ("footer says © 2019", "server took 2.1 seconds", "no tel: link"). Before you see a pitch, the
pitch guard deletes any sentence that claims a flaw the audit didn't find, quotes a wrong number, promises
"#1 on Google", invents familiarity, or names another business.

**Zero dependencies, no API keys.** Pure Python 3.10+ standard library. No PageSpeed, no paid SEO APIs, no
scraping service. Requests go only to the businesses' own public websites.

> The scores are this tool's own estimates of how much a business needs help, from what its homepage
> shows. Timings are measured from your machine. No tool guarantees a reply.

---

## What it checks on every live website

| Area | Checks (with the literal evidence recorded) |
|---|---|
| 🔒 **Security** | No HTTPS ("Not secure" label), invalid or expired certificate, certificate expiring within 21 days, http:// not redirecting to https://, insecure files on a secure page |
| 🕰️ **Freshness** | Copyright year 2+ years old (read from the page text, Arabic-Indic digits included), `Last-Modified` years ago, jQuery < 3, Flash, framesets, `<font>`/`<center>`/`<marquee>` |
| 📱 **Mobile** | No viewport tag, viewport forced to a desktop width, fixed-width layout (≥ 900px) with no `@media` rules in any stylesheet |
| ⚡ **Speed** | Server response time (TTFB), page weight (HTML + CSS + HEAD-sized images/scripts, a lower bound), images over 500 KB, no lazy loading |
| 📞 **Conversion** | No tap-to-call link, no WhatsApp button (major in WhatsApp-first markets: Gulf, MENA, South Asia, LatAm...), no online booking for appointment niches (60+ widgets detected: Calendly, Fresha, Practo, Mindbody, Vezeeta, Okadoc...), no quote/contact form for trades |
| 📍 **Local SEO** | No `LocalBusiness` schema (JSON-LD or microdata, 60 subtypes), title/H1 missing the city (Arabic city names understood), no meta description, no H1, no Google Maps link, listing phone not on the site |
| 🚦 **Status** | No website, site down, parked or for-sale domain, "coming soon" placeholder |

It also follows up to 2 contact/booking pages (so a WhatsApp button on `/contact` counts), honours
robots.txt, waits between requests, refuses private/local network hosts, and notes any page text addressed to
AI assistants instead of obeying it (page content is always treated as data).

## Scoring

| Tier | Rule |
|---|---|
| 🔥 **Hot** | Active business and (any critical flaw or 2+ major flaws). No website / site down / placeholder count as a full rebuild. Capped at Warm when the business's activity can't be confirmed. |
| 🌤️ **Warm** | Active business and 1 major flaw, or 3+ minor flaws |
| ⏭️ **Skip** | Closed, inactive (old reviews + dead site), parked domain, chain/franchise, robots.txt blocked, or the site is already strong |

Activity comes from the listing: status, newest review date, review count. The opportunity score (0-100)
ranks leads within a tier.

## The pitch guard (English + Arabic)

A sentence is a *claim* when it names a website topic (security, copyright, mobile, speed, WhatsApp,
booking, Google/SEO...) together with a problem word ("no", "still", "slow", "لا", "بدون", "قديم"...) or a
measurement. Every claim must match a finding for **that** lead, and every year and measurement must match
the evidence (years exactly, measurements within 15%, Arabic-Indic digits normalised). Hype, invented
familiarity and other businesses' names are removed outright. Opt-out lines and your postal address are
appended when missing. Everything removed is listed with the reason.

```
- "Your site takes 6 seconds to load on my phone."      → quotes "6 seconds", which does not match the audit
- "Your website is not mobile-friendly either."          → claims a mobile problem the audit did not find
- "We guarantee you'll be #1 on Google within a month."  → guarantee or hype claim
- "Bright Dental Studio already has all of this."        → mentions another business
- "والموقع بطيء جداً ويستغرق ٨ ثوانٍ للتحميل."               → quotes "8 ثوان", which does not match the audit
```

## Quick start

```bash
git clone https://github.com/Nauman-arshad-dev/local-lead-sniper.git
cd local-lead-sniper
python audit_runner.py demo            # the whole pipeline offline, on fictional sample clinics
```

Open `output/demo/Leads-Dentists-Dubai.md` and `output/demo/pitches/`. A copy of the table is in
[`examples/sample_output.md`](examples/sample_output.md).

Then ask your agent: *"Use the local-lead-sniper skill: find gyms in Riyadh that need a better website,
pitches in English and Arabic. I'm Sara from Northlight Studio, offering a free 2-minute video audit."*

### Commands (what the agent runs)

```bash
python audit_runner.py --rules discovery            # how to find leads (and the manual fallback)
python audit_runner.py check-leads --leads work/leads.json --out work/leads.json
python audit_runner.py audit --leads work/leads.json --out work/audit.json
python audit_runner.py --rules pitch                # pitch writing + evidence rules
python audit_runner.py finalize --audit work/audit.json --pitches work/pitches.json --lang both --out-dir output
python audit_runner.py --schema leads|pitches|audit # JSON shapes
python audit_runner.py --template leads             # CSV for pasting Google Maps listings by hand
python audit_runner.py --rules compliance           # CAN-SPAM / GDPR / UAE-KSA outreach basics
python audit_runner.py --help
```

**No search tool?** Run `--template leads`, paste 10-15 Google Maps listings into the CSV, then
`check-leads --leads leads.csv --niche "plumbers" --city "Austin"`. The rest is identical.

### Output

| File | What it is |
|---|---|
| `Leads-<Niche>-<City>.md` | Ranked table: tier, score, biggest flaw with evidence, contact, pitch link; then every finding with its fix |
| `Leads-<Niche>-<City>.csv` | CRM / Google Sheets import (UTF-8 BOM, so Excel shows Arabic correctly) |
| `pitches/<Business>.md` | Email + WhatsApp per language (RTL for Arabic), checked claims, removed sentences, a pre-filled wa.me link |
| `Audit-Evidence.json` | Every finding and metric per lead |
| `Pitch-Report.json` | Every removed sentence and every item needing review |

## Responsible outreach

The skill never sends anything: you send each message yourself. It uses only contact details businesses
publish, adds opt-out lines, and `--rules compliance` summarises CAN-SPAM, GDPR/PECR and UAE/KSA basics
(general information, not legal advice). Don't bulk-message on WhatsApp; it breaks WhatsApp's terms.

## Project structure

```
local-lead-sniper/
├── SKILL.md                # Agent instructions (Agensi / open agent-skill format)
├── audit_runner.py         # CLI: check-leads, audit, finalize, demo, --rules, --schema, --template
├── fetch.py                # Polite fetcher: robots.txt, per-host delay, timeouts, size caps, host guard, TLS probe
├── checks.py               # HTML parser + every check → {id, category, severity, title, evidence, fix}
├── score.py                # Hot / Warm / Skip, activity detection, opportunity score, ranking
├── pitch_guard.py          # Sentence-level claim verification (EN + AR), opt-out lines, review items
├── render.py               # Markdown table, CSV, pitch files, reports
├── rules.py                # Region data (cities, WhatsApp-first markets, booking niches), rules, schemas
├── examples/               # Sample leads, sample pitches (with planted errors), sample output
└── tests/                  # 87 offline unit tests + saved HTML fixtures
```

## Tests

```bash
python -m unittest discover -s tests
```

Fully offline: the fetcher's transport and TLS probe are injected, and the sites are saved HTML fixtures
(an old http-only clinic, a modern site, an Arabic clinic, a parked domain, a "coming soon" page).

## FAQ

**Does it need Google PageSpeed or any API key?** No. Speed is measured with plain HTTP (server response
time, page weight, image sizes) from your machine, so no data goes to a third party.

**Why does it say "at least 3.0 MB"?** Only the homepage, its own stylesheets and up to `--max-assets`
images/scripts are measured, so the real page is the same size or heavier.

**Will it invent flaws?** No. Checks that can't be decided report nothing (e.g. a copyright year written by
JavaScript, or a layout whose stylesheets couldn't be read), and the pitch guard removes any claim that
isn't in the audit.

**Which languages?** English and Arabic pitches; the checks understand Arabic pages, Arabic city names,
Arabic booking links and Arabic-Indic digits.

## More Agensi Skills by Nauman

All five skills are on GitHub and built for [Agensi.io](https://www.agensi.io).

| Skill | What it does |
|---|---|
| [**Resume Automator**](https://github.com/Nauman-arshad-dev/resume-automator) | Deterministic ATS resume tailoring, JD keyword gap analysis, and anti-hallucination verification (`SKILL.md` + Python CLI). |
| [**Local Business Lead Sniper**](https://github.com/Nauman-arshad-dev/local-lead-sniper) | Live local business website auditor, Hot/Warm/Skip lead scorer, and verified English/Arabic Email & WhatsApp pitch generator (zero API keys). |
| [**Competitor Intel Sniper**](https://github.com/Nauman-arshad-dev/competitor-intel-sniper) | Live competitor pricing matrix, positioning diff, sales battlecards, and interactive dark/light EN/AR HTML dashboard (zero API keys). |
| [**SEO Decay Sniper**](https://github.com/Nauman-arshad-dev/seo-decay-sniper) | Content decay and technical SEO audit, top 3 moves, verified rewrite briefs, and interactive EN/AR HTML dashboard (zero API keys). |
| [**E-Commerce CRO Sniper**](https://github.com/Nauman-arshad-dev/ecommerce-cro-sniper) | Product page conversion audit, top 3 moves, store vs. competitor comparison, and verified EN/AR product copy (zero API keys). |

## License

[MIT](LICENSE): free for personal and commercial use.

---

*Keywords: local lead generation, website audit tool, cold outreach generator, web design leads, SEO
prospecting, agency lead finder, Google Maps leads, WhatsApp outreach, Arabic cold email, Dubai leads,
Riyadh leads, AI agent skill, Claude Code skill, Agensi skill.*
