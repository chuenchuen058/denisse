"""The KCLMSoc sponsors card (board._sponsors): tiles, bar and lists from config, rows from the CSV."""
import datetime as dt
import unittest
from unittest import mock

from atrium import board

ROWS = [
    {"org": "Skrine", "status": "Signed", "next": "Call Wed", "owner": "Chuen", "last": "2026-11-30"},
    {"org": "UKEC", "status": "Our reply overdue", "next": "Reply to the contract", "owner": "Xinee", "last": "2026-09-22"},
    {"org": "Sunway", "status": "Waiting on them", "next": "Chase", "owner": "Chuen", "last": "2026-10-16"},
    {"org": "Yeo's", "status": "Draft ready", "next": "Review & send", "owner": "Chuen", "last": ""},
    {"org": "Chatime", "status": "Draft ready", "next": "Review & send", "owner": "Chuen", "last": ""},
    {"org": "Roti King", "status": "Draft ready", "next": "Review & send", "owner": "Chuen", "last": ""},
    {"org": "RedFarm", "status": "Not pursuing", "next": "", "owner": "", "last": "2024-12-03"},
]


def card(rows):
    return board._sponsors({"sponsors": rows, "now": dt.datetime(2026, 12, 1, 12), "words": board._b()["words"]})


class SponsorsCard(unittest.TestCase):
    def test_tiles_count_each_group(self):
        html = card(ROWS)
        c = board._b()["sponsors"]
        for t in c["tiles"]:
            n = sum(r["status"] in t["statuses"] for r in ROWS)
            self.assertIn(f'<b>{n}</b><span>{board.e(t["label"])}</span>', html)

    def test_hidden_status_left_out_of_bar_and_lists(self):
        html = card(ROWS)
        self.assertNotIn("RedFarm", html)
        self.assertIn('aria-label="6 live', html)

    def test_drafts_collapse_to_one_line(self):
        html = card(ROWS)
        self.assertIn("3 outreach drafts", html)
        self.assertNotIn(">Roti King<", html)

    def test_days_since_last_contact(self):
        self.assertIn("Xinee · 70 d ago", card(ROWS))

    def test_empty_and_unreadable(self):
        self.assertIn('class="none"', card([]))
        with mock.patch.object(board, "_read_sponsors", return_value=None):
            html = board._sponsors({"now": dt.datetime(2026, 12, 1), "words": board._b()["words"]})
        self.assertIn('class="none cant"', html)

    def test_a_row_with_no_contact_date_is_its_owner_alone_whatever_the_separator(self):
        import copy
        b = copy.deepcopy(board._b())
        b["sponsors"]["words"]["meta"] = "{owner} | {ago}"
        with mock.patch.object(board, "_b", return_value=b):
            html = card([{"org": "Sunway", "status": "Waiting on them", "next": "Chase", "owner": "Chuen", "last": ""}])
        self.assertIn('<span class="why">Chuen</span>', html)

    def test_escapes_text(self):
        html = card([{"org": "<b>x</b>", "status": "Waiting on them", "next": "a & b", "owner": "", "last": ""}])
        self.assertIn("&lt;b&gt;x&lt;/b&gt;", html)
        self.assertIn("a &amp; b", html)


if __name__ == "__main__":
    unittest.main()
