"""
The website checks. Pure functions: they read a SiteSnapshot (already fetched by audit_runner.py, or built
from saved HTML in the tests) and return findings with literal evidence. No network access here.

Every finding is {id, category, severity, title, evidence, fix}. severity is critical / major / minor.
A check that cannot be decided from what was fetched reports nothing: no finding is ever a guess.
"""

from __future__ import annotations

import email.utils
import json
import re
import urllib.parse
from dataclasses import dataclass, field
from datetime import datetime, timezone
from html.parser import HTMLParser

from fetch import Response, registrable_host

SEVERITY_ORDER = {"critical": 0, "major": 1, "minor": 2}

ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")

BOOKING_DOMAINS = [
    "calendly.com", "acuityscheduling.com", "as.me/", "setmore.com", "simplybook", "fresha.com", "booksy.com",
    "vagaro.com", "mindbodyonline.com", "mindbody.io", "glofox.com", "zenoti.com", "practo.com", "doctolib",
    "zocdoc.com", "nexhealth.com", "localmed.com", "opentable.com", "resy.com", "sevenrooms.com",
    "squareup.com/appointments", "square.site/book", "book.squareup", "housecallpro.com", "getjobber.com",
    "servicetitan.com", "youcanbook.me", "appointy.com", "picktime.com", "schedulicity.com", "timely.com",
    "gettimely.com", "phorest.com", "treatwell", "styleseat.com", "wellnessliving.com", "pushpress.com",
    "teamup.com", "bsport.io", "eversports", "booking.com", "tidycal.com", "cal.com/", "zoho.com/bookings",
    "bookings.zoho", "outlook.office365.com/owa/calendar", "book.ms", "hubspot.com/meetings",
    "meetings.hubspot", "vezeeta.com", "okadoc.com", "sehteq", "eat.app", "tablebooking", "quandoo",
    "chope.co", "groupon", "classpass.com", "dubaimedicalappointment",
]
BOOKING_LINK_WORDS = re.compile(
    r"\b(book(ing)?|appointment|reserve|reservation|schedule|free trial|class timetable)\b|احجز|حجز|موعد|مواعيد",
    re.I)
WHATSAPP_PATTERNS = ["wa.me/", "api.whatsapp.com", "whatsapp://", "web.whatsapp.com/send", "wa.link/",
                     "chat.whatsapp.com", "getbutton.io", "whatsapp-button", "whatsapp_widget", "wati.io",
                     "elfsight.com/whatsapp", "joinchat"]
MAPS_PATTERNS = ["google.com/maps", "maps.google.", "goo.gl/maps", "maps.app.goo.gl", "g.page/", "g.co/kgs",
                 "maps.apple.com", "waze.com", "google.ae/maps", "google.com.sa/maps", "bing.com/maps"]
PARKED_MARKERS = [
    "this domain is for sale", "domain may be for sale", "buy this domain", "this domain is parked",
    "domain is parked", "parked free", "parkingcrew", "sedoparking", "sedo.com/search", "dan.com/buy",
    "afternic", "hugedomains", "bodis.com", "this domain has expired", "domain has expired",
    "renew this domain", "is available for purchase", "domain name is for sale",
]
PLACEHOLDER_SHORT = ["coming soon", "under construction", "launching soon", "site is under maintenance",
                     "قريباً", "قريبا", "الموقع تحت الإنشاء", "تحت الصيانة"]
PLACEHOLDER_ANY = ["welcome to nginx", "apache2 default page", "it works!", "just another wordpress site",
                   "there is no website configured at this address", "default web site page",
                   "this is the default welcome page", "index of /", "future home of something quite cool"]
SUSPICIOUS_TEXT = re.compile(
    r"\b(ignore|disregard|forget)\s+(all\s+|any\s+)?(of\s+)?(the\s+|your\s+)?(previous|prior|above|earlier)\s+"
    r"(instructions|prompts|rules)|\byou\s+are\s+(an?\s+)?(ai|llm|language\s+model)\b|"
    r"\bsystem\s+prompt\b|\bas\s+an\s+ai\s+(assistant|model)\b", re.I)
REFUSED_STATUSES = {401, 403, 429}


def refused_automated(resp) -> bool:
    """True when the server answered but declined an automated client (WAF, bot filter, rate limit)."""
    if resp.status in REFUSED_STATUSES:
        return True
    h = {k.lower(): str(v).lower() for k, v in (resp.headers or {}).items()}
    return resp.status == 503 and ("cf-mitigated" in h or "cloudflare" in h.get("server", ""))


LOCAL_SCHEMA_TYPES = {
    "localbusiness", "dentist", "medicalbusiness", "medicalclinic", "physician", "medicalorganization",
    "healthandbeautybusiness", "beautysalon", "hairsalon", "dayspa", "nailsalon", "tattooparlor",
    "healthclub", "exercisegym", "sportsactivitylocation", "sportsclub", "plumber", "electrician",
    "hvacbusiness", "homeandconstructionbusiness", "roofingcontractor", "generalcontractor", "housepainter",
    "locksmith", "movingcompany", "professionalservice", "legalservice", "attorney", "notary",
    "autorepair", "automotivebusiness", "autodealer", "foodestablishment", "restaurant", "cafeorcoffeeshop",
    "bakery", "barorpub", "store", "veterinarycare", "optician", "pharmacy", "realestateagent", "childcare",
    "hotel", "lodgingbusiness", "financialservice", "accountingservice", "insuranceagency",
    "emergencyservice", "entertainmentbusiness", "travelagency", "drycleaningorlaundry", "selfstorage",
    "animalshelter", "physiotherapy", "hospital",
}
STATUS_ACTIVE_WORDS = {"operational", "open", "active", "operating"}


def finding(fid: str, category: str, severity: str, title: str, evidence: str, fix: str) -> dict:
    return {"id": fid, "category": category, "severity": severity, "title": title,
            "evidence": evidence, "fix": fix}


# --------------------------------------------------------------------------------------------------------
# HTML parsing
# --------------------------------------------------------------------------------------------------------

class PageParser(HTMLParser):
    """Collects everything the checks need from one HTML page, tolerant of broken markup."""

    SKIP_TEXT = {"script", "style", "noscript", "template", "svg"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.lang = ""
        self.title = ""
        self.metas: dict[str, str] = {}
        self.links: list[dict] = []          # <a href> with their text
        self.scripts: list[str] = []         # <script src>
        self.inline_scripts: list[str] = []
        self.jsonld: list[str] = []
        self.styles: list[str] = []          # <style> blocks
        self.style_attrs: list[str] = []
        self.stylesheets: list[str] = []     # <link rel=stylesheet href>
        self.images: list[dict] = []
        self.iframes: list[str] = []
        self.forms: list[dict] = []
        self.h1: list[str] = []
        self.width_attrs: list[tuple[str, str]] = []
        self.itemtypes: list[str] = []
        self.legacy_tags: dict[str, int] = {}
        self.embeds: list[str] = []
        self._text: list[str] = []
        self._stack: list[str] = []
        self._in_title = False
        self._in_h1 = 0
        self._h1_buf: list[str] = []
        self._link: dict | None = None
        self._script: dict | None = None
        self._style = False
        self._form: dict | None = None

    # -- tags ------------------------------------------------------------------------------------------
    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v or "") for k, v in attrs}
        if a.get("style"):
            self.style_attrs.append(a["style"])
        if a.get("itemtype"):
            self.itemtypes.append(a["itemtype"])
        if a.get("width") and tag in ("table", "td", "div", "body", "img", "iframe"):
            self.width_attrs.append((tag, a["width"]))
        if tag in ("font", "center", "marquee", "blink", "frameset", "frame"):
            self.legacy_tags[tag] = self.legacy_tags.get(tag, 0) + 1
        if tag == "html":
            self.lang = a.get("lang", "")
        elif tag == "title":
            self._in_title = True
        elif tag == "meta":
            key = (a.get("name") or a.get("property") or a.get("http-equiv") or "").lower()
            if key:
                self.metas[key] = a.get("content", "")
        elif tag == "a":
            self._link = {"href": a.get("href", "").strip(), "text": "", "title": a.get("title", "") +
                          " " + a.get("aria-label", "")}
            self.links.append(self._link)
        elif tag == "script":
            if a.get("src"):
                self.scripts.append(a["src"].strip())
            self._script = {"type": a.get("type", "").lower(), "buf": []}
        elif tag == "style":
            self._style = True
            self.styles.append("")
        elif tag == "link":
            rel = a.get("rel", "").lower()
            if "stylesheet" in rel and a.get("href"):
                self.stylesheets.append(a["href"].strip())
        elif tag == "img":
            self.images.append({"src": a.get("src", "") or a.get("data-src", ""), "loading": a.get("loading", ""),
                                "lazy": bool(a.get("data-src") or a.get("data-lazy-src") or a.get("data-srcset")
                                             or "lazy" in a.get("class", "")), "alt": a.get("alt", "")})
        elif tag == "iframe":
            self.iframes.append(a.get("src", "") or a.get("data-src", ""))
        elif tag in ("embed", "object"):
            self.embeds.append((a.get("src", "") + " " + a.get("data", "") + " " + a.get("type", "")).lower())
        elif tag == "form":
            self._form = {"action": a.get("action", ""), "role": a.get("role", ""), "inputs": []}
            self.forms.append(self._form)
        elif tag in ("input", "textarea", "select") and self._form is not None:
            self._form["inputs"].append({"tag": tag, "type": a.get("type", "text" if tag == "input" else tag)
                                         .lower(), "name": (a.get("name", "") + " " + a.get("id", "") + " " +
                                                            a.get("placeholder", "")).lower()})
        elif tag == "h1":
            self._in_h1 += 1
            self._h1_buf = []
        if tag not in ("meta", "link", "img", "br", "hr", "input", "source", "area", "base", "col", "embed",
                       "wbr", "param", "track"):
            self._stack.append(tag)

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        elif tag == "a":
            self._link = None
        elif tag == "script" and self._script is not None:
            body = "".join(self._script["buf"])
            if "ld+json" in self._script["type"]:
                self.jsonld.append(body)
            elif body.strip():
                self.inline_scripts.append(body[:200_000])
            self._script = None
        elif tag == "style":
            self._style = False
        elif tag == "form":
            self._form = None
        elif tag == "h1" and self._in_h1:
            self._in_h1 -= 1
            self.h1.append(" ".join("".join(self._h1_buf).split()))
        if tag in self._stack:
            while self._stack:
                if self._stack.pop() == tag:
                    break

    def handle_data(self, data):
        if self._script is not None:
            self._script["buf"].append(data)
            return
        if self._style:
            self.styles[-1] += data
            return
        if self._in_title:
            self.title += data
        if any(t in self.SKIP_TEXT for t in self._stack):
            return
        self._text.append(data)
        if self._link is not None:
            self._link["text"] += data
        if self._in_h1:
            self._h1_buf.append(data)

    @property
    def text(self) -> str:
        return " ".join(" ".join(self._text).split())


def parse_html(html: str) -> PageParser:
    p = PageParser()
    try:
        p.feed(html)
        p.close()
    except Exception:  # noqa: BLE001  (html.parser rarely raises; a half-parsed page is still useful)
        pass
    p.title = " ".join(p.title.split())
    return p


# --------------------------------------------------------------------------------------------------------
# Snapshot
# --------------------------------------------------------------------------------------------------------

@dataclass
class SiteSnapshot:
    input_url: str = ""
    home: Response | None = None
    http_probe: Response | None = None        # the http:// version of the site, to check it redirects
    tls: dict | None = None
    extra_pages: list = field(default_factory=list)     # Response objects (contact / booking pages)
    stylesheets: list = field(default_factory=list)     # Response objects (same-site CSS)
    stylesheet_links: int = 0                           # same-site stylesheet links found on the homepage
    assets: list = field(default_factory=list)          # {"url", "kind", "bytes"}
    assets_found: int = 0
    no_website: bool = False
    robots_blocked: bool = False
    notes: list = field(default_factory=list)


# --------------------------------------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------------------------------------

def _abs(base: str, href: str) -> str:
    try:
        return urllib.parse.urljoin(base, href)
    except ValueError:
        return ""


def _snippet(text: str, start: int, end: int, pad: int = 30) -> str:
    s = text[max(0, start - pad): end + pad]
    return " ".join(s.split())[:110]


def _kb(n: int) -> int:
    return int(round(n / 1024))


def _mb_text(n: int) -> str:
    return f"{n / (1024 * 1024):.1f} MB"


def copyright_year(text: str, now: datetime) -> tuple[int | None, str]:
    """The newest year written next to a copyright marker in the visible text, and the snippet it is in."""
    text = text.translate(ARABIC_DIGITS)
    best, snippet = None, ""
    for m in re.finditer(r"©|\(c\)|copyright|حقوق\s*(?:الطبع|النشر|محفوظة)|جميع\s+الحقوق", text, re.I):
        window = text[max(0, m.start() - 40): m.end() + 80]
        years = [int(y) for y in re.findall(r"(?<!\d)(199\d|20\d\d)(?!\d)", window) if int(y) <= now.year + 1]
        if years and (best is None or max(years) > best):
            best = max(years)
            after = text[m.start(): m.end() + 60]
            if str(best) in after:
                cut = re.split(r"(?<=[.!|])\s", after, maxsplit=1)[0]
                snippet = " ".join(cut.split())
            else:
                snippet = " ".join(text[max(0, m.start() - 40): m.end()].split())
            if len(snippet) > 70:
                snippet = snippet[:70].rsplit(" ", 1)[0] + "…"
    return best, snippet


def jquery_versions(srcs: list[str]) -> list[str]:
    out = []
    for s in srcs:
        m = re.search(r"jquery(?:\.min)?[-.]?(\d)\.(\d+)(?:\.(\d+))?", s, re.I) or \
            re.search(r"/jquery/(\d)\.(\d+)(?:\.(\d+))?/", s, re.I)
        if m:
            out.append(".".join(g for g in m.groups() if g))
    return out


def local_schema_types(p: PageParser) -> list[str]:
    found: list[str] = []

    def walk(node):
        if isinstance(node, dict):
            t = node.get("@type")
            for v in (t if isinstance(t, list) else [t]):
                if isinstance(v, str):
                    found.append(v.split("/")[-1])
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    for block in p.jsonld:
        try:
            walk(json.loads(block.strip().rstrip(";")))
        except (ValueError, RecursionError):
            for t in re.findall(r'"@type"\s*:\s*"([^"]+)"', block):
                found.append(t.split("/")[-1])
    found += [it.rstrip("/").split("/")[-1] for it in p.itemtypes]
    return [t for t in found if t.lower() in LOCAL_SCHEMA_TYPES]


def _is_lead_form(form: dict) -> bool:
    inputs = [i for i in form["inputs"] if i["type"] not in ("hidden", "submit", "button", "image", "reset")]
    if not inputs:
        return False
    names = " ".join(i["name"] for i in inputs)
    if len(inputs) == 1 and (form.get("role") == "search" or re.search(r"\b(q|s|search|query)\b", names)):
        return False
    if len(inputs) == 1 and re.search(r"newsletter|subscribe", names + " " + form.get("action", "").lower()):
        return False
    return len(inputs) >= 2 or any(i["tag"] == "textarea" for i in inputs)


def _booking_form(form: dict) -> bool:
    return any(i["type"] in ("date", "datetime-local", "time") or
               re.search(r"appoint|booking|book|preferred.?date|date|موعد|حجز", i["name"])
               for i in form["inputs"])


# --------------------------------------------------------------------------------------------------------
# The checks
# --------------------------------------------------------------------------------------------------------

def run_checks(snap: SiteSnapshot, lead: dict, ctx: dict, now: datetime | None = None) -> dict:
    """Return {url, final_url, reachable, status, metrics, findings, notes, flags} for one lead."""
    now = now or datetime.now(timezone.utc)
    findings: list[dict] = []
    metrics: dict = {}
    notes = list(snap.notes)
    flags = {"parked": False, "placeholder": False, "site_down": False, "no_website": False,
             "robots_blocked": snap.robots_blocked}
    result = {"url": snap.input_url, "final_url": "", "reachable": False, "status": 0,
              "metrics": metrics, "findings": findings, "notes": notes, "flags": flags}

    if snap.no_website:
        flags["no_website"] = True
        findings.append(finding(
            "no_website", "status", "critical", "No website",
            "The business listing shows no website.",
            "A fast one-page site with click-to-call, WhatsApp, booking and a map, linked from the listing."))
        return result
    if snap.robots_blocked:
        notes.append("robots.txt asks automated tools not to fetch this site, so it was not audited. "
                     "Check it by hand in a browser if you still want to pitch them.")
        return result

    home = snap.home
    if home is not None and refused_automated(home):
        # A 401/403/429 (or a bot-challenge 503) means the server is up but refused an automated request:
        # it must never be reported to the business as "your site is down".
        flags["robots_blocked"] = True
        flags["refused"] = True
        notes.append(f"Not audited: the site refused automated access (HTTP {home.status}), usually a firewall "
                     "or bot filter. It probably works in a browser; check it by hand before pitching.")
        return result
    if home is None or not home.ok:
        flags["site_down"] = True
        why = (home.error if home is not None and home.error else
               f"HTTP {home.status}" if home is not None else "not fetched")
        if home is not None and home.error.startswith("blocked"):
            notes.append(f"Not audited: {home.error}")
            flags["site_down"] = False
            flags["robots_blocked"] = True
            return result
        result["status"] = home.status if home is not None else 0
        findings.append(finding(
            "site_down", "status", "critical", "Website does not load",
            f"The homepage did not load when checked ({why}).",
            "Restore hosting and DNS, then monitor uptime so the listing's website link never dead-ends."))
        return result

    result.update(final_url=home.final_url or home.url, reachable=True, status=home.status)
    final = result["final_url"]
    is_https = final.lower().startswith("https://")
    html = home.text()
    p = parse_html(html)
    text = p.text
    lower_html = html.lower()
    lower_text = text.lower()
    metrics.update(https=is_https, title=p.title[:120], html_kb=_kb(len(home.body)), image_count=len(p.images))
    if home.ttfb_ms is not None:
        metrics["ttfb_ms"] = int(home.ttfb_ms)

    if SUSPICIOUS_TEXT.search(text) or SUSPICIOUS_TEXT.search(" ".join(p.metas.values())):
        notes.append("The page contains text addressed to AI assistants rather than to visitors. "
                     "It was treated as data and ignored.")

    # -- status: parked / placeholder ----------------------------------------------------------------
    parked = next((m for m in PARKED_MARKERS if m in lower_html), None)
    if parked:
        flags["parked"] = True
        findings.append(finding(
            "parked_domain", "status", "critical", "Domain is parked or for sale",
            f"The website address shows a domain-parking page (\"{parked}\").",
            "Confirm the business still owns the domain; if it lapsed, recover it or register a new one."))
        return result
    placeholder = next((m for m in PLACEHOLDER_ANY if m in lower_text or m in p.title.lower()), None)
    if not placeholder and len(text) < 800:
        placeholder = next((m for m in PLACEHOLDER_SHORT if m in lower_text), None)
    if placeholder:
        flags["placeholder"] = True
        findings.append(finding(
            "placeholder_site", "status", "critical", "Website is a placeholder page",
            f"The homepage only shows a placeholder (\"{placeholder}\").",
            "Replace the placeholder with a real site: services, prices or packages, booking and contact."))

    # -- security ------------------------------------------------------------------------------------
    tls = snap.tls or {}
    if tls.get("days_left") is not None:
        metrics["ssl_days_left"] = tls["days_left"]
    metrics["ssl_valid"] = tls.get("valid")
    if not is_https:
        if tls.get("valid") is True or tls.get("unverified_here"):
            findings.append(finding(
                "no_https_redirect", "security", "major", "Site opens without HTTPS",
                f"The site loads at {final} (http://), so browsers show \"Not secure\", even though a valid "
                "certificate exists.",
                "Redirect every http:// URL to https:// (one server rule) and update internal links."))
        else:
            extra = f" ({tls['error']})" if tls.get("error") and tls.get("https") else ""
            findings.append(finding(
                "no_https", "security", "critical", "No working HTTPS",
                f"The site only loads over http://, so browsers label it \"Not secure\"{extra}.",
                "Install a free Let's Encrypt (or host-provided) certificate and redirect http:// to https://."))
    else:
        if tls.get("unverified_here"):
            notes.append(f"The certificate chain could not be verified on this machine ({tls.get('error')}); "
                         "this is often a gap in the local CA store, not the site. Open the site in a browser "
                         "before mentioning SSL.")
        if tls.get("valid") is False:
            err = tls.get("error") or "certificate failed verification"
            findings.append(finding(
                "ssl_invalid", "security", "critical", "SSL certificate error",
                f"Visitors get a browser security warning: {err}.",
                "Renew or reissue the certificate for every hostname (with and without www) and turn on "
                "auto-renewal."))
        elif tls.get("days_left") is not None and 0 <= tls["days_left"] <= 21:
            findings.append(finding(
                "ssl_expiring", "security", "major", "SSL certificate about to expire",
                f"The certificate expires on {tls.get('not_after')} ({tls['days_left']} days left).",
                "Renew now and enable auto-renewal so the site never shows a security warning."))
        probe = snap.http_probe
        if probe is not None and probe.ok and (probe.final_url or probe.url).lower().startswith("http://"):
            findings.append(finding(
                "no_https_redirect", "security", "minor", "http:// version does not redirect to HTTPS",
                f"{probe.url} stays on http:// instead of redirecting to the secure version.",
                "Add a permanent (301) redirect from http:// to https://."))
        insecure = [u for u in p.scripts + p.stylesheets + [i["src"] for i in p.images] + p.iframes
                    if u.lower().startswith("http://")]
        if insecure:
            findings.append(finding(
                "mixed_content", "security", "major", "Insecure files on a secure page",
                f"{len(insecure)} file(s) load over http:// on the HTTPS page (e.g. {insecure[0][:90]}), "
                "which browsers block or flag.",
                "Serve every image, script and stylesheet over https://."))

    if flags["placeholder"]:          # every on-site feature is missing; listing them all adds nothing
        findings.sort(key=lambda f: SEVERITY_ORDER[f["severity"]])
        return result

    # -- freshness -----------------------------------------------------------------------------------
    year, snippet = copyright_year(text, now)
    if year is not None:
        metrics["copyright_year"] = year
        if year <= now.year - 2:
            findings.append(finding(
                "outdated_copyright", "freshness", "major", "Copyright year is out of date",
                f"The footer says \"{snippet}\": the newest year shown is {year}.",
                "Update the footer (or make it automatic) and refresh the content it signals is stale."))
    lm = home.headers.get("last-modified")
    if lm:
        try:
            lm_dt = email.utils.parsedate_to_datetime(lm)
            if lm_dt.tzinfo is None:
                lm_dt = lm_dt.replace(tzinfo=timezone.utc)
            metrics["last_modified"] = lm_dt.date().isoformat()
            if (now - lm_dt).days > 730:
                findings.append(finding(
                    "stale_last_modified", "freshness", "minor", "Homepage not updated in years",
                    f"The server reports the homepage was last modified on {lm_dt.date().isoformat()}.",
                    "Refresh the homepage with current offers, photos and reviews."))
        except (TypeError, ValueError, IndexError):
            pass
    legacy, legacy_sev = [], "minor"
    for v in jquery_versions(p.scripts):
        if int(v.split(".")[0]) < 3:
            legacy.append(f"jQuery {v}")
    if any(".swf" in e or "shockwave" in e for e in p.embeds) or ".swf" in lower_html:
        legacy.append("Flash (.swf), which no browser plays any more")
        legacy_sev = "major"
    if "frameset" in p.legacy_tags:
        legacy.append("a frameset layout")
        legacy_sev = "major"
    old_tags = [f"<{t}>" for t in ("font", "center", "marquee", "blink") if t in p.legacy_tags]
    if old_tags:
        legacy.append("obsolete HTML tags " + ", ".join(old_tags))
    if legacy:
        findings.append(finding(
            "legacy_tech", "freshness", legacy_sev, "Built on outdated technology",
            "The page uses " + "; ".join(legacy) + ".",
            "Rebuild on a modern, maintained stack (or update the libraries) to fix security and display issues."))

    # -- mobile --------------------------------------------------------------------------------------
    viewport = p.metas.get("viewport", "")
    metrics["has_viewport"] = bool(viewport)
    if not viewport:
        findings.append(finding(
            "no_viewport", "mobile", "critical", "Not mobile-friendly",
            "The page has no mobile viewport tag, so phones show the desktop layout zoomed out.",
            "Add <meta name=\"viewport\" content=\"width=device-width, initial-scale=1\"> and a responsive layout."))
    elif re.search(r"width\s*=\s*\d{3,4}", viewport):
        findings.append(finding(
            "fixed_viewport", "mobile", "major", "Mobile view forced to desktop width",
            f"The viewport tag is \"{viewport[:80]}\", which forces a fixed desktop width on phones.",
            "Use width=device-width and a responsive layout."))
    css_texts = p.styles + [r.text() for r in snap.stylesheets if r.ok]
    has_media = any("@media" in c for c in css_texts)
    all_css_seen = len([r for r in snap.stylesheets if r.ok]) >= snap.stylesheet_links
    widths = []
    for blob in css_texts + p.style_attrs:
        for m in re.finditer(r"(?<![\w-])width\s*:\s*(\d{3,4})px", blob, re.I):
            if 900 <= int(m.group(1)) <= 2500:
                widths.append(m.group(0))
    widths += [f'<{t} width="{w}">' for t, w in p.width_attrs if w.isdigit() and 900 <= int(w) <= 2500
               and t in ("table", "div", "body", "td")]
    if widths and not has_media and all_css_seen:
        findings.append(finding(
            "fixed_width_layout", "mobile", "major", "Fixed-width layout breaks on phones",
            f"The layout is fixed at {widths[0]} and no responsive (@media) rules were found, so phones must "
            "pinch and scroll sideways.",
            "Rebuild the layout responsively (flexible widths, @media breakpoints, mobile-first)."))

    # -- speed ---------------------------------------------------------------------------------------
    ttfb = metrics.get("ttfb_ms")
    if ttfb is not None and ttfb >= 900:
        sev = "major" if ttfb >= 1800 else "minor"
        findings.append(finding(
            "slow_response", "speed", sev, "Slow server response",
            f"The server took {ttfb / 1000:.1f} seconds to start sending the page when checked.",
            "Add page caching / a CDN, move to faster hosting, and trim server-side plugins."))
    weight = len(home.body) + sum(r.body and len(r.body) or 0 for r in snap.stylesheets if r.ok)
    measured = [a for a in snap.assets if a.get("bytes")]
    weight += sum(a["bytes"] for a in measured)
    metrics.update(page_weight_kb=_kb(weight), assets_measured=len(measured) + len(snap.stylesheets),
                   assets_found=snap.assets_found)
    if weight >= 3 * 1024 * 1024:
        sev = "major" if weight >= 5 * 1024 * 1024 else "minor"
        findings.append(finding(
            "heavy_page", "speed", sev, "Heavy page",
            f"The homepage downloads at least {_mb_text(weight)} (HTML plus {metrics['assets_measured']} of "
            f"{max(snap.assets_found, metrics['assets_measured'])} files measured).",
            "Compress and resize images (WebP/AVIF), defer scripts and remove unused plugins."))
    big = sorted((a for a in measured if a.get("kind") == "image" and a["bytes"] > 500 * 1024),
                 key=lambda a: -a["bytes"])
    if big:
        name = urllib.parse.urlsplit(big[0]["url"]).path.rsplit("/", 1)[-1][:60] or big[0]["url"][:60]
        findings.append(finding(
            "heavy_images", "speed", "major", "Oversized images",
            f"{len(big)} image(s) over 500 KB; the largest, {name}, is {_mb_text(big[0]['bytes'])}.",
            "Resize to the displayed size and convert to WebP/AVIF (usually 80-90% smaller)."))
    if len(p.images) >= 12 and not any(i["loading"].lower() == "lazy" or i["lazy"] for i in p.images):
        findings.append(finding(
            "no_lazy_loading", "speed", "minor", "Images are not lazy-loaded",
            f"All {len(p.images)} images on the homepage load at once.",
            "Add loading=\"lazy\" to images below the fold."))

    # -- conversion (homepage + contact/booking pages) ------------------------------------------------
    pages = [p] + [parse_html(r.text()) for r in snap.extra_pages if r.ok]
    all_links = [l for pg in pages for l in pg.links]
    hrefs = [l["href"].lower() for l in all_links]
    blob = " ".join(hrefs + [s.lower() for pg in pages for s in pg.scripts + pg.iframes + pg.stylesheets] +
                    [f["action"].lower() for pg in pages for f in pg.forms]) + " " + \
        " ".join(s.lower() for pg in pages for s in pg.inline_scripts)[:600_000]
    has_tel = any(h.startswith("tel:") for h in hrefs)
    has_wa = any(pat in blob for pat in WHATSAPP_PATTERNS)
    widget = next((d for d in BOOKING_DOMAINS if d in blob), None)
    booking_link = next((l for l in all_links if BOOKING_LINK_WORDS.search(l["text"] + " " + l["title"])
                         and l["href"] and not l["href"].lower().startswith(("tel:", "mailto:", "#", "javascript"))
                         ), None)
    forms = [f for pg in pages for f in pg.forms if _is_lead_form(f)]
    booking_form = any(_booking_form(f) for f in forms)
    has_booking = bool(widget or booking_link or booking_form)
    metrics.update(has_tel=has_tel, has_whatsapp=has_wa, has_booking=has_booking, has_form=bool(forms))
    if widget:
        metrics["booking_widget"] = widget.strip("/")
    pages_txt = "homepage" + (" or contact/booking page" if len(pages) > 1 else "")
    if not has_tel:
        findings.append(finding(
            "no_click_to_call", "conversion", "major", "No tap-to-call button",
            f"No tap-to-call (tel:) link on the {pages_txt}; phone visitors must copy the number by hand.",
            "Make every phone number a tel: link and add a sticky 'Call now' button on mobile."))
    if not has_wa:
        sev = "major" if ctx.get("whatsapp_first") else "minor"
        findings.append(finding(
            "no_whatsapp", "conversion", sev, "No WhatsApp button",
            f"No WhatsApp chat link or widget on the {pages_txt}.",
            "Add a floating WhatsApp button (wa.me link) with a pre-filled first message."))
    if ctx.get("booking_niche"):
        if not has_booking:
            findings.append(finding(
                "no_online_booking", "conversion", "major", "No online booking",
                f"No booking widget, 'Book' link or appointment form on the {pages_txt}.",
                "Add online booking (e.g. a scheduling widget) with a 'Book now' button above the fold."))
    elif not forms and not has_booking:
        findings.append(finding(
            "no_lead_form", "conversion", "major", "No quote or contact form",
            f"No quote request or contact form on the {pages_txt}.",
            "Add a short 'Get a free quote' form (name, phone, job details) on every page."))

    # -- local SEO -----------------------------------------------------------------------------------
    types = local_schema_types(p)
    metrics["has_local_schema"] = bool(types)
    if types:
        metrics["schema_types"] = sorted(set(types))[:5]
    else:
        findings.append(finding(
            "no_local_schema", "local_seo", "major", "No LocalBusiness data for Google",
            "No LocalBusiness structured data (schema.org JSON-LD) on the homepage.",
            "Add LocalBusiness JSON-LD with name, address, phone, hours, geo and the Google Business link."))
    if not p.title:
        findings.append(finding(
            "missing_title", "local_seo", "major", "Homepage has no title",
            "The homepage has no <title>, so Google shows a generic or empty headline.",
            "Write a title like '<Service> in <City> | <Business name>'."))
    else:
        names = [n.lower() for n in ctx.get("city_names", []) if n]
        heading = (p.title + " " + " ".join(p.h1)).lower()
        if names and not any(n in heading for n in names):
            findings.append(finding(
                "title_missing_city", "local_seo", "minor", "Title and heading don't mention the city",
                f"The page title \"{p.title[:80]}\" and main heading don't mention {ctx.get('city')}.",
                "Put the service and city in the title and H1 (e.g. 'Dentist in Dubai Marina')."))
    if not p.metas.get("description", "").strip():
        findings.append(finding(
            "missing_meta_description", "local_seo", "minor", "No meta description",
            "The homepage has no meta description, so Google picks a random snippet.",
            "Write a 150-character description with the service, city and a reason to click."))
    if not p.h1:
        findings.append(finding(
            "missing_h1", "local_seo", "minor", "No main heading",
            "The homepage has no H1 heading.",
            "Add one H1 that says what the business does and where."))
    if not any(pat in blob for pat in MAPS_PATTERNS):
        findings.append(finding(
            "no_maps_link", "local_seo", "minor", "No map or Google Maps link",
            f"No Google Maps link or embedded map on the {pages_txt}.",
            "Embed the Google Business map and link 'Get directions'."))
    digits = re.sub(r"\D", "", (lead.get("phone") or "").translate(ARABIC_DIGITS))
    if len(digits) >= 7:
        page_digits = re.sub(r"\D", "", (" ".join(pg.text for pg in pages) + " " + " ".join(hrefs))
                             .translate(ARABIC_DIGITS))
        if digits[-8:] not in page_digits:
            findings.append(finding(
                "phone_not_on_site", "local_seo", "minor", "Listing phone number not on the website",
                f"The phone number on the business listing ({lead.get('phone')}) does not appear on the "
                "website.",
                "Use the same name, address and phone everywhere (website, Google Business, directories)."))

    findings.sort(key=lambda f: SEVERITY_ORDER[f["severity"]])
    return result


def listing_is_active(lead: dict) -> bool | None:
    """True / False from the listing's own status field, None when it doesn't say."""
    s = str(lead.get("status") or "").strip().lower().replace(" ", "_")
    if not s:
        return None
    if "closed" in s:
        return False
    return True if s in STATUS_ACTIVE_WORDS else None
