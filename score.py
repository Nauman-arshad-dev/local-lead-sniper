"""
Deterministic lead scoring: Hot / Warm / Skip plus a 0-100 opportunity score.

Hot   active business and (any critical flaw or 2+ major flaws); capped at Warm when activity is unconfirmed
Warm  active business and 1 major flaw, or 3+ minor flaws
Skip  closed / inactive / parked / chain / not audited / site already strong
"""

from __future__ import annotations

from datetime import date, datetime, timezone

from checks import listing_is_active

POINTS = {"critical": 3, "major": 2, "minor": 1}
REBUILD_POINTS = 10               # no website / placeholder / site down: the whole site is the opportunity
REBUILD_FLAWS = {"no_website", "placeholder_site", "site_down"}
MAX_MINOR_POINTS = 4
FULL_SCALE_POINTS = 14            # this many points (or more) = opportunity 100
RECENT_REVIEW_DAYS = 365
TIER_ORDER = {"Hot": 0, "Warm": 1, "Skip": 2}


def _parse_date(value) -> date | None:
    if not value:
        return None
    s = str(value).strip()[:10]
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%d/%m/%Y", "%Y-%m"):
        try:
            return datetime.strptime(s if fmt != "%Y-%m" else s[:7], fmt).date()
        except ValueError:
            continue
    return None


def _int(value) -> int | None:
    try:
        return int(float(str(value).replace(",", "").strip()))
    except (TypeError, ValueError):
        return None


def activity(lead: dict, audit: dict, now: datetime) -> tuple[str, list[str]]:
    """'confirmed', 'unconfirmed' or 'inactive', with the reasons."""
    reasons = []
    status = listing_is_active(lead)
    if status is False:
        return "inactive", [f"Listing status is '{lead.get('status')}'."]
    last = _parse_date(lead.get("last_review_date"))
    reviews = _int(lead.get("review_count"))
    flags = audit.get("flags", {})
    if last is not None:
        age = (now.date() - last).days
        if age <= RECENT_REVIEW_DAYS:
            reasons.append(f"Newest review is {age} days old.")
        else:
            reasons.append(f"Newest review is {age} days old (over a year).")
    if status is True:
        reasons.append("Listing says it is operational.")
    recent = last is not None and (now.date() - last).days <= RECENT_REVIEW_DAYS
    if status is True or recent:
        return "confirmed", reasons
    if last is not None and not recent and not audit.get("reachable"):
        return "inactive", reasons + ["No recent reviews and the website does not load."]
    if reviews and reviews >= 5 and audit.get("reachable") and not flags.get("parked"):
        return "confirmed", reasons + [f"{reviews} reviews and a live website."]
    if audit.get("reachable") and not flags.get("parked"):
        return "unconfirmed", reasons + ["Only the live website shows the business exists; add the listing's "
                                         "status or newest review date to confirm."]
    if flags.get("refused"):
        return "unconfirmed", reasons + ["The website refused the automated check, so it could not confirm "
                                         "the business is active."]
    return "unconfirmed" if (reviews or lead.get("phone")) else "inactive", \
        reasons + ["No listing activity data and no working website."]


def score_lead(lead: dict, audit: dict, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    findings = audit.get("findings", [])
    flags = audit.get("flags", {})
    crit = sum(1 for f in findings if f["severity"] == "critical")
    major = sum(1 for f in findings if f["severity"] == "major")
    minor = sum(1 for f in findings if f["severity"] == "minor")
    points = crit * POINTS["critical"] + major * POINTS["major"] + min(minor, MAX_MINOR_POINTS)
    if any(f["id"] in REBUILD_FLAWS for f in findings):
        points = max(points, REBUILD_POINTS)
    opportunity = min(100, round(points * 100 / FULL_SCALE_POINTS))
    act, reasons = activity(lead, audit, now)
    out = {"tier": "Skip", "opportunity": opportunity, "points": points, "activity": act,
           "counts": {"critical": crit, "major": major, "minor": minor}, "reasons": reasons}

    def skip(reason: str) -> dict:
        out["reasons"] = [reason] + out["reasons"]
        out["opportunity"] = 0
        return out

    if str(lead.get("is_chain")).strip().lower() in ("true", "1", "yes", "y"):
        return skip("Chain or franchise: usually has in-house or agency marketing.")
    if flags.get("refused"):
        return skip("Not audited: the site refused automated access; review it by hand in a browser.")
    if flags.get("robots_blocked"):
        return skip("Not audited (robots.txt or blocked host); review by hand.")
    if act == "inactive":
        return skip("Business does not look active.")
    if flags.get("parked"):
        return skip("Domain is parked or for sale: check the business still owns it before pitching.")

    if crit >= 1 or major >= 2:
        tier = "Hot"
        if act == "unconfirmed":
            tier = "Warm"
            out["reasons"].insert(0, "Would be Hot, but the business's activity is unconfirmed.")
    elif major == 1 or minor >= 3:
        tier = "Warm"
    else:
        return skip("Website is already in good shape: little to pitch.")
    out["tier"] = tier
    return out


def rank(leads: list[dict]) -> list[dict]:
    """Sort leads Hot -> Warm -> Skip, then by opportunity, then by review count."""
    def key(lead):
        s = lead.get("score", {})
        return (TIER_ORDER.get(s.get("tier", "Skip"), 3), -s.get("opportunity", 0),
                -(_int(lead.get("review_count")) or 0), lead.get("name", "").lower())
    return sorted(leads, key=key)
