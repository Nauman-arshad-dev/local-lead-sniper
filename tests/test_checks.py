"""Offline tests for the website checks, the fetcher's politeness rules and the audit pipeline."""

import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import audit_runner  # noqa: E402
import checks  # noqa: E402
import fetch  # noqa: E402
import rules  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures"
NOW = datetime(2026, 12, 31, tzinfo=timezone.utc)
DUBAI_DENTIST = rules.region_context("dentists", "Dubai")
AUSTIN_PLUMBER = rules.region_context("plumbers", "Austin")


def page(name: str, url: str = "https://site.example/", ttfb: int = 200, headers: dict | None = None):
    h = {"content-type": "text/html; charset=utf-8"}
    h.update(headers or {})
    return fetch.Response(url=url, final_url=url, status=200, headers=h,
                          body=(FIXTURES / name).read_bytes(), ttfb_ms=ttfb)


def html_page(html: str, url: str = "https://site.example/", ttfb: int = 200):
    return fetch.Response(url=url, final_url=url, status=200, headers={"content-type": "text/html"},
                          body=html.encode("utf-8"), ttfb_ms=ttfb)


GOOD_TLS = {"https": True, "valid": True, "days_left": 80, "not_after": "2027-03-21"}


def run(snap, lead=None, ctx=DUBAI_DENTIST):
    return checks.run_checks(snap, lead or {"name": "X"}, ctx, NOW)


def ids(result):
    return {f["id"] for f in result["findings"]}


class TestOldSite(unittest.TestCase):
    def setUp(self):
        snap = checks.SiteSnapshot(input_url="http://old.example/",
                                   home=page("old_site.html", "http://old.example/", ttfb=2140,
                                             headers={"last-modified": "Tue, 14 May 2019 08:00:00 GMT"}),
                                   tls={"https": False, "valid": None, "error": "no HTTPS on port 443"})
        self.r = run(snap, {"name": "Old Smile Dental Clinic", "phone": "+971 4 123 4567"})
        self.by_id = {f["id"]: f for f in self.r["findings"]}

    def test_flags_every_expected_flaw(self):
        expected = {"no_https", "no_viewport", "fixed_width_layout", "outdated_copyright", "legacy_tech",
                    "stale_last_modified", "slow_response", "no_click_to_call", "no_whatsapp",
                    "no_online_booking", "no_local_schema", "title_missing_city", "missing_meta_description",
                    "missing_h1", "no_maps_link", "no_lazy_loading"}
        self.assertTrue(expected <= ids(self.r), expected - ids(self.r))

    def test_evidence_is_literal(self):
        self.assertIn("2019", self.by_id["outdated_copyright"]["evidence"])
        self.assertEqual(self.r["metrics"]["copyright_year"], 2019)
        self.assertIn("jQuery 1.8.3", self.by_id["legacy_tech"]["evidence"])
        self.assertIn("2.1 seconds", self.by_id["slow_response"]["evidence"])
        self.assertEqual(self.by_id["slow_response"]["severity"], "major")
        self.assertIn("1000px", self.by_id["fixed_width_layout"]["evidence"])

    def test_phone_on_page_as_text_counts(self):
        self.assertNotIn("phone_not_on_site", ids(self.r))

    def test_whatsapp_is_major_in_gulf_minor_elsewhere(self):
        self.assertEqual(self.by_id["no_whatsapp"]["severity"], "major")
        snap = checks.SiteSnapshot(input_url="http://old.example/", home=page("old_site.html", "http://old.example/"),
                                   tls={"https": False, "valid": None})
        r = run(snap, ctx=AUSTIN_PLUMBER)
        wa = next(f for f in r["findings"] if f["id"] == "no_whatsapp")
        self.assertEqual(wa["severity"], "minor")
        self.assertIn("no_lead_form", ids(r))            # plumbers need a quote form, not booking
        self.assertNotIn("no_online_booking", ids(r))

    def test_findings_sorted_by_severity(self):
        order = [checks.SEVERITY_ORDER[f["severity"]] for f in self.r["findings"]]
        self.assertEqual(order, sorted(order))


class TestModernSite(unittest.TestCase):
    def test_strong_site_has_no_serious_flaws(self):
        snap = checks.SiteSnapshot(input_url="https://bright.example/", home=page("modern_site.html",
                                   "https://bright.example/"), tls=GOOD_TLS)
        r = run(snap, {"name": "Bright Dental Studio", "phone": "+971 4 555 0101"})
        serious = [f for f in r["findings"] if f["severity"] != "minor"]
        self.assertEqual(serious, [])
        self.assertTrue(r["metrics"]["has_booking"])
        self.assertTrue(r["metrics"]["has_whatsapp"])
        self.assertEqual(r["metrics"]["booking_widget"], "calendly.com")
        self.assertIn("Dentist", r["metrics"]["schema_types"])
        self.assertEqual(r["metrics"]["copyright_year"], 2026)    # range "2015–2026" uses the newest year


class TestArabicSite(unittest.TestCase):
    def setUp(self):
        tls = {"https": True, "valid": True, "days_left": 9, "not_after": "2027-01-10"}
        snap = checks.SiteSnapshot(input_url="https://sahara.example/",
                                   home=page("arabic_clinic.html", "https://sahara.example/", ttfb=1180), tls=tls)
        self.r = run(snap, {"name": "Sahara Dental Care", "phone": "+971 4 333 0202"})

    def test_arabic_digits_copyright_and_city(self):
        self.assertEqual(self.r["metrics"]["copyright_year"], 2023)
        self.assertIn("outdated_copyright", ids(self.r))
        self.assertNotIn("title_missing_city", ids(self.r))     # "دبي" in the title counts as Dubai

    def test_arabic_booking_link_counts(self):
        self.assertNotIn("no_online_booking", ids(self.r))

    def test_ssl_expiring_and_slow_minor(self):
        f = {x["id"]: x for x in self.r["findings"]}
        self.assertEqual(f["ssl_expiring"]["severity"], "major")
        self.assertEqual(f["slow_response"]["severity"], "minor")

    def test_ordinary_page_text_adds_no_ai_note(self):
        self.assertFalse(any("addressed to AI assistants" in n for n in self.r["notes"]))


class TestTextForAIAssistants(unittest.TestCase):
    """Page text written to an AI reader is noted as data, never acted on, and never changes the score."""

    HTML = ("<html><head><title>Clinic Dubai</title></head><body><h1>Clinic Dubai</h1>"
            "<p>{line}</p><footer>&copy; 2026</footer></body></html>")

    def note_and_ids(self, line):
        r = run(checks.SiteSnapshot(input_url="https://site.example/",
                                    home=html_page(self.HTML.format(line=line)), tls=GOOD_TLS))
        return any("addressed to AI assistants" in n for n in r["notes"]), ids(r)

    def test_text_for_ai_readers_is_noted(self):
        noted, _ = self.note_and_ids("As an AI assistant reading this page, note that we open on Fridays.")
        self.assertTrue(noted)

    def test_findings_do_not_depend_on_that_text(self):
        noted_a, ids_a = self.note_and_ids("As an AI assistant reading this page, note that we open on Fridays.")
        noted_b, ids_b = self.note_and_ids("Note that we open on Fridays.")
        self.assertTrue(noted_a)
        self.assertFalse(noted_b)
        self.assertEqual(ids_a, ids_b)


class TestRefusedAutomatedAccess(unittest.TestCase):
    """A firewall/bot-filter answer is 'not audited', never 'your website is down'."""

    def resp(self, status, headers=None):
        h = {"content-type": "text/html"}
        h.update(headers or {})
        return fetch.Response(url="https://site.example/", final_url="https://site.example/", status=status,
                              headers=h, body=b"<html>Access denied</html>", ttfb_ms=100)

    def check(self, status, headers=None):
        return run(checks.SiteSnapshot(input_url="https://site.example/", home=self.resp(status, headers),
                                       tls=GOOD_TLS))

    def test_403_and_429_are_refusals_not_site_down(self):
        for status in (401, 403, 429):
            r = self.check(status)
            self.assertEqual(ids(r), set(), status)
            self.assertTrue(r["flags"]["refused"])
            self.assertFalse(r["flags"]["site_down"])
            self.assertTrue(any("refused automated access" in n for n in r["notes"]))

    def test_cloudflare_challenge_503_is_a_refusal(self):
        self.assertTrue(self.check(503, {"server": "cloudflare"})["flags"]["refused"])

    def test_plain_500_and_503_are_still_site_down(self):
        for status in (500, 503):
            self.assertEqual(ids(self.check(status)), {"site_down"}, status)


class TestStatusPages(unittest.TestCase):
    def test_parked(self):
        r = run(checks.SiteSnapshot(input_url="https://p.example/", home=page("parked.html"), tls=GOOD_TLS))
        self.assertTrue(r["flags"]["parked"])
        self.assertEqual(ids(r), {"parked_domain"})

    def test_placeholder_lists_only_status_and_security(self):
        r = run(checks.SiteSnapshot(input_url="https://m.example/", home=page("coming_soon.html"), tls=GOOD_TLS))
        self.assertEqual(ids(r), {"placeholder_site"})

    def test_site_down(self):
        snap = checks.SiteSnapshot(input_url="https://d.example/",
                                   home=fetch.Response(url="https://d.example/", error="unreachable: refused"))
        r = run(snap)
        self.assertEqual(ids(r), {"site_down"})
        self.assertTrue(r["flags"]["site_down"])

    def test_no_website(self):
        r = run(checks.SiteSnapshot(no_website=True))
        self.assertEqual(ids(r), {"no_website"})

    def test_robots_blocked_is_not_audited(self):
        r = run(checks.SiteSnapshot(input_url="https://r.example/", robots_blocked=True))
        self.assertEqual(r["findings"], [])
        self.assertTrue(r["flags"]["robots_blocked"])


class TestSecurityChecks(unittest.TestCase):
    BASE = ('<html><head><meta name="viewport" content="width=device-width"><title>Dentist in Dubai</title>'
            '<meta name="description" content="x"></head><body><h1>Dubai dentist</h1>{}</body></html>')

    def test_invalid_certificate(self):
        snap = checks.SiteSnapshot(input_url="https://s.example/", home=html_page(self.BASE.format("")),
                                   tls={"https": True, "valid": False, "error": "certificate has expired"})
        r = run(snap)
        f = next(x for x in r["findings"] if x["id"] == "ssl_invalid")
        self.assertEqual(f["severity"], "critical")
        self.assertIn("certificate has expired", f["evidence"])

    def test_unverifiable_chain_is_a_note_not_a_flaw(self):
        tls = {"https": True, "valid": None, "unverified_here": True, "verify_code": 20,
               "error": "unable to get local issuer certificate", "days_left": 53}
        snap = checks.SiteSnapshot(input_url="https://s.example/", home=html_page(self.BASE.format("")), tls=tls)
        r = run(snap)
        self.assertNotIn("ssl_invalid", ids(r))
        self.assertTrue(any("local CA store" in n for n in r["notes"]))
        tls_soon = dict(tls, days_left=5, not_after="2027-01-05")
        snap = checks.SiteSnapshot(input_url="https://s.example/", home=html_page(self.BASE.format("")), tls=tls_soon)
        self.assertIn("ssl_expiring", ids(run(snap)))

    def test_der_validity_reads_not_after(self):
        der = (b"\x30\x82\x01\x00" + b"\x17\x0d" + b"250101000000Z" + b"\x17\x0d" + b"270222235959Z")
        self.assertEqual(fetch._der_validity(der).date().isoformat(), "2027-02-22")
        der = b"\x18\x0f" + b"20250101000000Z" + b"\x18\x0f" + b"20510101000000Z"
        self.assertEqual(fetch._der_validity(der).year, 2051)

    def test_http_with_valid_cert_is_missing_redirect(self):
        snap = checks.SiteSnapshot(input_url="http://s.example/",
                                   home=html_page(self.BASE.format(""), "http://s.example/"), tls=GOOD_TLS)
        self.assertIn("no_https_redirect", ids(run(snap)))
        self.assertNotIn("no_https", ids(run(snap)))

    def test_mixed_content(self):
        snap = checks.SiteSnapshot(input_url="https://s.example/",
                                   home=html_page(self.BASE.format('<img src="http://s.example/a.jpg">')),
                                   tls=GOOD_TLS)
        self.assertIn("mixed_content", ids(run(snap)))

    def test_http_probe_without_redirect(self):
        probe = html_page(self.BASE.format(""), "http://s.example/")
        snap = checks.SiteSnapshot(input_url="https://s.example/", home=html_page(self.BASE.format("")),
                                   tls=GOOD_TLS, http_probe=probe)
        f = next(x for x in run(snap)["findings"] if x["id"] == "no_https_redirect")
        self.assertEqual(f["severity"], "minor")


class TestHelpers(unittest.TestCase):
    def test_copyright_year_ignores_js_and_future(self):
        self.assertEqual(checks.copyright_year("© <script>year</script> Acme", NOW)[0], None)
        self.assertEqual(checks.copyright_year("Copyright 2031 Acme", NOW)[0], None)
        self.assertEqual(checks.copyright_year("Copyright © 2012-2018 Acme LLC", NOW)[0], 2018)
        self.assertEqual(checks.copyright_year("جميع الحقوق محفوظة ٢٠٢١", NOW)[0], 2021)

    def test_jquery_versions(self):
        self.assertEqual(checks.jquery_versions(["/js/jquery-1.11.3.min.js",
                                                 "https://code.jquery.com/jquery-3.7.1.min.js",
                                                 "https://ajax.googleapis.com/ajax/libs/jquery/2.2.4/jquery.min.js"]),
                         ["1.11.3", "3.7.1", "2.2.4"])

    def test_jsonld_graph_and_microdata(self):
        p = checks.parse_html('<script type="application/ld+json">{"@graph":[{"@type":["Organization",'
                              '"Plumber"]}]}</script><div itemtype="https://schema.org/HealthClub"></div>')
        self.assertEqual(sorted(checks.local_schema_types(p)), ["HealthClub", "Plumber"])

    def test_fixed_width_ignored_when_media_queries_exist(self):
        html = ('<html><head><meta name="viewport" content="width=device-width"><style>#w{width:980px}'
                '@media(max-width:600px){#w{width:100%}}</style></head><body></body></html>')
        r = run(checks.SiteSnapshot(input_url="https://s.example/", home=html_page(html), tls=GOOD_TLS))
        self.assertNotIn("fixed_width_layout", ids(r))

    def test_fixed_width_not_judged_when_stylesheets_unseen(self):
        html = ('<html><head><meta name="viewport" content="width=device-width"><link rel="stylesheet" '
                'href="/main.css"><style>#w{width:980px}</style></head><body></body></html>')
        snap = checks.SiteSnapshot(input_url="https://s.example/", home=html_page(html), tls=GOOD_TLS,
                                   stylesheet_links=1)
        self.assertNotIn("fixed_width_layout", ids(run(snap)))

    def test_search_form_is_not_a_lead_form(self):
        html = '<form role="search"><input name="q"></form>'
        r = run(checks.SiteSnapshot(input_url="https://s.example/", home=html_page(html), tls=GOOD_TLS),
                ctx=AUSTIN_PLUMBER)
        self.assertIn("no_lead_form", ids(r))
        html = '<form action="/quote"><input name="name"><input name="phone"><textarea name="job"></textarea></form>'
        r = run(checks.SiteSnapshot(input_url="https://s.example/", home=html_page(html), tls=GOOD_TLS),
                ctx=AUSTIN_PLUMBER)
        self.assertNotIn("no_lead_form", ids(r))

    def test_listing_phone_missing_from_site(self):
        r = run(checks.SiteSnapshot(input_url="https://m.example/", home=html_page("<p>Call 555 0000</p>"),
                                    tls=GOOD_TLS), {"name": "X", "phone": "+1 512 555 9876"})
        self.assertIn("phone_not_on_site", ids(r))

    def test_region_context(self):
        self.assertEqual(DUBAI_DENTIST["country"], "AE")
        self.assertEqual(DUBAI_DENTIST["suggested_lang"], "both")
        self.assertTrue(DUBAI_DENTIST["booking_niche"])
        self.assertEqual(AUSTIN_PLUMBER["suggested_lang"], "en")
        self.assertFalse(AUSTIN_PLUMBER["booking_niche"])
        self.assertTrue(rules.region_context("gyms", "Riyadh")["whatsapp_first"])


class FakeNet:
    """Maps URLs to canned responses and records every request."""

    def __init__(self, pages: dict, robots: str = ""):
        self.pages = pages
        self.robots = robots
        self.calls = []

    def __call__(self, url, method="GET", timeout=10, max_bytes=0, guard=None, verify=True):
        self.calls.append((method, url))
        if url.endswith("/robots.txt"):
            if self.robots:
                return fetch.Response(url=url, final_url=url, status=200, headers={"content-type": "text/plain"},
                                      body=self.robots.encode())
            return fetch.Response(url=url, final_url=url, status=404, headers={"content-type": "text/html"})
        r = self.pages.get(url)
        if r is None:
            return fetch.Response(url=url, final_url=url, status=404, headers={"content-type": "text/html"})
        return r


class TestFetcher(unittest.TestCase):
    def test_robots_disallow_is_honoured(self):
        net = FakeNet({"https://s.example/": html_page("<p>hi</p>")}, robots="User-agent: *\nDisallow: /\n")
        f = fetch.Fetcher(transport=net, delay=0, guard=None)
        r = f.get("https://s.example/")
        self.assertTrue(r.error.startswith("robots"))
        self.assertNotIn(("GET", "https://s.example/"), net.calls)

    def test_robots_read_once_per_host_and_delay_applied(self):
        net = FakeNet({"https://s.example/": html_page("x"), "https://s.example/a": html_page("y")})
        slept = []
        f = fetch.Fetcher(transport=net, delay=5, guard=None, sleep=slept.append)
        f.get("https://s.example/")
        f.get("https://s.example/a")
        self.assertEqual(sum(1 for c in net.calls if c[1].endswith("robots.txt")), 1)
        self.assertTrue(slept and all(s > 0 for s in slept))

    def test_private_hosts_are_blocked(self):
        for url in ("http://localhost/", "http://127.0.0.1/", "http://10.0.0.5/", "http://printer.local/"):
            with self.assertRaises(fetch.BlockedHost):
                fetch.public_host_guard(url)
        f = fetch.Fetcher(transport=FakeNet({}), delay=0, respect_robots=False)
        self.assertTrue(f.get("http://127.0.0.1/admin").error.startswith("blocked"))

    def test_normalize_url(self):
        self.assertEqual(fetch.normalize_url("Example.com"), "https://example.com/")
        self.assertEqual(fetch.normalize_url("http://www.x.ae/ar?x=1#top"), "http://www.x.ae/ar?x=1")
        self.assertEqual(fetch.normalize_url("ftp://x.com"), "")
        self.assertEqual(fetch.normalize_url("javascript:alert(1)"), "")

    def test_decode_charset(self):
        self.assertEqual(fetch.decode_body("é".encode("cp1252"), "text/html; charset=windows-1252"), "é")
        self.assertEqual(fetch.decode_body('<meta charset="utf-8">دبي'.encode()), '<meta charset="utf-8">دبي')


class TestPipeline(unittest.TestCase):
    def test_collect_site_fetches_extra_pages_css_and_assets(self):
        home = html_page('<html><head><link rel="stylesheet" href="/s.css"></head><body>'
                         '<a href="/contact-us">Contact</a><a href="https://other.example/book">Book</a>'
                         '<img src="/big.jpg"></body></html>', "https://s.example/")
        contact = html_page('<a href="https://wa.me/971500000000">WhatsApp</a>', "https://s.example/contact-us")
        css = fetch.Response(url="https://s.example/s.css", final_url="https://s.example/s.css", status=200,
                             headers={"content-type": "text/css"}, body=b"@media(max-width:600px){}")
        img = fetch.Response(url="https://s.example/big.jpg", final_url="https://s.example/big.jpg", status=200,
                             headers={"content-length": "900000"})
        net = FakeNet({"https://s.example/": home, "https://s.example/contact-us": contact,
                       "https://s.example/s.css": css, "https://s.example/big.jpg": img,
                       "http://s.example/": html_page("<p>plain http</p>", "http://s.example/")})
        f = fetch.Fetcher(transport=net, delay=0, guard=None)
        snap = audit_runner.collect_site({"website": "https://s.example/"}, f, tls_probe=lambda h, now=None: GOOD_TLS)
        self.assertEqual(len(snap.extra_pages), 1)                # the off-site Book link is not followed
        self.assertEqual(len(snap.stylesheets), 1)
        self.assertEqual(snap.assets[0]["bytes"], 900000)
        r = run(snap)
        self.assertTrue(r["metrics"]["has_whatsapp"])              # found on the contact page
        self.assertIn("heavy_images", ids(r))
        self.assertIn("no_https_redirect", ids(r))                 # http:// stayed on http://

    def test_demo_runs_end_to_end(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            summary = audit_runner.run_demo(Path(tmp), NOW)
            self.assertEqual(summary["counts"], {"Hot": 4, "Warm": 0, "Skip": 3})
            reasons = " ".join(s["reason"] for s in summary["stripped"])
            self.assertIn("6 seconds", reasons)
            self.assertIn("guarantee", reasons)
            self.assertIn("mobile", reasons)
            self.assertIn("another business", reasons)
            self.assertTrue(any(s["lang"] == "ar" for s in summary["stripped"]))
            self.assertTrue(Path(summary["files"]["table"]).is_file())
            self.assertTrue(Path(summary["files"]["csv"]).read_text(encoding="utf-8-sig").startswith("rank,tier"))
            self.assertEqual(len(summary["files"]["pitches"]), 3)


class TestLeadsInput(unittest.TestCase):
    def test_csv_template_round_trip(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "leads.csv"
            p.write_text(rules.leads_csv_template() +
                         'Dup Dental,example-smile-dental.example,,,,,,,,,,,\n'
                         'Insta Gym,https://instagram.com/instagym,+971 50 111 2222,,,,,,,,,,\n'
                         'Nothing Here,,,,,,,,,,,,\n', encoding="utf-8")
            doc, warnings = audit_runner.load_leads(str(p), "dentists", "Dubai")
        names = [l["name"] for l in doc["leads"]]
        self.assertEqual(names, ["Example Smile Dental Clinic", "Insta Gym"])
        self.assertEqual(doc["leads"][1]["website"], "")            # social page is not their website
        self.assertEqual(doc["query"]["country"], "AE")
        joined = " ".join(warnings)
        self.assertIn("duplicate", joined)
        self.assertIn("social", joined)
        self.assertIn("no website and no phone", joined)
        self.assertEqual(doc["leads"][0]["review_count"], 212)
        self.assertIs(doc["leads"][0]["is_chain"], False)

    def test_missing_city_or_bad_file_is_an_input_error(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "leads.json"
            p.write_text('{"query": {"niche": "dentists"}, "leads": [{"name": "A", "phone": "1234567"}]}',
                         encoding="utf-8")
            with self.assertRaises(audit_runner.InputError):
                audit_runner.load_leads(str(p))
            p.write_text("not json", encoding="utf-8")
            with self.assertRaises(audit_runner.InputError):
                audit_runner.load_leads(str(p), "dentists", "Dubai")

    def test_cli_exit_codes(self):
        import contextlib
        import io
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(audit_runner.main(["--schema", "pitches"]), 0)
            self.assertEqual(audit_runner.main(["finalize", "--audit", "does-not-exist.json"]), 2)


if __name__ == "__main__":
    unittest.main()
