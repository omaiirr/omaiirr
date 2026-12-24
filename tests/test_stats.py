import datetime as dt
import pathlib
import sys
import unittest
from zoneinfo import ZoneInfo

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "scripts"))
import generate as g

D = dt.date
TZ = ZoneInfo("Asia/Dubai")


class Streaks(unittest.TestCase):
    def test_longest_and_current(self):
        days = {D(2026, 1, 1), D(2026, 1, 2), D(2026, 1, 3), D(2026, 1, 10), D(2026, 1, 11)}
        self.assertEqual(g.streaks(days, D(2026, 1, 11)), (3, 2))

    def test_current_survives_quiet_today(self):
        self.assertEqual(g.streaks({D(2026, 1, 9), D(2026, 1, 10)}, D(2026, 1, 11)), (2, 2))

    def test_current_breaks_after_gap(self):
        self.assertEqual(g.streaks({D(2026, 1, 8)}, D(2026, 1, 11)), (1, 0))

    def test_empty(self):
        self.assertEqual(g.streaks(set(), D(2026, 1, 11)), (0, 0))


class LanguageShares(unittest.TestCase):
    def test_rounds_to_one_hundred(self):
        shares = g.language_shares({"Rust": 1, "CSS": 1, "HTML": 1})
        self.assertEqual([s["name"] for s in shares], ["CSS", "HTML", "Rust"])
        self.assertEqual(sum(s["pct"] for s in shares), 100)

    def test_collapses_tail_into_other(self):
        shares = g.language_shares({"TypeScript": 50, "Rust": 30, "CSS": 20, "Lua": 10}, top=2)
        self.assertEqual([s["name"] for s in shares], ["TypeScript", "Rust", "other"])
        self.assertEqual(sum(s["pct"] for s in shares), 100)
        self.assertTrue(all(isinstance(s["pct"], int) for s in shares))

    def test_empty(self):
        self.assertEqual(g.language_shares({}), [])


class Compute(unittest.TestCase):
    def test_local_time_buckets(self):
        now = dt.datetime(2026, 3, 2, 12, tzinfo=TZ)
        commits = [
            {"committedDate": "2026-03-01T08:30:00Z", "additions": 10, "deletions": 2, "lang": "Rust"},
            {"committedDate": "2026-02-02T03:00:00Z", "additions": 1, "deletions": 1, "lang": "Python"},
        ]
        s = g.compute(commits, now, {"TypeScript": 60, "CSS": 30, "Rust": 10})
        self.assertEqual(s["hours"][12], 1)
        self.assertEqual(s["hours"][7], 1)
        self.assertEqual(s["grid"][6][12], 1)
        self.assertEqual(s["months"], {"Jan": [0, 0], "Feb": [1, 1], "Mar": [10, 2]})
        self.assertEqual(s["night"], 0)
        self.assertEqual(s["span"], 61)
        self.assertEqual(s["tz"], "UTC+4")
        self.assertEqual([(x["name"], x["pct"]) for x in s["shares"]],
                         [("TypeScript", 60), ("CSS", 30), ("Rust", 10)])

    def test_no_commits_renders(self):
        s = g.compute([], dt.datetime(2026, 1, 1, 9, tzinfo=TZ), {"TypeScript": 60})
        cfg = {"name": "omairr", "bio": "extremely (totally) skilled programmer"}
        head = g.header(s, cfg, "")
        self.assertIn("extremely (totally) skilled programmer", head)
        self.assertNotIn("typescript", head.lower())
        for card in (head, g.clock(s, ""), g.shape(s, "")):
            self.assertTrue(card.startswith("<svg"))
        self.assertTrue(g.discord(None, "", TZ).startswith("<svg"))


class Discord(unittest.TestCase):
    BASE = {"displayName": "omairr", "status": "dnd", "avatar": None, "avatarUrl": None,
            "customStatus": None, "spotify": None, "activity": None, "lastSeenAt": None}

    def test_spotify(self):
        svg = g.discord({**self.BASE, "spotify": {"song": "Cali Crazy", "artist": "Feng", "album": "Cali Crazy", "art": None}}, "", TZ)
        self.assertIn("Cali Crazy", svg)
        self.assertIn("Feng", svg)
        self.assertIn("do not disturb", svg)
        self.assertIn("class=\"eq\"", svg)

    def test_activity_and_custom_status(self):
        activity = g.discord({**self.BASE, "status": "online",
                              "activity": {"name": "Visual Studio Code", "details": "Editing README.md", "state": "Workspace", "image": None}}, "", TZ)
        self.assertIn("Visual Studio Code", activity)
        status = g.discord({**self.BASE, "status": "online", "customStatus": "omagawg is 2016"}, "", TZ)
        self.assertIn("omagawg is 2016", status)
        self.assertIn("custom status · online", status)

    def test_offline_and_last_seen(self):
        svg = g.discord({**self.BASE, "status": "offline", "lastSeenAt": "2026-12-24T18:42:00Z"}, "", TZ)
        self.assertIn("offline · last seen Dec 24", svg)
        self.assertIn("offline", g.discord({**self.BASE, "status": "offline"}, "", TZ))

    def test_missing_data_placeholder(self):
        svg = g.discord(None, "", TZ)
        self.assertIn("not around right now", svg)


if __name__ == "__main__":
    unittest.main()
