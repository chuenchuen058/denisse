"""news.py: headline filtering and the once-a-day briefing gate.

The feed is a canned document (no network) and the briefing state lives in a
temp file, never in memory/.
"""
import io
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import news  # noqa: E402

FEED = b"""<?xml version="1.0"?><rss><channel>
<item><title>Rates held</title><category>Business</category></item>
<item><title> </title><category>Business</category></item>
<item><title>Rain expected</title><category>Singapore</category></item>
<item><title>Business travel returns</title></item>
</channel></rss>"""


class Headlines(unittest.TestCase):
    def fetch(self, **kwargs):
        with patch.object(news.urllib.request, "urlopen", return_value=io.BytesIO(FEED)):
            return news.fetch_headlines(**kwargs)

    def test_titles_carry_their_category_and_blank_titles_are_skipped(self):
        self.assertEqual(self.fetch(), ["Rates held [Business]", "Rain expected [Singapore]",
                                        "Business travel returns"])

    def test_topic_matches_title_or_category_in_any_case(self):
        self.assertEqual(self.fetch(topic="BUSINESS"), ["Rates held [Business]", "Business travel returns"])

    def test_count_is_a_ceiling_and_zero_means_none(self):
        self.assertEqual(self.fetch(count=1), ["Rates held [Business]"])
        self.assertEqual(self.fetch(count=0), [])


class Briefing(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.file = os.path.join(self.tmp.name, "briefing.json")
        patcher = patch.object(news, "BRIEFING_STATE_FILE", self.file)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_marking_done_keeps_the_off_switch(self):
        news.set_briefing_enabled(False)
        news.mark_daily_briefing_done()
        self.assertFalse(news.briefing_enabled())
        with patch.dict(news.CONFIG, {"briefing_earliest_hour": 0}):
            self.assertFalse(news.is_daily_briefing_due())

    def test_a_state_file_that_is_not_an_object_reads_as_empty(self):
        with open(self.file, "w", encoding="utf-8") as f:
            json.dump(["2026-12-22"], f)
        self.assertTrue(news.briefing_enabled())
        with patch.dict(news.CONFIG, {"briefing_earliest_hour": 0}):
            self.assertTrue(news.is_daily_briefing_due())
        news.mark_daily_briefing_done()
        with patch.dict(news.CONFIG, {"briefing_earliest_hour": 0}):
            self.assertFalse(news.is_daily_briefing_due())


class StateFile(unittest.TestCase):
    def tearDown(self):
        news.configure()

    def test_the_state_file_comes_from_the_config(self):
        self.assertEqual(news.BRIEFING_STATE_FILE,
                         os.path.join(news.BASE_DIR, "memory", "daily_news_briefing.json"))
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "news.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump({**news.CONFIG, "briefing_state_file": "memory/elsewhere.json"}, f)
            news.configure(path)
            self.assertEqual(news.BRIEFING_STATE_FILE, os.path.join(news.BASE_DIR, "memory", "elsewhere.json"))


if __name__ == "__main__":
    unittest.main()
