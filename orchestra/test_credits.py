"""Tests for orchestra/credits.py (log parser, cost/token parsing, totals, CLI helpers).

    .venv\\Scripts\\python.exe orchestra\\test_credits.py
Everything uses a temp dir; the real ledger and runner.log are never read.
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import credits  # noqa: E402

NO_TOKENS = {"in": None, "out": None, "cache_read": None, "cache_write": None}


def _e(time, slug="a", agent="claude", cost=None, dur=0, tokens=None):
    return {"time": time, "slug": slug, "agent": agent, "cost_usd": cost,
            "duration_s": dur, "tokens": tokens}


class ParseCostTokens(unittest.TestCase):
    def test_cost_valid(self):
        self.assertEqual(credits._parse_cost("cost $1.25 total"), 1.25)
        self.assertEqual(credits._parse_cost("~$3"), 3.0)

    def test_cost_missing_or_malformed(self):
        for raw in (None, "", "   ", "no money here", "$abc"):
            self.assertIsNone(credits._parse_cost(raw))

    def test_tokens_valid_with_cache(self):
        t = credits._parse_tokens("tokens in 10 out 20 cache-read 30 cache-write 40 ")
        self.assertEqual(t, {"in": 10, "out": 20, "cache_read": 30, "cache_write": 40})

    def test_tokens_without_cache(self):
        t = credits._parse_tokens("tokens in 5 out 6 ")
        self.assertEqual(t, {"in": 5, "out": 6, "cache_read": None, "cache_write": None})

    def test_tokens_missing_na_or_malformed(self):
        for text in (None, "", "nothing", "tokens n/a", "tokens in x out y"):
            self.assertEqual(credits._parse_tokens(text), NO_TOKENS)


class RunnerLog(unittest.TestCase):
    def test_blank_and_unknown_lines(self):
        self.assertIsNone(credits._parse_runner_log_entry("   "))
        self.assertIsNone(credits._parse_runner_log_entry("garbage line"))

    def test_lane_carried_from_start(self):
        lanes = {}
        self.assertIsNone(credits._parse_runner_log_entry(
            "2026-12-20T05:00 START slug1 foo lane=claude", lanes))
        self.assertEqual(lanes, {"slug1": "claude"})
        e = credits._parse_runner_log_entry(
            "2026-12-20T05:10 PASS slug1 after 600s (attempt 2, ~$1.50)", lanes)
        self.assertEqual(e["agent"], "claude")
        self.assertEqual(e["result"], "PASS")
        self.assertEqual(e["duration_s"], 600)
        self.assertEqual(e["attempt"], 2)
        self.assertEqual(e["cost_usd"], 1.5)

    def test_lane_from_limited_and_unknown(self):
        lanes = {}
        credits._parse_runner_log_entry("2026-12-20T05:00 LIMITED s2 lane=codex", lanes)
        self.assertEqual(lanes["s2"], "codex")
        e = credits._parse_runner_log_entry("t FAIL other after 5s (attempt 1, x)", lanes)
        self.assertEqual(e["agent"], "unknown")
        self.assertIsNone(e["cost_usd"])

    def test_review_and_merge_lines(self):
        r = credits._parse_runner_log_entry("t review slug3: done after 30s ($0.40)")
        self.assertEqual((r["agent"], r["result"], r["duration_s"], r["cost_usd"]),
                         ("review", "review", 30, 0.4))
        m = credits._parse_runner_log_entry("t merge review/slug4: ok")
        self.assertEqual((m["slug"], m["result"]), ("slug4", "merge"))

    def test_parse_runner_log_file(self):
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / "runner.log"
            log.write_text("t1 START s lane=claude\n\nt2 PASS s after 1s (attempt 1, $2.00)\nnoise\n",
                           encoding="utf-8")
            rows = credits.parse_runner_log(log)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["agent"], "claude")
            self.assertEqual(credits.parse_runner_log(Path(d) / "missing.log"), [])


class Ledger(unittest.TestCase):
    def test_read_ledger_skips_bad_lines_and_missing(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "l.jsonl"
            self.assertEqual(credits.read_ledger(p), [])
            p.write_text('{"a":1}\n\nnot json\n[1,2]\n{"b":2}\n', encoding="utf-8")
            self.assertEqual(credits.read_ledger(p), [{"a": 1}, {"b": 2}])

    def test_write_backfill_is_idempotent(self):
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / "runner.log"
            led = Path(d) / "sub" / "ledger.jsonl"
            log.write_text("t1 START s lane=claude\nt2 PASS s after 1s (attempt 1, $2.00)\n",
                           encoding="utf-8")
            first = credits.write_backfill(log, led, cfg={})
            second = credits.write_backfill(log, led, cfg={})
            self.assertEqual(len(first), 1)
            self.assertEqual(second, [])
            self.assertEqual(len(credits.read_ledger(led)), 1)


class Totals(unittest.TestCase):
    def test_summarize_empty(self):
        self.assertEqual(credits.summarize([]),
                         {"entries": 0, "cost_usd": 0.0, "duration_s": 0,
                          "tokens": {"in": 0, "out": 0, "cache_read": 0, "cache_write": 0}})

    def test_summarize_mixed(self):
        entries = [
            _e("2026-12-20T01:00", cost=1.005, dur=10, tokens={"in": 1, "out": 2, "cache_read": None, "cache_write": 4}),
            _e("2026-12-20T02:00", cost="bad", dur=5.9, tokens=None),
            _e("2026-12-20T03:00", cost=None, dur="x", tokens={"in": "9"}),
            _e("2026-12-20T04:00", cost="2", dur=1, tokens={"in": 3}),
        ]
        s = credits.summarize(entries)
        self.assertEqual(s["entries"], 4)
        self.assertEqual(s["cost_usd"], 3.0)
        self.assertEqual(s["duration_s"], 16)
        self.assertEqual(s["tokens"], {"in": 4, "out": 2, "cache_read": 0, "cache_write": 4})

    def test_sum_helpers(self):
        es = [{"cost_usd": 1, "tokens": {"in": 2}}, {"cost_usd": "x"}, {"cost_usd": None}]
        self.assertEqual(credits._sum(es, "cost_usd"), 1.0)
        self.assertEqual(credits._sum_token(es, "in"), 2)

    def test_by_slug_and_agent_sorted_by_cost(self):
        es = [_e("2026-12-20T01", slug="cheap", agent="x", cost=1),
              _e("2026-12-20T02", slug="dear", agent="y", cost=5, dur=3),
              _e("2026-12-20T03", slug="dear", agent=None, cost=1)]
        slugs = credits.totals_by_slug(es)
        self.assertEqual([r["slug"] for r in slugs], ["dear", "cheap"])
        self.assertEqual((slugs[0]["runs"], slugs[0]["cost_usd"]), (2, 6.0))
        agents = credits.totals_by_agent(es)
        self.assertIn("unknown", [r["agent"] for r in agents])

    def test_by_day_boundary(self):
        es = [_e("2026-12-20T23:59", cost=1), _e("2026-12-21T00:00", cost=2), _e(None, cost=4),
              _e("2026-12-20T00:01", cost=0.5)]
        rows = credits.totals_by_day(es)
        self.assertEqual([r["day"] for r in rows], ["2026-12-20", "2026-12-21", "unknown"])
        self.assertEqual(rows[0]["runs"], 2)
        self.assertEqual(rows[0]["cost_usd"], 1.5)

    def test_by_week_boundary(self):
        # 2026-12-27 is a Sunday (ISO W52); 2026-12-28 Monday starts W53; 2027-01-03 still W53.
        es = [_e("2026-12-27T10:00", cost=1), _e("2026-12-28T00:00", cost=2),
              _e("2027-01-03T23:00", cost=3), _e("2027-01-04T00:00", cost=4),
              _e("garbage", cost=9), _e(None, cost=9)]
        rows = credits.totals_by_week(es)
        self.assertEqual([r["week"] for r in rows], ["2026-W52", "2026-W53", "2027-W01"])
        self.assertEqual([r["cost_usd"] for r in rows], [1.0, 5.0, 4.0])

    def test_top_expensive_limits(self):
        es = [_e("t", slug=s, cost=c) for s, c in (("a", 1), ("b", 3), ("c", 2))]
        self.assertEqual(credits.top_expensive(es, limit=0), [])
        self.assertEqual([r["slug"] for r in credits.top_expensive(es, limit=2)], ["b", "c"])
        self.assertEqual(len(credits.top_expensive(es, limit=100)), 3)
        self.assertEqual(credits.top_expensive([]), [])

    def test_today_totals(self):
        es = [_e("2026-12-20T01:00", cost=1), _e("2026-12-19T01:00", cost=5), _e(None, cost=7)]
        self.assertEqual(credits.today_totals(es, day="2026-12-20")["cost_usd"], 1.0)
        self.assertEqual(credits.today_totals(es, day="2000-01-01")["entries"], 0)
        self.assertIn("entries", credits.today_totals(es))


class CliHelpers(unittest.TestCase):
    ES = [_e("2026-12-20T01", slug="a", agent="claude", cost=1.5, dur=10),
          _e("2026-12-20T02", slug="b", agent="codex", cost=2, dur=20)]

    def test_filtered(self):
        self.assertEqual(len(credits._filtered(self.ES)), 2)
        self.assertEqual([e["slug"] for e in credits._filtered(self.ES, slug="a")], ["a"])
        self.assertEqual([e["slug"] for e in credits._filtered(self.ES, agent="codex")], ["b"])
        self.assertEqual(credits._filtered(self.ES, slug="a", agent="codex"), [])

    def test_plain(self):
        text = credits._plain(self.ES)
        self.assertIn("entries: 2", text)
        self.assertIn("cost_usd: $3.50", text)
        self.assertIn("agent codex: runs=1", text)
        self.assertIn("slug a: runs=1", text)
        self.assertIn("entries: 0", credits._plain(self.ES, slug="nope"))

    def test_json_shape(self):
        out = credits._json(self.ES, agent="claude")
        self.assertEqual(out["summary"]["entries"], 1)
        self.assertEqual(set(out), {"summary", "by_agent", "by_slug", "by_day", "by_week",
                                    "top_tasks", "today"})

    def test_ledger_path(self):
        self.assertEqual(credits.ledger_path({"credits_ledger_file": "/abs/x.jsonl"}), Path("/abs/x.jsonl"))
        self.assertEqual(credits.ledger_path({"credits_ledger_file": "x.jsonl"}), credits.REVIEW / "x.jsonl")


if __name__ == "__main__":
    unittest.main()
