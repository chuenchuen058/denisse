"""invest.py edge cases found in the 22 Dec 2026 review. Synthetic provider
data and a temporary store: no network, never the real watchlist.

    .venv\\Scripts\\python.exe scripts\\test_invest_edges.py
"""
import datetime as dt
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import invest  # noqa: E402

NOW = dt.datetime(2026, 12, 22, 12, 0, tzinfo=dt.timezone.utc)


class Edges(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        p = mock.patch.object(invest, "DATA_DIR", self.tmp.name)
        p.start()
        self.addCleanup(p.stop)

    def ask(self, options=("ACME.LON", "ACME.NYC")):
        invest._save("pending.json", {"request": "add acme", "question": "which?", "options": list(options),
                                      "at": NOW.isoformat(timespec="seconds")})

    def test_a_pending_choice_takes_a_plain_number(self):
        self.ask()
        self.assertEqual(invest._pending_choice("2.", NOW), "ACME.NYC")

    def test_a_digit_int_cannot_read_is_no_choice_not_a_crash(self):
        # "²".isdigit() is True and int("²") raises: chat() runs this on every
        # message while a question is open.
        for text in ("\u00b2", "\u2460", "1\u00b2"):
            self.ask()
            self.assertIsNone(invest._pending_choice(text, NOW), repr(text))
            self.assertIsNone(invest._pending_choice("1", NOW))  # one answer, whatever it was

    def quote(self, payload):
        return invest.AlphaVantage(key="k", get=lambda u, p: payload).quote("TSCO.LON")

    def test_a_quote_in_the_wrong_shape_is_no_quote(self):
        for payload in ({"Global Quote": {"01. symbol": None, "05. price": "1"}}, {"Global Quote": "soon"},
                        {"Global Quote": ["x"]}, {"Global Quote": {}}, {}):
            with self.assertRaises(invest.ProviderError, msg=repr(payload)):
                self.quote(payload)

    def test_a_good_quote_still_parses(self):
        q = self.quote({"Global Quote": {"01. symbol": "tsco.lon", "05. price": "301.5", "08. previous close": "300",
                                         "10. change percent": "0.5%", "07. latest trading day": "2026-12-21"}})
        self.assertEqual(q, {"price": 301.5, "previous_close": 300.0, "change_percent": 0.5,
                             "market_date": "2026-12-21"})

    def test_a_failed_save_leaves_no_temp_file_and_the_old_data(self):
        invest._save("alert_state.json", {"delivered": []})
        with self.assertRaises(TypeError):
            invest._save("alert_state.json", {"delivered": [object()]})  # json can't write it
        self.assertEqual(sorted(os.listdir(self.tmp.name)), ["alert_state.json"])
        self.assertEqual(invest._load("alert_state.json", None), {"delivered": []})


if __name__ == "__main__":
    unittest.main()
