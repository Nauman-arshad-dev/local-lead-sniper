"""
Pitch guard: every claim a pitch makes about a business's website must be backed by that lead's audit.

How a sentence is judged (English and Arabic alike):
1. URLs and email addresses are blanked out first (the sender's own https:// link is not a claim).
2. A sentence is a *claim* when it names a website topic (security, copyright, outdated, mobile, speed,
   tap-to-call, WhatsApp, booking, form, Google/SEO, site down, no website, placeholder) AND contains a
   problem cue ("no", "missing", "still", "slow", "isn't", "لا", "بدون", "قديم", "بطيء" ...) or quotes a
   year or a measurement ("takes 6 seconds to load" is a claim even without a problem word).
3. Every *primary* topic a claim names must match a finding in that lead's audit. The context topics
   (mobile, Google/SEO) must match only when the claim names no primary topic, so "slow on mobile" is
   backed by a slow_response finding alone.
4. Every year, and every number with a unit (seconds, ms, MB, KB, %, days, images) in a claim must match
   the audit's evidence (years exactly, measurements within 15%).
5. Any sentence with a guarantee / hype, invented familiarity ("I was a patient"), or another lead's
   business name is deleted, claim or not.

Deleted sentences are reported, never silently dropped. Opt-out lines (and the sender's postal address)
are appended when missing, as outreach rules require.
"""

from __future__ import annotations

import re

ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹٫", "01234567890123456789.")
ARABIC_MARKS = re.compile(r"[ً-ْـ]")       # harakat and tatweel
ARABIC_LETTER = re.compile(r"[؀-ۿ]")
LATIN_LETTER = re.compile(r"[A-Za-z]")
URL_RE = re.compile(r"(https?://\S+|www\.\S+|\b[\w.+-]+@[\w-]+\.[\w.-]+\b|\b[\w-]+\.(?:com|net|org|ae|sa|io|co)"
                    r"(?:/\S*)?\b)", re.I)

PRIMARY = {
    "security": (r"\bhttps?\b|\bssl\b|\btls\b|secur|padlock|certificate|آمن|أمان|الأمان|شهادة|التشفير",
                 {"no_https", "no_https_redirect", "ssl_invalid", "ssl_expiring", "mixed_content"}),
    "copyright": (r"copyright|©|\(c\)|footer|حقوق|تذييل",
                  {"outdated_copyright"}),
    "outdated": (r"outdated|out of date|old[- ]fashioned|\bdated\b|\bold\b|legacy|jquery|\bflash\b|قديم|متقادم",
                 {"outdated_copyright", "legacy_tech", "stale_last_modified"}),
    "speed": (r"\bslow|speed|seconds|\bsecs?\b|heavy|\bmb\b|megabyte|image size|load time|loading time|"
              r"oversized|بطيء|بطء|سرعة|ثوان|ثانية|ميغابايت|ميجابايت|وقت التحميل",
              {"slow_response", "heavy_page", "heavy_images", "no_lazy_loading"}),
    "call": (r"tap[- ]to[- ]call|click[- ]to[- ]call|call button|tap (the|your) number|زر الاتصال|"
             r"الاتصال المباشر|اتصال مباشر|اتصال بنقرة|الاتصال بنقرة|اتصال بلمسة|الاتصال بلمسة",
             {"no_click_to_call"}),
    "whatsapp": (r"whats\s?app|واتساب|واتس اب|الواتس",
                 {"no_whatsapp"}),
    "booking": (r"\bbook(ing|ed|s)?\b|online appointment|appointments? online|reserv|schedul(e|ing) online|"
                r"حجز|احجز|الحجز",
                {"no_online_booking"}),
    "form": (r"\bforms?\b|quote request|request a quote|نموذج|استمارة",
             {"no_lead_form", "no_online_booking"}),
    "down": (r"\bdown\b|doesn't load|does not load|won't load|not loading|offline|error page|لا يعمل|لا يفتح|"
             r"معطل|لا يظهر",
             {"site_down"}),
    "no_site": (r"no website|don't have a website|do not have a website|without a website|لا يوجد موقع|"
                r"ليس لديكم موقع|بدون موقع",
                {"no_website"}),
    "placeholder": (r"coming soon|under construction|placeholder|قريباً|تحت الإنشاء",
                    {"placeholder_site"}),
    "parked": (r"parked|for sale|domain (has )?expired|انتهى النطاق|النطاق للبيع",
               {"parked_domain"}),
}
CONTEXT = {
    "mobile": (r"mobile|smartphone|phone screen|on (a |your )?phone|responsive|pinch|zoom|sideways|الجوال|"
               r"الهاتف المحمول|الموبايل|شاشة الهاتف|الهواتف",
               {"no_viewport", "fixed_viewport", "fixed_width_layout"}),
    "seo": (r"\bgoogle\b|\bseo\b|search results|structured data|schema|meta description|title tag|\bmaps?\b|"
            r"directions|جوجل|قوقل|غوغل|محركات البحث|نتائج البحث|الخريطة|خرائط",
            {"no_local_schema", "title_missing_city", "missing_meta_description", "missing_title",
             "missing_h1", "no_maps_link", "phone_not_on_site"}),
}
CUES = re.compile(
    r"\b(no|not|n't|missing|without|lacks?|lacking|outdated|out of date|old|still|only|slow|slower|expired?|"
    r"expiring|expires|broken|hard|harder|difficult|can't|cannot|unable|isn't|aren't|doesn't|don't|won't|"
    r"never|fails?|failing|warning|error|issue|problem|dated|heavy|zoomed|tiny|insecure|unsafe|lost|losing)\b"
    r"|n't\b|لا |لا$|ليس|ليست|غير|بدون|يفتقد|تفتقد|ينقص|قديم|بطيء|بطء|منتهي|تنتهي|ينتهي|مشكلة|خطأ|تحذير|صعب|"
    r"ما زال|ما زالت|لازال|لا يزال|لا تزال|فقط|يصعب|يخسر|تخسر|تفقد|يفقد", re.I)
HYPE = re.compile(
    r"guarantee|guaranteed|\b#\s?1\b|number one on google|first page of google|top of google|rank (you )?#?1|"
    r"\b(double|triple|10x|5x|3x)\b.{0,25}\b(bookings|sales|leads|customers|patients|clients|revenue)|"
    r"\b100\s?%|overnight|risk[- ]free|نضمن|ضمان|مضمون|الصفحة الأولى في جوجل|المركز الأول|مضاعفة",
    re.I)
FAMILIARITY = re.compile(
    r"\bI (was|am|'m) (a |one of your )?(patient|customer|client|member|regular)|\bmy (friend|wife|husband|"
    r"family|colleague|neighbou?r)\b.{0,40}\b(recommended|told|visited|goes|went)|\bI (visited|went to) your|"
    r"\bas a (loyal )?(customer|patient|member)|كنت (مريض|عميل|زبون)|أنا (مريض|عميل|زبون)|صديقي|زرت (عيادتكم|"
    r"محلكم|ناديكم)", re.I)
OPT_OUT = {
    "en": re.compile(r"unsubscribe|opt[- ]out|reply\s+(with\s+)?[\"'“]?(stop|no|remove)\b|not interested|"
                     r"won't (contact|email|message|bother) you again|rather not hear", re.I),
    "ar": re.compile(r"إلغاء الاشتراك|توقف|لا ترغب|لا ترغبون|لن أتواصل|لن نتواصل|لن أراسل|لن أزعج"),
}
OPT_OUT_LINE = {
    "en": {"email": "If you'd rather not hear from me, just reply \"no\" and I won't contact you again.",
           "whatsapp": "(Reply STOP and I won't message again.)"},
    "ar": {"email": "إذا كنتم لا ترغبون في تلقي رسائل مني، يكفي الرد بكلمة \"لا\" ولن أتواصل معكم مرة أخرى.",
           "whatsapp": "(ردّوا بكلمة \"توقف\" ولن أراسلكم مجدداً.)"},
}
UNIT_RE = re.compile(
    r"(\d+(?:[.,]\d+)?)\s*(ms|milliseconds?|seconds?|secs?|s\b|mb\b|megabytes?|kb\b|kilobytes?|%|days?\b|"
    r"images?|photos?|files?|ثوان[يٍ]?|ثانية|ميغابايت|ميجابايت|كيلوبايت|يوم|أيام|صور[ةه]?)", re.I)
YEAR_RE = re.compile(r"(?<!\d)(?<!\d\.)(199\d|20\d\d)(?!\d)(?!\.\d)")
SENTENCE_SPLIT = re.compile(r"(?<=[.!?؟])\s+(?=\S)")

LIMITS = {"subject_chars": 70, "email_words": 200, "whatsapp_chars": 700}


def _norm(text: str) -> str:
    return ARABIC_MARKS.sub("", (text or "").translate(ARABIC_DIGITS))


def unit_class(unit: str) -> str:
    u = unit.lower()
    if u in ("ms", "millisecond", "milliseconds"):
        return "ms"
    if u.startswith(("sec", "ثان", "ثوان")) or u == "s":
        return "seconds"
    if u.startswith(("mb", "mega", "ميغا", "ميجا")):
        return "mb"
    if u.startswith(("kb", "kilo", "كيلو")):
        return "kb"
    if u.startswith(("day", "يوم", "أيام")):
        return "days"
    if u == "%":
        return "percent"
    return "count"            # images, photos, files, صور


def evidence_numbers(audit_lead: dict) -> tuple[set[int], dict[str, list[float]]]:
    """Years, and measured numbers by unit (seconds, mb, days, count...), that a pitch may quote."""
    audit = audit_lead.get("audit", {})
    texts = [_norm(f.get("evidence", "") + " " + f.get("title", "")) for f in audit.get("findings", [])]
    years = {int(y) for t in texts for y in YEAR_RE.findall(t)}
    nums: dict[str, list[float]] = {}
    for t in texts:
        for m in UNIT_RE.finditer(t):
            nums.setdefault(unit_class(m.group(2)), []).append(float(m.group(1).replace(",", ".")))
        for m in re.finditer(r"(?:all|كل)\s+(\d+)", t, re.I):
            nums.setdefault("count", []).append(float(m.group(1)))
    m = audit.get("metrics", {})
    if m.get("copyright_year"):
        years.add(int(m["copyright_year"]))
    if m.get("ttfb_ms") is not None:
        nums.setdefault("seconds", []).append(round(m["ttfb_ms"] / 1000, 1))
    if m.get("page_weight_kb"):
        nums.setdefault("mb", []).append(round(m["page_weight_kb"] / 1024, 1))
    if m.get("image_count") is not None:
        nums.setdefault("count", []).append(m["image_count"])
    if m.get("ssl_days_left") is not None:
        nums.setdefault("days", []).append(m["ssl_days_left"])
    return years, nums


def _close(value: float, allowed: list[float]) -> bool:
    return any(abs(value - a) <= max(0.15, 0.15 * abs(a)) for a in allowed)


# When a sentence names one specific item, cite just that finding rather than every finding of its topic.
SPECIFIC = [
    (re.compile(r"schema|structured data|localbusiness|البيانات المنظمة|بيانات .{0,20}المنظمة", re.I),
     {"no_local_schema"}),
    (re.compile(r"meta description|snippet|الوصف التعريفي|وصف الصفحة", re.I), {"missing_meta_description"}),
    (re.compile(r"\bh1\b|main heading|headline|العنوان الرئيسي", re.I), {"missing_h1"}),
    (re.compile(r"\bmaps?\b|directions|الخريطة|خرائط", re.I), {"no_maps_link"}),
    (re.compile(r"title tag|page title|عنوان الصفحة", re.I), {"missing_title", "title_missing_city"}),
]


def _narrow(sentence: str, hits: list[str]) -> list[str]:
    named = set().union(*(flaws for rx, flaws in SPECIFIC if rx.search(sentence)))
    narrowed = [h for h in hits if h in named]
    return narrowed or hits


# Words that mean "booking" only when nothing else in the sentence is the subject: "Google can show your
# appointment hours" (موعد/مواعيد also means opening times) is an SEO sentence, not a booking claim.
SOFT_BOOKING = re.compile(r"appointment|schedul|موعد|مواعيد", re.I)


def _topics(sentence: str) -> tuple[dict, dict]:
    prim = {k: v[1] for k, v in PRIMARY.items() if re.search(v[0], sentence, re.I)}
    ctx = {k: v[1] for k, v in CONTEXT.items() if re.search(v[0], sentence, re.I)}
    if not prim and not ctx and SOFT_BOOKING.search(sentence):
        prim["booking"] = PRIMARY["booking"][1]
    return prim, ctx


# A lead with no working site at all lacks every on-site feature, so these claims are true for it.
UMBRELLA = {"no_website", "placeholder_site", "site_down", "parked_domain"}
IMPLIED_BY_UMBRELLA = {"no_click_to_call", "no_whatsapp", "no_online_booking", "no_lead_form", "no_local_schema",
                       "missing_title", "missing_meta_description", "missing_h1", "no_maps_link"}


def _blank_names(text: str, names: list[str]) -> str:
    """Remove the business's own name and the sender's names, so "Old Smile Dental" isn't an 'old' claim."""
    for name in sorted({n for n in names if n and len(n) >= 3}, key=len, reverse=True):
        text = re.sub(re.escape(_norm(name)), " ", text, flags=re.I)
    return text


def judge_sentence(sentence: str, found: set[str], years: set[int], nums: dict[str, list[float]],
                   other_names: list[str], own_name: str, safe_names: list[str] | None = None
                   ) -> tuple[bool, str, list[str]]:
    """(keep, reason_if_deleted, flaw_ids_it_cites). safe_names: the sender's name/company, never claims."""
    plain = _norm(URL_RE.sub(" ", sentence))
    low = plain.lower()
    if HYPE.search(plain):
        return False, "guarantee or hype claim", []
    if FAMILIARITY.search(plain):
        return False, "invented personal familiarity with the business", []
    own = own_name.lower()
    for name in other_names:
        if name and name in low and name not in own:
            return False, f"mentions another business ({name})", []
    if found & UMBRELLA:
        found = found | IMPLIED_BY_UMBRELLA
    words = own_name.split()
    variants = [" ".join(words[:k]) for k in range(2, len(words))]        # "Old Smile Dental Clinic" -> "Old Smile"...
    plain = _blank_names(plain, [own_name] + variants + list(safe_names or []))
    prim, ctx = _topics(plain)
    measured = bool(YEAR_RE.search(plain) or UNIT_RE.search(plain))
    if not (prim or ctx) or not (CUES.search(plain) or measured):
        return True, "", []
    required = prim if prim else ctx
    cited: list[str] = []
    for topic, flaws in required.items():
        hit = sorted(flaws & found)
        if not hit:
            return False, f"claims a {topic} problem the audit did not find", []
        cited += _narrow(plain, hit)
    for topic, flaws in ctx.items():
        cited += _narrow(plain, sorted(flaws & found))
    for y in YEAR_RE.findall(plain):
        if int(y) not in years:
            return False, f"quotes the year {y}, which is not in the audit evidence", []
    for m in UNIT_RE.finditer(plain):
        value = float(m.group(1).replace(",", "."))
        cls = unit_class(m.group(2))
        if cls == "ms":
            ok = _close(value / 1000, nums.get("seconds", []))
        elif cls == "kb":
            ok = _close(value / 1024, nums.get("mb", [])) or _close(value, nums.get("kb", []))
        else:
            ok = _close(value, nums.get(cls, []))
        if not ok:
            return False, f"quotes \"{m.group(0).strip()}\", which does not match the audit's measurements", []
    return True, "", sorted(set(cited))


def guard_text(text: str, found: set[str], years: set[int], nums: dict, other_names: list[str],
               own_name: str, safe_names: list[str] | None = None) -> dict:
    kept_lines, stripped, claims = [], [], []
    for line in (text or "").replace("\r\n", "\n").split("\n"):
        if not line.strip():
            kept_lines.append("")
            continue
        parts = [s for s in SENTENCE_SPLIT.split(line.strip()) if s.strip()]
        keep = []
        for s in parts:
            ok, reason, cited = judge_sentence(s, found, years, nums, other_names, own_name, safe_names)
            if ok:
                keep.append(s)
                if cited:
                    claims.append({"sentence": s, "flaws": cited})
            else:
                stripped.append({"sentence": s, "reason": reason})
        if keep:
            kept_lines.append(" ".join(keep))
    out = re.sub(r"\n{3,}", "\n\n", "\n".join(kept_lines)).strip()
    return {"text": out, "stripped": stripped, "claims": claims}


def arabic_ratio(text: str) -> float:
    a = len(ARABIC_LETTER.findall(text or ""))
    latin = len(LATIN_LETTER.findall(URL_RE.sub(" ", text or "")))
    return a / (a + latin) if (a + latin) else 0.0


def guard_message(msg: dict, lang: str, lead: dict, other_names: list[str], sender: dict) -> dict:
    """Check one language version {subject, email, whatsapp} of a pitch."""
    found = {f["id"] for f in lead.get("audit", {}).get("findings", [])}
    years, nums = evidence_numbers(lead)
    own = lead.get("name", "")
    review: list[str] = []
    appended: list[str] = []
    result = {"lang": lang}

    safe = [str((sender or {}).get(k, "")) for k in ("name", "company")]
    subj = guard_text(str(msg.get("subject", "")).replace("\n", " "), found, years, nums, other_names, own, safe)
    email = guard_text(str(msg.get("email", "")), found, years, nums, other_names, own, safe)
    wa = guard_text(str(msg.get("whatsapp", "")), found, years, nums, other_names, own, safe)

    subject = subj["text"]
    if not subject:
        subject = (f"{own}: فكرة سريعة لموقعكم" if lang == "ar" else f"{own}: a quick idea for your website")
        review.append("subject was empty or removed; a neutral subject was used")
    if len(subject) > LIMITS["subject_chars"]:
        review.append(f"subject is {len(subject)} characters (keep it under {LIMITS['subject_chars']})")

    body = email["text"]
    if body:
        if not OPT_OUT[lang].search(body):
            body += "\n\n" + OPT_OUT_LINE[lang]["email"]
            appended.append("email opt-out line")
        addr = (sender or {}).get("address", "").strip()
        if addr and addr not in body:
            body += "\n" + addr
            appended.append("sender postal address")
        words = len(email["text"].split())
        if words > LIMITS["email_words"]:
            review.append(f"email is {words} words (aim for 80-150)")
    else:
        review.append("email body is empty after verification")

    whatsapp = wa["text"]
    if whatsapp:
        if not OPT_OUT[lang].search(whatsapp):
            whatsapp += " " + OPT_OUT_LINE[lang]["whatsapp"]
            appended.append("WhatsApp opt-out line")
        if len(wa["text"]) > LIMITS["whatsapp_chars"]:
            review.append(f"WhatsApp message is {len(wa['text'])} characters (keep it under 500)")
    else:
        review.append("WhatsApp message is empty after verification")

    for label, text in (("email", email["text"]), ("whatsapp", wa["text"])):
        if not text:
            continue
        ratio = arabic_ratio(text)
        if lang == "ar" and ratio < 0.5:
            review.append(f"the Arabic {label} is mostly not in Arabic")
        if lang == "en" and ratio > 0.2:
            review.append(f"the English {label} contains a lot of Arabic text")

    claims = subj["claims"] + email["claims"] + wa["claims"]
    if not claims and lead.get("audit", {}).get("findings"):
        review.append("the pitch cites no verified flaw: reference at least one finding with its evidence")

    result.update(subject=subject, email=body, whatsapp=whatsapp,
                  stripped=[dict(s, field="subject") for s in subj["stripped"]] +
                  [dict(s, field="email") for s in email["stripped"]] +
                  [dict(s, field="whatsapp") for s in wa["stripped"]],
                  claims=claims, appended=appended, needs_review=review)
    return result


def verify_pitches(pitches_doc: dict, audit_doc: dict, langs: list[str]) -> dict:
    """Check every pitch against the audit. Returns {pitches: {lead_id: {...}}, errors, missing, skipped}."""
    leads = {l["id"]: l for l in audit_doc.get("leads", [])}
    names = {lid: re.sub(r"\s+", " ", _norm(l.get("name", "")).lower()).strip() for lid, l in leads.items()}
    sender = pitches_doc.get("sender", {}) or {}
    out = {"pitches": {}, "errors": [], "missing": [], "skipped": []}
    seen = set()
    for item in pitches_doc.get("pitches", []):
        lid = str(item.get("lead_id", "")).strip()
        if lid not in leads:
            out["errors"].append(f"pitch for unknown lead_id '{lid}' (ids are listed in audit.json)")
            continue
        seen.add(lid)
        lead = leads[lid]
        if lead.get("score", {}).get("tier") == "Skip":
            out["skipped"].append(f"{lead['name']}: lead is Skip, so its pitch was not rendered")
            continue
        others = [n for k, n in names.items() if k != lid and len(n) >= 5]
        versions = {}
        for lang in langs:
            msg = item.get(lang)
            if not isinstance(msg, dict):
                versions[lang] = {"lang": lang, "subject": "", "email": "", "whatsapp": "", "stripped": [],
                                  "claims": [], "appended": [],
                                  "needs_review": [f"no '{lang}' version was written"]}
                continue
            versions[lang] = guard_message(msg, lang, lead, others, sender)
        out["pitches"][lid] = versions
    for lid, lead in leads.items():
        if lead.get("score", {}).get("tier") in ("Hot", "Warm") and lid not in seen:
            out["missing"].append(f"{lead['name']} ({lead['score']['tier']}) has no pitch")
    return out
