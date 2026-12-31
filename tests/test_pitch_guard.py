"""Tests for the pitch guard (English and Arabic) and the finalize step."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import audit_runner  # noqa: E402
import pitch_guard  # noqa: E402
import render  # noqa: E402


def finding(fid, evidence, sev="major"):
    return {"id": fid, "severity": sev, "category": "x", "title": fid, "evidence": evidence, "fix": ""}


LEAD = {
    "id": "old-smile", "name": "Old Smile Dental", "phone": "+971 4 123 4567", "website": "http://old.example/",
    "score": {"tier": "Hot", "opportunity": 80, "reasons": []},
    "audit": {
        "findings": [
            finding("no_https", "The site only loads over http://, so browsers label it \"Not secure\".", "critical"),
            finding("outdated_copyright", "The footer says \"© 2019 Old Smile\": the newest year shown is 2019."),
            finding("slow_response", "The server took 2.1 seconds to start sending the page when checked."),
            finding("no_whatsapp", "No WhatsApp chat link or widget on the homepage."),
        ],
        "metrics": {"ttfb_ms": 2140, "copyright_year": 2019, "image_count": 13, "page_weight_kb": 3100},
        "notes": [],
    },
}
OTHERS = ["bright dental studio"]


def judge(sentence, lead=LEAD):
    found = {f["id"] for f in lead["audit"]["findings"]}
    years, nums = pitch_guard.evidence_numbers(lead)
    return pitch_guard.judge_sentence(sentence, found, years, nums, OTHERS, lead["name"])


class TestEnglishSentences(unittest.TestCase):
    def test_backed_claims_are_kept_and_cited(self):
        ok, _, cited = judge("Your footer still says © 2019, so the clinic looks closed.")
        self.assertTrue(ok)
        self.assertEqual(cited, ["outdated_copyright"])
        ok, _, cited = judge("Chrome shows \"Not secure\" because the site has no HTTPS.")
        self.assertTrue(ok)
        self.assertIn("no_https", cited)
        self.assertTrue(judge("The homepage took over 2 seconds to start loading when I checked.")[0])
        self.assertTrue(judge("There's no WhatsApp button for patients.")[0])

    def test_invented_flaws_are_removed(self):
        ok, reason, _ = judge("Your site isn't mobile-friendly.")
        self.assertFalse(ok)
        self.assertIn("mobile", reason)
        self.assertFalse(judge("There is no online booking, so patients can't book.")[0])
        self.assertFalse(judge("Your SEO is weak and you don't show up on Google.")[0])

    def test_wrong_numbers_are_removed(self):
        ok, reason, _ = judge("Your footer still says © 2017.")
        self.assertFalse(ok)
        self.assertIn("2017", reason)
        ok, reason, _ = judge("Your site takes 6 seconds to load.")              # no problem word, still checked
        self.assertFalse(ok)
        self.assertIn("6 seconds", reason)
        self.assertTrue(judge("It took 2140 ms to respond, which is slow.")[0])
        self.assertFalse(judge("The page is a heavy 9 MB download.")[0])
        self.assertTrue(judge("The page is a heavy 3 MB download.")[0])

    def test_context_topic_rides_on_a_backed_primary_topic(self):
        self.assertTrue(judge("The site is slow on mobile.")[0])                # speed backs it
        self.assertTrue(judge("There's no WhatsApp button on your mobile site.")[0])

    def test_hype_familiarity_and_other_businesses(self):
        self.assertIn("hype", judge("We guarantee you'll rank #1 on Google.")[1])
        self.assertIn("hype", judge("We can double your bookings in a month.")[1])
        self.assertIn("familiarity", judge("I was a patient of yours last year.")[1])
        self.assertIn("another business", judge("Bright Dental Studio already has this.")[1])

    def test_neutral_sentences_untouched(self):
        for s in ("Hi Old Smile Dental team,", "I build fast, secure websites for clinics in Dubai.",
                  "I found you on Google Maps.", "Shall I send a free 2-minute video?",
                  "Here is my portfolio: https://studio.example/work"):
            self.assertTrue(judge(s)[0], s)


class TestNamesAndWording(unittest.TestCase):
    MODERN = {"id": "old-town", "name": "Old Town Dental", "audit": {"findings": [
        finding("no_https", "The site only loads over http://, so browsers label it \"Not secure\".", "critical")],
        "metrics": {}, "notes": []}}

    def test_business_name_is_not_a_claim(self):
        self.assertEqual(judge("Hi Old Town Dental team,", self.MODERN), (True, "", []))
        ok, _, cited = judge("Old Town Dental's site still has no HTTPS.", self.MODERN)
        self.assertTrue(ok)
        self.assertEqual(cited, ["no_https"])

    def test_short_form_of_name_is_not_a_claim(self):
        lead = dict(self.MODERN, name="Old Town Dental Clinic")
        self.assertEqual(judge("Old Town Dental: a quick idea", lead), (True, "", []))

    def test_loads_over_http_is_not_a_speed_claim(self):
        ok, _, cited = judge("It only loads over http://, so Chrome shows \"Not secure\".", self.MODERN)
        self.assertTrue(ok)
        self.assertEqual(cited, ["no_https"])

    def test_sender_name_is_not_a_claim(self):
        found = {"no_https"}
        ok, _, cited = pitch_guard.judge_sentence("Sara from Old School Web Studio here.", found, set(), {}, [],
                                                  "Old Town Dental", ["Old School Web Studio"])
        self.assertEqual((ok, cited), (True, []))


class TestArabicSentences(unittest.TestCase):
    def test_backed_arabic_claims_kept(self):
        self.assertTrue(judge("تذييل الموقع ما زال يعرض © ٢٠١٩.")[0])
        self.assertTrue(judge("الموقع لا يحتوي على زر واتساب.")[0])
        self.assertTrue(judge("الموقع غير آمن لأنه يعمل عبر http فقط.")[0])

    def test_invented_arabic_claims_removed(self):
        ok, reason, _ = judge("الموقع غير متوافق مع الجوال.")
        self.assertFalse(ok)
        self.assertIn("mobile", reason)
        self.assertFalse(judge("الموقع بطيء ويستغرق ٨ ثوانٍ للتحميل.")[0])
        self.assertFalse(judge("تذييل الموقع ما زال يعرض © ٢٠١٥.")[0])
        self.assertFalse(judge("لا يمكن للمرضى حجز موعد عبر الإنترنت.")[0])

    def test_arabic_hype_and_familiarity(self):
        self.assertFalse(judge("نضمن لكم المركز الأول في جوجل.")[0])
        self.assertFalse(judge("كنت مريضاً في عيادتكم.")[0] and judge("كنت مريض في عيادتكم.")[0])


class TestAppointmentWording(unittest.TestCase):
    """'appointment' / موعد / مواعيد alone is a booking claim; next to an SEO subject it means opening hours."""

    SEO_LEAD = dict(LEAD, audit=dict(LEAD["audit"], findings=LEAD["audit"]["findings"] + [
        finding("no_local_schema", "No LocalBusiness structured data (schema.org JSON-LD) on the homepage.")]))

    def test_schema_sentence_mentioning_hours_is_kept(self):
        ok, _, cited = judge("The site has no LocalBusiness schema, which helps Google show your appointment "
                             "hours.", self.SEO_LEAD)
        self.assertTrue(ok)
        self.assertEqual(cited, ["no_local_schema"])
        ok, _, cited = judge("كما لا يحتوي الموقع على بيانات LocalBusiness المنظمة التي تساعد Google على عرض "
                             "مواعيدكم وموقعكم في نتائج البحث المحلية.", self.SEO_LEAD)
        self.assertTrue(ok)
        self.assertEqual(cited, ["no_local_schema"])

    def test_citation_names_only_the_specific_finding(self):
        lead = dict(self.SEO_LEAD, audit=dict(self.SEO_LEAD["audit"], findings=self.SEO_LEAD["audit"]["findings"] + [
            finding("missing_h1", "The homepage has no H1 heading."),
            finding("no_maps_link", "No Google Maps link or embedded map on the homepage.")]))
        self.assertEqual(judge("Google can't read your hours: there is no LocalBusiness schema.", lead)[2],
                         ["no_local_schema"])
        self.assertEqual(judge("Your SEO is missing basics that Google looks for.", lead)[2],
                         ["missing_h1", "no_local_schema", "no_maps_link"])     # nothing specific named

    def test_appointment_claims_alone_still_need_a_booking_finding(self):
        self.assertFalse(judge("Patients can't make an appointment online.")[0])
        self.assertFalse(judge("Patients cannot schedule a visit without calling.")[0])
        self.assertFalse(judge("لا يمكن للمرضى تحديد موعد دون الاتصال.")[0])

    def test_arabic_tap_to_call_wording_is_cited(self):
        lead = dict(LEAD, audit=dict(LEAD["audit"], findings=LEAD["audit"]["findings"] + [
            finding("no_click_to_call", "No tap-to-call (tel:) link on the homepage.")]))
        ok, _, cited = judge("ولا يوجد رابط اتصال مباشر بلمسة واحدة.", lead)
        self.assertTrue(ok)
        self.assertEqual(cited, ["no_click_to_call"])
        self.assertFalse(judge("ولا يوجد رابط اتصال مباشر بلمسة واحدة.")[0])     # LEAD has no such finding


class TestUmbrellaFindings(unittest.TestCase):
    def test_no_website_backs_feature_claims_but_not_speed(self):
        lead = dict(LEAD, audit={"findings": [finding("no_website", "The business listing shows no website.",
                                                       "critical")], "metrics": {}, "notes": []})
        self.assertTrue(judge("Without a website, patients can't book online.", lead)[0])
        self.assertTrue(judge("لا يوجد موقع، لذلك لا يستطيع المرضى الحجز.", lead)[0])
        self.assertFalse(judge("Your site is slow.", lead)[0])


class TestMessages(unittest.TestCase):
    SENDER = {"name": "Sara", "company": "Studio", "address": "Office 1, Dubai"}

    def test_guard_message_strips_appends_and_reviews(self):
        msg = {"subject": "Old Smile Dental: your footer still says 2019",
               "email": "Hi team,\n\nYour footer still says © 2019. Your site isn't mobile-friendly.\n\nThanks,\nSara",
               "whatsapp": "Hi! Your site has no WhatsApp button. Want a quick video?"}
        v = pitch_guard.guard_message(msg, "en", LEAD, OTHERS, self.SENDER)
        self.assertNotIn("mobile-friendly", v["email"])
        self.assertIn("© 2019", v["email"])
        self.assertIn("won't contact you again", v["email"])
        self.assertIn("Office 1, Dubai", v["email"])
        self.assertIn("Reply STOP", v["whatsapp"])
        self.assertEqual(len(v["stripped"]), 1)
        self.assertEqual(v["needs_review"], [])

    def test_existing_opt_out_not_duplicated(self):
        msg = {"subject": "Hello", "email": "Your footer still says © 2019. Reply \"stop\" to opt out.",
               "whatsapp": "No WhatsApp button on your site. Reply STOP to opt out."}
        v = pitch_guard.guard_message(msg, "en", LEAD, OTHERS, {})
        self.assertEqual(v["appended"], [])

    def test_generic_pitch_and_wrong_language_need_review(self):
        msg = {"subject": "Hi", "email": "We build websites. Interested?", "whatsapp": "We build websites."}
        v = pitch_guard.guard_message(msg, "ar", LEAD, OTHERS, {})
        joined = " ".join(v["needs_review"])
        self.assertIn("cites no verified flaw", joined)
        self.assertIn("mostly not in Arabic", joined)
        self.assertIn("توقف", v["whatsapp"])                    # Arabic opt-out line

    def test_removed_subject_falls_back(self):
        v = pitch_guard.guard_message({"subject": "We guarantee #1 on Google", "email": "", "whatsapp": ""},
                                      "en", LEAD, OTHERS, {})
        self.assertEqual(v["subject"], "Old Smile Dental: a quick idea for your website")
        self.assertTrue(any("subject" in r for r in v["needs_review"]))


class TestVerifyAndFinalize(unittest.TestCase):
    def audit_doc(self):
        skip = {"id": "bright-dental-studio", "name": "Bright Dental Studio", "website": "https://b.example/",
                "score": {"tier": "Skip", "opportunity": 0, "reasons": ["Website is already in good shape."]},
                "audit": {"findings": [], "metrics": {}, "notes": []}}
        warm = {"id": "quiet-clinic", "name": "Quiet Clinic", "website": "https://q.example/",
                "score": {"tier": "Warm", "opportunity": 20, "reasons": []},
                "audit": {"findings": [finding("no_whatsapp", "No WhatsApp chat link.")], "metrics": {}, "notes": []}}
        return {"generated_at": "2026-12-31T00:00:00+00:00",
                "query": {"niche": "dentists", "city": "Dubai", "suggested_lang": "both"},
                "leads": [LEAD, warm, skip]}

    def test_verify_reports_unknown_missing_skipped_and_missing_language(self):
        doc = {"pitches": [
            {"lead_id": "old-smile", "en": {"subject": "Hi", "email": "Your footer still says © 2019.",
                                            "whatsapp": "No WhatsApp button."}},
            {"lead_id": "bright-dental-studio", "en": {"subject": "x", "email": "x", "whatsapp": "x"}},
            {"lead_id": "nope", "en": {}},
        ]}
        rep = pitch_guard.verify_pitches(doc, self.audit_doc(), ["en", "ar"])
        self.assertIn("unknown lead_id 'nope'", rep["errors"][0])
        self.assertIn("Quiet Clinic", rep["missing"][0])
        self.assertIn("Skip", rep["skipped"][0])
        self.assertIn("no 'ar' version", rep["pitches"]["old-smile"]["ar"]["needs_review"][0])

    def test_finalize_writes_bundle(self):
        pitches = {"lang": "en", "sender": {"address": "Office 1, Dubai"}, "pitches": [
            {"lead_id": "old-smile", "en": {"subject": "Old Smile Dental: footer says 2019",
                                            "email": "Hi,\n\nYour footer still says © 2019.\n\nSara",
                                            "whatsapp": "Hi, your site has no WhatsApp button."}}]}
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            summary = audit_runner.finalize(self.audit_doc(), pitches, out)
            self.assertEqual(summary["langs"], ["en"])
            table = (out / "Leads-Dentists-Dubai.md").read_text(encoding="utf-8")
            self.assertIn("| 1 | [Old Smile Dental](http://old.example/) | 🔥 Hot", table)
            self.assertIn("pitches/Old-Smile-Dental.md", table)
            pitch = (out / "pitches" / "Old-Smile-Dental.md").read_text(encoding="utf-8")
            self.assertIn("wa.me/97141234567", pitch)
            self.assertIn("outdated_copyright", pitch)
            report = json.loads((out / "Pitch-Report.json").read_text(encoding="utf-8"))
            self.assertIn("old-smile", report["pitches"])
            self.assertTrue((out / "Audit-Evidence.json").is_file())
            self.assertIn("Quiet Clinic (Warm) has no pitch", summary["missing"][0])

    def test_finalize_without_pitches_and_bad_lang(self):
        with tempfile.TemporaryDirectory() as tmp:
            summary = audit_runner.finalize(self.audit_doc(), None, Path(tmp))
            self.assertNotIn("stripped", summary)
            with self.assertRaises(audit_runner.InputError):
                audit_runner.finalize(self.audit_doc(), {"pitches": []}, Path(tmp), "fr")

    def test_strict_exit(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = Path(tmp) / "audit.json"
            p = Path(tmp) / "pitches.json"
            a.write_text(json.dumps(self.audit_doc()), encoding="utf-8")
            p.write_text(json.dumps({"lang": "en", "pitches": [{"lead_id": "old-smile", "en": {
                "subject": "x", "email": "Your site isn't mobile-friendly.", "whatsapp": "x"}}]}), encoding="utf-8")
            args = ["finalize", "--audit", str(a), "--pitches", str(p), "--out-dir", str(Path(tmp) / "o")]
            import contextlib
            import io
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(audit_runner.main(args), 0)
                self.assertEqual(audit_runner.main(args + ["--strict-exit"]), 3)


class TestRenderHelpers(unittest.TestCase):
    def test_wa_link_needs_international_number(self):
        self.assertEqual(render.wa_link({"phone": "04 123 4567"}, "hi"), "")
        self.assertTrue(render.wa_link({"phone": "+971 4 123 4567"}, "hi there").startswith(
            "https://wa.me/97141234567?text=hi%20there"))
        self.assertTrue(render.wa_link({"whatsapp": "00971501234567"}, "x").startswith("https://wa.me/971501234567"))

    def test_slug_and_cells(self):
        self.assertEqual(render.slugify("عيادة صحارى", "lead-01"), "lead-01")
        self.assertEqual(render.title_slug("dentists in dubai"), "Dentists-In-Dubai")
        self.assertEqual(render.md_cell("a|b\nc"), "a\\|b c")


if __name__ == "__main__":
    unittest.main()
