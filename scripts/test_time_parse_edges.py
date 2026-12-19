"""time_parse.py: edge-case phrases pinned before splitting parse() into helpers.

Kept apart from test_time_parse.py (which stays unmodified). Expected values
are what the module did before the refactor, checked by hand as sensible.
"""
import sys
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import time_parse as tp

TUE = datetime(2026, 11, 3, 10, 0)  # Tuesday 3 Nov 2026, 10:00 GMT
THU_AM = datetime(2026, 11, 5, 9, 0)

# (phrase, now, expected "YYYY-MM-DD HH:MM")
RESOLVES = [
    ("midnight", TUE, "2026-11-04 00:00"),
    ("tomorrow at midnight", TUE, "2026-11-04 00:00"),
    ("12am", TUE, "2026-11-04 00:00"),
    ("noon", TUE, "2026-11-03 12:00"),
    ("31st", TUE, "2026-12-31 23:59"),                      # end of month: 31 Dec
    ("30th", datetime(2026, 2, 1, 9, 0), "2026-03-30 23:59"),  # February has no 30th: skip it
    ("1 jan", datetime(2026, 12, 31, 12, 0), "2027-01-01 23:59"),  # across the year end
    ("next thursday", THU_AM, "2026-11-12 23:59"),          # said on the Thursday itself
    ("this thursday", THU_AM, "2026-11-05 23:59"),
    ("quarter to four", TUE, "2026-11-03 15:45"),
    ("half four", TUE, "2026-11-03 16:30"),
    ("2026-12-25 9am", TUE, "2026-12-25 09:00"),
]


class Edges(unittest.TestCase):
    def test_resolves(self):
        for phrase, now, want in RESOLVES:
            with self.subTest(phrase=phrase):
                r = tp.parse(phrase, now)
                self.assertIsNotNone(r.when, (r.question, r.leftover))
                self.assertEqual(r.when.strftime("%Y-%m-%d %H:%M"), want)

    def test_asks_instead_of_guessing(self):
        for phrase, now, needle in [
            ("friday the 12th", TUE, "Thursday"),
            ("today at 9", TUE, "already passed"),
            ("tuesday", TUE, ""),
            ("tomorrow morning at 3pm", TUE, ""),
        ]:
            with self.subTest(phrase=phrase):
                r = tp.parse(phrase, now)
                self.assertIsNone(r.when)
                self.assertTrue(r.question)
                self.assertIn(needle, r.question)

    def test_impossible_date_is_not_a_time(self):
        r = tp.parse("29 feb", TUE)  # 2026 has no 29 Feb; it is not rolled to a leap year
        self.assertIsNone(r.when)
        self.assertIsNone(r.question)

    def test_has_time_flag(self):
        self.assertFalse(tp.parse("31st", TUE).has_time)
        self.assertTrue(tp.parse("midnight", TUE).has_time)


if __name__ == "__main__":
    unittest.main()
