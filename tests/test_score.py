"""Tests for Hot / Warm / Skip scoring and ranking."""

import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import score  # noqa: E402

NOW = datetime(2026, 12, 31, tzinfo=timezone.utc)


def f(fid, sev):
    return {"id": fid, "severity": sev, "category": "x", "title": fid, "evidence": "", "fix": ""}


def audit(*findings, reachable=True, **flags):
    base = {"parked": False, "placeholder": False, "site_down": False, "no_website": False, "robots_blocked": False}
    base.update(flags)
    return {"reachable": reachable, "findings": list(findings), "flags": base}


ACTIVE = {"name": "A", "status": "operational", "last_review_date": "2026-12-01", "review_count": 40}


class TestTiers(unittest.TestCase):
    def test_critical_flaw_is_hot(self):
        s = score.score_lead(ACTIVE, audit(f("no_viewport", "critical")), NOW)
        self.assertEqual(s["tier"], "Hot")
        self.assertEqual(s["activity"], "confirmed")

    def test_two_majors_is_hot_one_major_is_warm(self):
        self.assertEqual(score.score_lead(ACTIVE, audit(f("a", "major"), f("b", "major")), NOW)["tier"], "Hot")
        self.assertEqual(score.score_lead(ACTIVE, audit(f("a", "major")), NOW)["tier"], "Warm")

    def test_three_minors_is_warm_two_is_skip(self):
        three = audit(f("a", "minor"), f("b", "minor"), f("c", "minor"))
        self.assertEqual(score.score_lead(ACTIVE, three, NOW)["tier"], "Warm")
        s = score.score_lead(ACTIVE, audit(f("a", "minor"), f("b", "minor")), NOW)
        self.assertEqual(s["tier"], "Skip")
        self.assertIn("good shape", s["reasons"][0])

    def test_unconfirmed_activity_caps_at_warm(self):
        lead = {"name": "A"}
        s = score.score_lead(lead, audit(f("no_https", "critical")), NOW)
        self.assertEqual(s["activity"], "unconfirmed")
        self.assertEqual(s["tier"], "Warm")
        self.assertIn("unconfirmed", s["reasons"][0])

    def test_reviews_plus_live_site_confirm_activity(self):
        s = score.score_lead({"name": "A", "review_count": 25}, audit(f("no_https", "critical")), NOW)
        self.assertEqual(s["activity"], "confirmed")
        self.assertEqual(s["tier"], "Hot")


class TestSkips(unittest.TestCase):
    def test_refused_site_is_skipped_as_not_audited_not_inactive(self):
        lead = {"name": "B", "website": "https://b.example/"}          # no listing activity data at all
        s = score.score_lead(lead, audit(reachable=False, robots_blocked=True, refused=True), NOW)
        self.assertEqual((s["tier"], s["opportunity"]), ("Skip", 0))
        self.assertIn("refused automated access", s["reasons"][0])
        self.assertEqual(s["activity"], "unconfirmed")      # a firewall is not evidence the business closed

    def test_closed_listing(self):
        lead = dict(ACTIVE, status="CLOSED_PERMANENTLY")
        s = score.score_lead(lead, audit(f("no_https", "critical")), NOW)
        self.assertEqual((s["tier"], s["activity"], s["opportunity"]), ("Skip", "inactive", 0))

    def test_chain(self):
        s = score.score_lead(dict(ACTIVE, is_chain=True), audit(f("no_https", "critical")), NOW)
        self.assertEqual(s["tier"], "Skip")
        self.assertIn("Chain", s["reasons"][0])

    def test_parked_and_robots(self):
        self.assertEqual(score.score_lead(ACTIVE, audit(f("parked_domain", "critical"), parked=True), NOW)["tier"],
                         "Skip")
        self.assertEqual(score.score_lead(ACTIVE, audit(reachable=False, robots_blocked=True), NOW)["tier"], "Skip")

    def test_old_reviews_and_dead_site_is_inactive(self):
        lead = {"name": "A", "last_review_date": "2023-01-01", "review_count": 8}
        s = score.score_lead(lead, audit(f("site_down", "critical"), reachable=False, site_down=True), NOW)
        self.assertEqual(s["activity"], "inactive")
        self.assertEqual(s["tier"], "Skip")


class TestRebuildLeads(unittest.TestCase):
    def test_no_website_active_is_hot_with_rebuild_points(self):
        s = score.score_lead(ACTIVE, audit(f("no_website", "critical"), reachable=False, no_website=True), NOW)
        self.assertEqual(s["tier"], "Hot")
        self.assertGreaterEqual(s["points"], score.REBUILD_POINTS)

    def test_site_down_active_is_hot(self):
        s = score.score_lead(ACTIVE, audit(f("site_down", "critical"), reachable=False, site_down=True), NOW)
        self.assertEqual(s["tier"], "Hot")


class TestRanking(unittest.TestCase):
    def test_rank_order(self):
        leads = [
            {"name": "warm", "score": {"tier": "Warm", "opportunity": 90}},
            {"name": "skip", "score": {"tier": "Skip", "opportunity": 0}},
            {"name": "hot-low", "score": {"tier": "Hot", "opportunity": 40}, "review_count": 500},
            {"name": "hot-high", "score": {"tier": "Hot", "opportunity": 80}},
        ]
        self.assertEqual([l["name"] for l in score.rank(leads)], ["hot-high", "hot-low", "warm", "skip"])

    def test_opportunity_is_capped(self):
        many = audit(*[f(str(i), "critical") for i in range(10)])
        self.assertEqual(score.score_lead(ACTIVE, many, NOW)["opportunity"], 100)

    def test_date_formats(self):
        self.assertEqual(str(score._parse_date("2026/12/01")), "2026-12-01")
        self.assertEqual(str(score._parse_date("01/12/2026")), "2026-12-01")
        self.assertIsNone(score._parse_date("last week"))


if __name__ == "__main__":
    unittest.main()
