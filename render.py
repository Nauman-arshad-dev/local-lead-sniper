"""
Writes the deliverables: the Markdown outreach table, a CRM-ready CSV, the audit evidence JSON, one pitch
file per lead and a pitch report listing every sentence the guard removed.
"""

from __future__ import annotations

import csv
import io
import json
import re
import unicodedata
import urllib.parse
from pathlib import Path

TIER_ICON = {"Hot": "🔥 Hot", "Warm": "🌤️ Warm", "Skip": "⏭️ Skip"}
LANG_LABEL = {"en": "English", "ar": "العربية (Arabic)"}


def slugify(text: str, fallback: str = "item") -> str:
    t = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode()
    t = re.sub(r"[^A-Za-z0-9]+", "-", t).strip("-")
    return t[:60] or fallback


def title_slug(text: str) -> str:
    return "-".join(w[:1].upper() + w[1:] for w in slugify(text, "x").split("-") if w)


def md_cell(text) -> str:
    return str(text if text is not None else "").replace("|", "\\|").replace("\n", " ").strip()


def top_finding(lead: dict) -> dict | None:
    f = lead.get("audit", {}).get("findings", [])
    return f[0] if f else None


def wa_link(lead: dict, text: str) -> str:
    """wa.me deep link with the message pre-filled, when an international number is known."""
    number = lead.get("whatsapp") or ""
    raw = number or lead.get("phone") or ""
    digits = re.sub(r"\D", "", raw)
    if raw.strip().startswith("00"):
        digits = digits[2:]
    elif not raw.strip().startswith("+"):
        return ""
    if len(digits) < 8:
        return ""
    return f"https://wa.me/{digits}?text={urllib.parse.quote(text)}"


def _contact(lead: dict) -> str:
    bits = [lead.get("phone") or "", lead.get("email") or ""]
    if lead.get("whatsapp"):
        bits.append("WA " + lead["whatsapp"])
    return " · ".join(b for b in bits if b) or "—"


def leads_markdown(audit_doc: dict, pitch_files: dict[str, str], report: dict | None) -> str:
    q = audit_doc.get("query", {})
    leads = audit_doc.get("leads", [])
    counts = {t: sum(1 for l in leads if l.get("score", {}).get("tier") == t) for t in ("Hot", "Warm", "Skip")}
    lines = [
        f"# Local leads: {q.get('niche', '')} in {q.get('city', '')}",
        "",
        f"Audited {len(leads)} businesses on {audit_doc.get('generated_at', '')[:10]}: "
        f"**{counts['Hot']} Hot**, **{counts['Warm']} Warm**, {counts['Skip']} Skip. "
        "Every flaw below was seen on the live site when audited; evidence is quoted.",
        "",
        "| # | Business | Tier | Score | Biggest flaw (evidence) | Contact | Pitch |",
        "|---|---|---|---|---|---|---|",
    ]
    for i, lead in enumerate(leads, 1):
        s = lead.get("score", {})
        tf = top_finding(lead)
        flaw = f"**{tf['title']}**: {tf['evidence']}" if tf else (s.get("reasons") or ["—"])[0]
        site = lead.get("website") or ""
        name = f"[{md_cell(lead['name'])}]({site})" if site else md_cell(lead["name"])
        pitch = f"[open]({pitch_files[lead['id']]})" if lead["id"] in pitch_files else "—"
        lines.append(f"| {i} | {name} | {TIER_ICON.get(s.get('tier'), s.get('tier'))} | {s.get('opportunity', 0)} "
                     f"| {md_cell(flaw)} | {md_cell(_contact(lead))} | {pitch} |")
    lines += ["", "## Details", ""]
    for i, lead in enumerate(leads, 1):
        s = lead.get("score", {})
        a = lead.get("audit", {})
        lines.append(f"### {i}. {lead['name']} — {s.get('tier')} ({s.get('opportunity', 0)}/100)")
        lines.append("")
        meta = [f"Website: {lead.get('website') or 'none'}"]
        if lead.get("address"):
            meta.append(f"Address: {lead['address']}")
        if lead.get("rating"):
            meta.append(f"Rating: {lead['rating']} ({lead.get('review_count') or '?'} reviews)")
        if lead.get("source_url"):
            meta.append(f"Found at: {lead['source_url']}")
        lines.append(" · ".join(meta))
        lines.append("")
        m = a.get("metrics", {})
        metric_bits = []
        if "ttfb_ms" in m:
            metric_bits.append(f"server response {m['ttfb_ms'] / 1000:.1f}s")
        if m.get("page_weight_kb"):
            kb = m["page_weight_kb"]
            metric_bits.append(f"≥ {kb / 1024:.1f} MB" if kb >= 1024 else f"≥ {kb} KB")
        if "image_count" in m:
            metric_bits.append(f"{m['image_count']} images")
        if m.get("copyright_year"):
            metric_bits.append(f"© {m['copyright_year']}")
        if m.get("ssl_days_left") is not None:
            metric_bits.append(f"SSL {m['ssl_days_left']} days left")
        if metric_bits:
            lines.append("Measured: " + ", ".join(metric_bits))
            lines.append("")
        for f in a.get("findings", []):
            lines.append(f"- **[{f['severity']}] {f['title']}** — {f['evidence']} _Fix: {f['fix']}_")
        if not a.get("findings"):
            lines.append("- No flaws found.")
        for r in s.get("reasons", []):
            lines.append(f"- _Scoring: {r}_")
        for n in a.get("notes", []):
            lines.append(f"- _Note: {n}_")
        lines.append("")
    if report:
        stripped = [(lid, v["lang"], x) for lid, vs in report.get("pitches", {}).items()
                    for v in vs.values() for x in v.get("stripped", [])]
        lines += ["## Pitch verification", ""]
        if stripped:
            lines.append(f"{len(stripped)} sentence(s) were removed because the audit did not back them:")
            lines.append("")
            byid = {l["id"]: l["name"] for l in leads}
            for lid, lang, x in stripped:
                lines.append(f"- {byid.get(lid, lid)} ({lang}, {x['field']}): \"{x['sentence']}\" — {x['reason']}")
        else:
            lines.append("Every pitch sentence is backed by the audit.")
        other = report.get("missing", []) + report.get("skipped", []) + report.get("errors", [])
        if other:
            lines += ["", "Other items:", ""] + [f"- {msg}" for msg in other]
        lines.append("")
    lines += ["---", "",
              "_Timings are measured from the auditing machine; page weight is a lower bound. Send each "
              "message yourself, honour every opt-out, and follow local outreach rules "
              "(`python audit_runner.py --rules compliance`)._", ""]
    return "\n".join(lines)


CSV_COLUMNS = ["rank", "tier", "opportunity", "name", "website", "phone", "whatsapp", "email", "address",
               "rating", "review_count", "top_flaw", "evidence", "all_flaws", "pitch_file", "source_url"]


def leads_csv(audit_doc: dict, pitch_files: dict[str, str]) -> str:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=CSV_COLUMNS, lineterminator="\n")
    w.writeheader()
    for i, lead in enumerate(audit_doc.get("leads", []), 1):
        tf = top_finding(lead)
        w.writerow({
            "rank": i, "tier": lead.get("score", {}).get("tier", ""),
            "opportunity": lead.get("score", {}).get("opportunity", 0),
            "name": lead.get("name", ""), "website": lead.get("website", ""), "phone": lead.get("phone", ""),
            "whatsapp": lead.get("whatsapp", ""), "email": lead.get("email", ""),
            "address": lead.get("address", ""), "rating": lead.get("rating", ""),
            "review_count": lead.get("review_count", ""),
            "top_flaw": tf["title"] if tf else "", "evidence": tf["evidence"] if tf else "",
            "all_flaws": "; ".join(f["id"] for f in lead.get("audit", {}).get("findings", [])),
            "pitch_file": pitch_files.get(lead["id"], ""), "source_url": lead.get("source_url", ""),
        })
    return buf.getvalue()


def pitch_markdown(lead: dict, versions: dict) -> str:
    s = lead.get("score", {})
    lines = [f"# Pitch: {lead['name']}", "",
             f"Tier **{s.get('tier')}** ({s.get('opportunity', 0)}/100) · {lead.get('website') or 'no website'}"
             f" · {_contact(lead)}", "", "## Verified flaws", ""]
    for f in lead.get("audit", {}).get("findings", []):
        lines.append(f"- [{f['severity']}] {f['title']}: {f['evidence']}")
    for lang, v in versions.items():
        rtl = lang == "ar"
        lines += ["", f"## {LANG_LABEL.get(lang, lang)}", ""]
        lines += ["### Email", "", f"**Subject:** {v.get('subject', '')}", ""]
        body = v.get("email", "")
        lines += ([f'<div dir="rtl">\n\n{body}\n\n</div>'] if rtl and body else [body or "_(empty)_"])
        lines += ["", "### WhatsApp", ""]
        wa = v.get("whatsapp", "")
        lines += ([f'<div dir="rtl">\n\n{wa}\n\n</div>'] if rtl and wa else [wa or "_(empty)_"])
        link = wa_link(lead, wa) if wa else ""
        if link:
            lines += ["", f"[Open in WhatsApp with this message]({link}) (check the number accepts WhatsApp "
                          "and send it yourself)"]
        if v.get("claims"):
            lines += ["", "**Claims checked against the audit:**"]
            lines += [f"- \"{c['sentence']}\" → {', '.join(c['flaws'])}" for c in v["claims"]]
        if v.get("stripped"):
            lines += ["", "**Removed (not backed by the audit):**"]
            lines += [f"- ({x['field']}) \"{x['sentence']}\" — {x['reason']}" for x in v["stripped"]]
        if v.get("appended"):
            lines += ["", "_Added for compliance: " + ", ".join(v["appended"]) + "._"]
        if v.get("needs_review"):
            lines += ["", "**Needs review:**"] + [f"- {r}" for r in v["needs_review"]]
    lines.append("")
    return "\n".join(lines)


def write_bundle(out_dir: Path, audit_doc: dict, report: dict | None) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    q = audit_doc.get("query", {})
    base = f"Leads-{title_slug(q.get('niche', 'leads'))}-{title_slug(q.get('city', 'city'))}"
    files: dict = {"pitches": []}
    pitch_files: dict[str, str] = {}
    if report:
        (out_dir / "pitches").mkdir(exist_ok=True)
        byid = {l["id"]: l for l in audit_doc.get("leads", [])}
        for i, (lid, versions) in enumerate(report.get("pitches", {}).items(), 1):
            lead = byid[lid]
            rel = f"pitches/{slugify(lead['name'], lid)}.md"
            if rel in pitch_files.values():
                rel = f"pitches/{slugify(lead['name'], lid)}-{i}.md"
            (out_dir / rel).write_text(pitch_markdown(lead, versions), encoding="utf-8")
            pitch_files[lid] = rel
            files["pitches"].append(str(out_dir / rel))
        (out_dir / "Pitch-Report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False),
                                                    encoding="utf-8")
        files["pitch_report"] = str(out_dir / "Pitch-Report.json")
    md = out_dir / f"{base}.md"
    md.write_text(leads_markdown(audit_doc, pitch_files, report), encoding="utf-8")
    csv_path = out_dir / f"{base}.csv"
    csv_path.write_text("\ufeff" + leads_csv(audit_doc, pitch_files), encoding="utf-8")   # BOM: Excel + Arabic
    ev = out_dir / "Audit-Evidence.json"
    ev.write_text(json.dumps(audit_doc, indent=2, ensure_ascii=False), encoding="utf-8")
    files.update(table=str(md), csv=str(csv_path), evidence=str(ev))
    return files
