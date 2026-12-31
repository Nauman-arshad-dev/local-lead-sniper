r"""
Local Lead Sniper: agent entry point. Standard library only, no API keys.

The host agent (Claude Code, Cursor, Codex CLI, Gemini CLI...) finds the businesses with its own search
tool and writes the pitches with its own reasoning (see SKILL.md). This runner does everything that must
be factual and repeatable:

    check-leads   validate / normalise a lead list (JSON from the agent, or CSV pasted by the user)
    audit         fetch each live website politely and run the checks (checks.py), then score (score.py)
    finalize      verify every pitch against the audit (pitch_guard.py) and write the outreach bundle
    demo          the whole pipeline offline, on the bundled sample sites

Usage:
    python audit_runner.py check-leads --leads leads.csv --niche "dentists" --city "Dubai" --out work/leads.json
    python audit_runner.py audit --leads work/leads.json --out work/audit.json
    python audit_runner.py finalize --audit work/audit.json --pitches work/pitches.json --lang both --out-dir output
    python audit_runner.py demo --out-dir output/demo
    python audit_runner.py --rules discovery|audit|pitch|compliance
    python audit_runner.py --schema leads|pitches|audit
    python audit_runner.py --template leads

Exit codes: 0 done; 2 invalid input; 3 done but items need review (--strict-exit only).
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import re
import sys
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path

import checks
import fetch
import pitch_guard
import render
import rules
import score

VERSION = "1.0.0"
EXIT_OK, EXIT_INPUT, EXIT_REVIEW = 0, 2, 3
MAX_LEADS = 25
MAX_INPUT_BYTES = 2 * 1024 * 1024
HERE = Path(__file__).resolve().parent

EXTRA_PAGE_WORDS = re.compile(r"contact|book|appointment|reserv|schedule|quote|اتصل|تواصل|حجز|موعد", re.I)


class InputError(Exception):
    pass


# --------------------------------------------------------------------------------------------------------
# Leads: load, validate, normalise
# --------------------------------------------------------------------------------------------------------

def _read(path: str) -> str:
    p = Path(path)
    if not p.is_file():
        raise InputError(f"file not found: {path}")
    if p.stat().st_size > MAX_INPUT_BYTES:
        raise InputError(f"{path} is larger than {MAX_INPUT_BYTES // 1024} KB")
    return p.read_text(encoding="utf-8-sig")


def _read_json(path: str) -> dict:
    try:
        data = json.loads(_read(path))
    except json.JSONDecodeError as exc:
        raise InputError(f"{path} is not valid JSON: {exc}") from None
    if not isinstance(data, dict):
        raise InputError(f"{path} must contain a JSON object")
    return data


def load_leads(path: str, niche: str = "", city: str = "", country: str = "") -> tuple[dict, list[str]]:
    """Read a leads JSON or CSV file. Returns (normalised document, warnings)."""
    if path.lower().endswith((".csv", ".tsv", ".txt")):
        text = _read(path)
        dialect = "excel-tab" if path.lower().endswith(".tsv") or "\t" in text.splitlines()[0] else "excel"
        rows = list(csv.DictReader(io.StringIO(text), dialect=dialect))
        doc = {"query": {}, "leads": [{(k or "").strip().lower(): (v or "").strip() for k, v in r.items()}
                                      for r in rows]}
    else:
        doc = _read_json(path)
    query = dict(doc.get("query") or {})
    if niche:
        query["niche"] = niche
    if city:
        query["city"] = city
    if country:
        query["country"] = country
    if not query.get("niche") or not query.get("city"):
        raise InputError("the niche and city are required (in the file's \"query\" or with --niche / --city)")
    raw = doc.get("leads")
    if not isinstance(raw, list) or not raw:
        raise InputError("no leads found (expected a \"leads\" list, or CSV rows under the template header)")
    return normalise_leads(query, raw)


def _slug_id(name: str, used: set[str], index: int) -> str:
    base = render.slugify(name, "").lower() or f"lead-{index:02d}"
    lid, n = base, 2
    while lid in used:
        lid, n = f"{base}-{n}", n + 1
    used.add(lid)
    return lid


def normalise_leads(query: dict, raw: list) -> tuple[dict, list[str]]:
    warnings, leads, used = [], [], set()
    seen_domains, seen_phones = {}, {}
    for i, item in enumerate(raw, 1):
        if not isinstance(item, dict):
            warnings.append(f"lead #{i} is not an object; skipped")
            continue
        lead = {k: item.get(k, "") for k in rules.LEAD_FIELDS}
        lead["name"] = " ".join(str(lead["name"] or "").split())
        if not lead["name"]:
            warnings.append(f"lead #{i} has no name; skipped")
            continue
        site = str(lead["website"] or "").strip()
        if site and not fetch.normalize_url(site):
            warnings.append(f"{lead['name']}: website '{site}' is not a web address; treated as no website")
            site = ""
        lead["website"] = fetch.normalize_url(site) if site else ""
        if lead["website"] and re.search(r"(facebook|instagram|linktr\.ee|wa\.me|google\.|yelp\.|tripadvisor)\.",
                                         lead["website"]):
            lead["notes"] = (str(lead["notes"] or "") + " Website field was a social/directory page: "
                             + lead["website"]).strip()
            warnings.append(f"{lead['name']}: '{lead['website']}' is a social or directory page, not their "
                            "own site; treated as no website")
            lead["website"] = ""
        for key in ("phone", "whatsapp", "email", "address", "source_url", "status", "notes",
                    "last_review_date"):
            lead[key] = str(lead[key] or "").strip()
        for key, cast in (("rating", float), ("review_count", int)):
            v = str(lead[key] or "").replace(",", "").strip()
            try:
                lead[key] = cast(float(v)) if v else None
            except ValueError:
                warnings.append(f"{lead['name']}: {key} '{lead[key]}' is not a number; ignored")
                lead[key] = None
        lead["is_chain"] = str(item.get("is_chain", "")).strip().lower() in ("true", "1", "yes", "y")
        if not lead["website"] and not lead["phone"]:
            warnings.append(f"{lead['name']}: no website and no phone, so it cannot be audited or contacted; "
                            "skipped")
            continue
        dom = fetch.registrable_host(lead["website"]) if lead["website"] else ""
        digits = re.sub(r"\D", "", lead["phone"])[-8:]
        if dom and dom in seen_domains:
            warnings.append(f"{lead['name']}: same website as {seen_domains[dom]}; skipped as a duplicate")
            continue
        if len(digits) >= 7 and digits in seen_phones:
            warnings.append(f"{lead['name']}: same phone as {seen_phones[digits]}; skipped as a duplicate")
            continue
        if dom:
            seen_domains[dom] = lead["name"]
        if len(digits) >= 7:
            seen_phones[digits] = lead["name"]
        lead["id"] = _slug_id(lead["name"], used, i)
        leads.append(lead)
    if len(leads) > MAX_LEADS:
        warnings.append(f"{len(leads)} leads given; only the first {MAX_LEADS} are kept")
        leads = leads[:MAX_LEADS]
    if not leads:
        raise InputError("no usable leads after validation: " + "; ".join(warnings))
    if len(leads) < 10:
        warnings.append(f"only {len(leads)} usable leads; 10-15 give a better shortlist")
    ctx = rules.region_context(query.get("niche", ""), query.get("city", ""), query.get("country", ""))
    query = {"niche": ctx["niche"], "city": ctx["city"], "country": ctx["country"]}
    return {"query": query, "leads": leads}, warnings


# --------------------------------------------------------------------------------------------------------
# Audit
# --------------------------------------------------------------------------------------------------------

def _same_site(url: str, home: str) -> bool:
    return fetch.registrable_host(url) == fetch.registrable_host(home)


def collect_site(lead: dict, fetcher: fetch.Fetcher, tls_probe=fetch.tls_probe, max_assets: int = 10,
                 now: datetime | None = None) -> checks.SiteSnapshot:
    """Fetch what the checks need for one lead (homepage, http probe, TLS, 2 extra pages, CSS, assets)."""
    url = lead.get("website") or ""
    snap = checks.SiteSnapshot(input_url=url)
    if not url:
        snap.no_website = True
        return snap
    if not fetcher.allowed(url):
        snap.robots_blocked = True
        return snap
    home = fetcher.get(url)
    if not home.ok and url.startswith("https://") and not home.error.startswith(("robots", "blocked")):
        alt = fetcher.get("http://" + url[len("https://"):])       # some small-business sites are http-only
        if alt.ok:
            home = alt
    if home.error.startswith("robots"):
        snap.robots_blocked = True
        return snap
    snap.home = home
    final = home.final_url or home.url
    host = fetch.host_of(final) or fetch.host_of(url)
    try:
        snap.tls = tls_probe(host, now=now) if host else None
    except Exception as exc:  # noqa: BLE001
        snap.tls = {"https": None, "valid": None, "error": f"probe failed: {exc}"}
    if not home.ok:
        return snap
    if final.startswith("https://"):
        parts = urllib.parse.urlsplit(final)
        snap.http_probe = fetcher.get(f"http://{parts.netloc}/", max_bytes=64 * 1024)
    page = checks.parse_html(home.text())

    # contact / booking pages on the same site (at most 2)
    extra = []
    for link in page.links:
        href = link["href"]
        if not href or href.startswith(("#", "tel:", "mailto:", "javascript:", "whatsapp:")):
            continue
        absu = urllib.parse.urljoin(final, href).split("#")[0]
        if absu.rstrip("/") == final.rstrip("/") or not _same_site(absu, final) or absu in extra:
            continue
        if EXTRA_PAGE_WORDS.search(href + " " + link["text"]):
            extra.append(absu)
        if len(extra) >= 2:
            break
    for u in extra:
        r = fetcher.get(u, max_bytes=1024 * 1024)
        if r.ok and "html" in (r.content_type or "text/html"):
            snap.extra_pages.append(r)

    # same-site stylesheets (at most 3) — needed to tell a responsive layout from a fixed one
    css = [urllib.parse.urljoin(final, h) for h in page.stylesheets]
    same = [c for c in dict.fromkeys(css) if _same_site(c, final)]
    snap.stylesheet_links = len(same)
    for c in same[:3]:
        snap.stylesheets.append(fetcher.get(c, max_bytes=1024 * 1024))

    # images and scripts: HEAD for their size
    candidates = []
    for img in page.images:
        if img["src"] and not img["src"].startswith("data:"):
            candidates.append((urllib.parse.urljoin(final, img["src"]), "image"))
    for s in page.scripts:
        candidates.append((urllib.parse.urljoin(final, s), "script"))
    candidates = list(dict.fromkeys(c for c in candidates if c[0].startswith(("http://", "https://"))))
    snap.assets_found = len(candidates) + len(same)
    for u, kind in candidates[:max_assets]:
        r = fetcher.head(u)
        size = None
        if r.ok:
            try:
                size = int(r.headers.get("content-length", "")) or None
            except ValueError:
                size = None
        snap.assets.append({"url": u, "kind": kind, "bytes": size})
    return snap


def audit_leads(doc: dict, fetcher: fetch.Fetcher, tls_probe=fetch.tls_probe, max_assets: int = 10,
                now: datetime | None = None, progress=None) -> dict:
    now = now or datetime.now(timezone.utc)
    q = doc["query"]
    ctx = rules.region_context(q.get("niche", ""), q.get("city", ""), q.get("country", ""))
    out_leads = []
    for i, lead in enumerate(doc["leads"], 1):
        if progress:
            progress(f"[{i}/{len(doc['leads'])}] {lead['name']} {lead.get('website') or '(no website)'}")
        snap = collect_site(lead, fetcher, tls_probe, max_assets, now)
        audit = checks.run_checks(snap, lead, ctx, now)
        entry = dict(lead)
        entry["audit"] = audit
        entry["score"] = score.score_lead(lead, audit, now)
        out_leads.append(entry)
    return {
        "version": VERSION,
        "generated_at": now.isoformat(timespec="seconds"),
        "query": {k: ctx[k] for k in ("niche", "city", "country", "whatsapp_first", "booking_niche",
                                      "suggested_lang")},
        "requests": fetcher.requests,
        "leads": score.rank(out_leads),
    }


def audit_summary(audit_doc: dict) -> dict:
    """What the agent needs to write pitches: ids, tiers and evidence only."""
    return {
        "query": audit_doc["query"],
        "leads": [{
            "id": l["id"], "name": l["name"], "tier": l["score"]["tier"],
            "opportunity": l["score"]["opportunity"], "activity": l["score"]["activity"],
            "reasons": l["score"]["reasons"][:2],
            "findings": [{"id": f["id"], "severity": f["severity"], "evidence": f["evidence"]}
                         for f in l["audit"]["findings"]],
            "notes": l["audit"]["notes"],
        } for l in audit_doc["leads"]],
    }


# --------------------------------------------------------------------------------------------------------
# Finalize
# --------------------------------------------------------------------------------------------------------

def resolve_langs(lang: str, pitches_doc: dict | None, audit_doc: dict) -> list[str]:
    choice = (lang or (pitches_doc or {}).get("lang") or audit_doc.get("query", {}).get("suggested_lang")
              or "en").lower()
    if choice not in ("en", "ar", "both"):
        raise InputError(f"--lang must be en, ar or both (got '{choice}')")
    return ["en", "ar"] if choice == "both" else [choice]


def finalize(audit_doc: dict, pitches_doc: dict | None, out_dir: Path, lang: str = "") -> dict:
    report = None
    if pitches_doc is not None:
        if not isinstance(pitches_doc.get("pitches"), list):
            raise InputError("pitches.json needs a \"pitches\" list (python audit_runner.py --schema pitches)")
        langs = resolve_langs(lang, pitches_doc, audit_doc)
        report = pitch_guard.verify_pitches(pitches_doc, audit_doc, langs)
        report["langs"] = langs
    files = render.write_bundle(out_dir, audit_doc, report)
    leads = audit_doc.get("leads", [])
    summary = {
        "counts": {t: sum(1 for l in leads if l["score"]["tier"] == t) for t in ("Hot", "Warm", "Skip")},
        "files": files,
    }
    if report is not None:
        summary.update(
            langs=report["langs"],
            stripped=[{"lead": lid, "lang": v["lang"], **x} for lid, vs in report["pitches"].items()
                      for v in vs.values() for x in v["stripped"]],
            needs_review=[{"lead": lid, "lang": v["lang"], "item": r} for lid, vs in report["pitches"].items()
                          for v in vs.values() for r in v["needs_review"]],
            missing=report["missing"], skipped=report["skipped"], errors=report["errors"])
    return summary


# --------------------------------------------------------------------------------------------------------
# Demo: the full pipeline offline, on bundled sample pages
# --------------------------------------------------------------------------------------------------------

DEMO_PAGES = {
    "https://old-smile-dental.example/": "old_site.html",
    "http://old-smile-dental.example/": "old_site.html",
    "https://bright-dental-studio.example/": "modern_site.html",
    "https://sahara-dental-care.example/": "arabic_clinic.html",
    "https://pearl-dental-lounge.example/": "parked.html",
    "https://marina-dental-hub.example/": "coming_soon.html",
}
DEMO_TLS = {
    "old-smile-dental.example": {"https": False, "valid": None, "error": "no HTTPS on port 443"},
    "bright-dental-studio.example": {"https": True, "valid": True, "days_left": 74, "not_after": "2027-03-15"},
    "sahara-dental-care.example": {"https": True, "valid": True, "days_left": 9, "not_after": "2027-01-10"},
    "pearl-dental-lounge.example": {"https": True, "valid": True, "days_left": 200},
    "marina-dental-hub.example": {"https": True, "valid": True, "days_left": 60},
}
DEMO_TTFB = {"old-smile-dental.example": 2140, "sahara-dental-care.example": 1180}


def demo_transport(fixtures: Path):
    def transport(url, method="GET", timeout=10, max_bytes=fetch.MAX_BODY_BYTES, guard=None, verify=True):
        parts = urllib.parse.urlsplit(url)
        host = parts.hostname or ""
        if parts.path == "/robots.txt":
            return fetch.Response(url=url, final_url=url, status=404, headers={"content-type": "text/plain"})
        if host == "old-smile-dental.example" and url.startswith("https://"):
            return fetch.Response(url=url, error="unreachable: connection refused")
        key = f"{parts.scheme}://{host}{parts.path or '/'}"
        name = DEMO_PAGES.get(key)
        if name is None:
            if parts.path.endswith((".jpg", ".png", ".webp")):
                size = "2412000" if host == "old-smile-dental.example" and "hero" in parts.path else "84000"
                return fetch.Response(url=url, final_url=url, status=200,
                                      headers={"content-type": "image/jpeg", "content-length": size})
            return fetch.Response(url=url, final_url=url, status=404, headers={"content-type": "text/html"},
                                  body=b"<h1>Not found</h1>")
        body = (fixtures / name).read_bytes()
        headers = {"content-type": "text/html; charset=utf-8"}
        if name == "old_site.html":
            headers["last-modified"] = "Tue, 14 May 2019 08:00:00 GMT"
        return fetch.Response(url=url, final_url=url, status=200, headers=headers,
                              body=body if method != "HEAD" else b"", ttfb_ms=DEMO_TTFB.get(host, 240))
    return transport


def demo_tls(host, now=None, **_):
    return DEMO_TLS.get(host, {"https": False, "valid": None, "error": "unknown demo host"})


def run_demo(out_dir: Path, now: datetime) -> dict:
    fixtures = HERE / "tests" / "fixtures"
    doc, warnings = load_leads(str(HERE / "examples" / "sample_leads.json"))
    fetcher = fetch.Fetcher(transport=demo_transport(fixtures), delay=0, guard=None)
    audit_doc = audit_leads(doc, fetcher, demo_tls, now=now)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "audit.json").write_text(json.dumps(audit_doc, indent=2, ensure_ascii=False), encoding="utf-8")
    pitches = _read_json(str(HERE / "examples" / "sample_pitches.json"))
    summary = finalize(audit_doc, pitches, out_dir, "both")
    summary["warnings"] = warnings
    return summary


# --------------------------------------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------------------------------------

def _now(value: str | None) -> datetime:
    if not value:
        return datetime.now(timezone.utc)
    try:
        return datetime.strptime(value, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except ValueError:
        raise InputError("--today must be YYYY-MM-DD") from None


def _write_json(path: str, data: dict) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def _print(obj) -> None:
    text = obj if isinstance(obj, str) else json.dumps(obj, indent=2, ensure_ascii=False)
    try:
        sys.stdout.write(text + "\n")
    except UnicodeEncodeError:                     # old Windows consoles
        sys.stdout.buffer.write((text + "\n").encode("utf-8"))


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="audit_runner.py",
        description="Local Lead Sniper: audit local businesses' websites and verify outreach pitches.")
    ap.add_argument("--version", action="store_true", help="print the version and exit")
    ap.add_argument("--rules", choices=sorted(rules.RULES), help="print a rules section and exit")
    ap.add_argument("--schema", choices=sorted(rules.SCHEMAS), help="print a JSON shape and exit")
    ap.add_argument("--template", choices=["leads"], help="print the CSV template for manual lead entry")
    sub = ap.add_subparsers(dest="command")

    c = sub.add_parser("check-leads", help="validate and normalise a lead list (JSON or CSV)")
    c.add_argument("--leads", required=True)
    c.add_argument("--niche", default="")
    c.add_argument("--city", default="")
    c.add_argument("--country", default="", help="ISO code, e.g. AE, SA, US (inferred from known cities)")
    c.add_argument("--out", default="work/leads.json")

    a = sub.add_parser("audit", help="fetch and audit every lead's website, then score")
    a.add_argument("--leads", required=True)
    a.add_argument("--niche", default="")
    a.add_argument("--city", default="")
    a.add_argument("--country", default="")
    a.add_argument("--out", default="work/audit.json")
    a.add_argument("--delay", type=float, default=fetch.DEFAULT_DELAY,
                   help=f"seconds between requests to one host (min {fetch.MIN_DELAY})")
    a.add_argument("--timeout", type=float, default=fetch.DEFAULT_TIMEOUT)
    a.add_argument("--max-assets", type=int, default=10, help="images/scripts to size with HEAD (0-40)")
    a.add_argument("--today", help="YYYY-MM-DD, for reproducible copyright/SSL checks")
    a.add_argument("--json", action="store_true", help="print the full audit instead of the summary")

    f = sub.add_parser("finalize", help="verify pitches against the audit and write the outreach bundle")
    f.add_argument("--audit", required=True)
    f.add_argument("--pitches", help="pitches.json written by the agent (omit for a table without pitches)")
    f.add_argument("--lang", default="", help="en, ar or both (default: pitches.json 'lang', then the city)")
    f.add_argument("--out-dir", default="output")
    f.add_argument("--strict-exit", action="store_true", help="exit 3 when anything was removed or needs review")

    d = sub.add_parser("demo", help="run the whole pipeline offline on the bundled sample sites")
    d.add_argument("--out-dir", default="output/demo")
    d.add_argument("--today", default="2026-12-31")
    return ap


def main(argv: list[str] | None = None) -> int:
    ap = build_parser()
    args = ap.parse_args(argv)
    try:
        if args.version:
            _print(f"local-lead-sniper {VERSION}")
            return EXIT_OK
        if args.rules:
            _print(rules.RULES[args.rules])
            return EXIT_OK
        if args.schema:
            _print(rules.schema_text(args.schema))
            return EXIT_OK
        if args.template:
            _print(rules.leads_csv_template())
            return EXIT_OK
        if args.command == "check-leads":
            doc, warnings = load_leads(args.leads, args.niche, args.city, args.country)
            _write_json(args.out, doc)
            ctx = rules.region_context(**doc["query"])
            _print({"leads": len(doc["leads"]), "out": args.out, "warnings": warnings,
                    "query": doc["query"], "suggested_lang": ctx["suggested_lang"]})
            return EXIT_OK
        if args.command == "audit":
            if not 0 <= args.max_assets <= 40:
                raise InputError("--max-assets must be between 0 and 40")
            doc, warnings = load_leads(args.leads, args.niche, args.city, args.country)
            fetcher = fetch.Fetcher(delay=max(args.delay, fetch.MIN_DELAY), timeout=args.timeout)
            audit_doc = audit_leads(doc, fetcher, max_assets=args.max_assets, now=_now(args.today),
                                    progress=lambda m: print(m, file=sys.stderr, flush=True))
            audit_doc["warnings"] = warnings
            _write_json(args.out, audit_doc)
            out = audit_doc if args.json else audit_summary(audit_doc)
            out = dict(out, out=args.out, warnings=warnings)
            _print(out)
            return EXIT_OK
        if args.command == "finalize":
            audit_doc = _read_json(args.audit)
            if not isinstance(audit_doc.get("leads"), list):
                raise InputError(f"{args.audit} is not an audit file (run the audit step first)")
            pitches = _read_json(args.pitches) if args.pitches else None
            summary = finalize(audit_doc, pitches, Path(args.out_dir), args.lang)
            _print(summary)
            flagged = summary.get("stripped") or summary.get("needs_review") or summary.get("errors")
            return EXIT_REVIEW if (args.strict_exit and flagged) else EXIT_OK
        if args.command == "demo":
            _print(run_demo(Path(args.out_dir), _now(args.today)))
            return EXIT_OK
        ap.print_help()
        return EXIT_INPUT
    except InputError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_INPUT


if __name__ == "__main__":
    sys.exit(main())
