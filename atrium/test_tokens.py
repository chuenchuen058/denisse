"""python -m unittest atrium.test_tokens -v

The tokens collector (atrium/usage_ledger.py) and the card it feeds: small fixture Claude Code and Codex
logs in a temp folder, a temp .review for the ledger, a temp config pointing at them. Each
Claude Code message counts once; nothing before all_from counts; the ledger keeps a day whose log
was deleted; Orchestra's own Claude runs count once, from their log when there is one, else from
state.json; logs are read from where the last read stopped. No real logs, no network."""
import copy
import datetime as dt
import html
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from atrium import board, snapshot, usage_ledger as tokens

SHIPPED = json.loads((Path(__file__).with_name("config.json")).read_text(encoding="utf-8-sig"))
NOW = dt.datetime(2026, 11, 13, 12, 0, 0)


def cc(mid, day, session="s-chuen", i=10, o=20, cr=300, cw=40):
    """One Claude Code assistant line."""
    return json.dumps({"type": "assistant", "sessionId": session, "timestamp": f"{day}T10:00:00",
                       "message": {"id": mid, "role": "assistant",
                                   "usage": {"input_tokens": i, "output_tokens": o, "cache_read_input_tokens": cr,
                                             "cache_creation_input_tokens": cw}}})


def cx(day, inp, cached, out):
    """One Codex token_count event with the session's running total."""
    return json.dumps({"timestamp": f"{day}T09:00:00", "type": "event_msg",
                       "payload": {"type": "token_count", "info": {"total_token_usage": {
                           "input_tokens": inp, "cached_input_tokens": cached, "cache_write_input_tokens": 0,
                           "output_tokens": out}}}})


class TokensBase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.review = self.tmp / "review"
        self.review.mkdir()
        self.cc_root, self.cx_root = self.tmp / "claude" / "projects", self.tmp / "codex" / "sessions"
        cfg = copy.deepcopy(SHIPPED)
        t = cfg["live"]["board"]["tokens"]
        t["scan_s"] = 0
        for src in t["sources"]:
            if src["kind"] == "claude_code":
                src["root"] = str(self.cc_root)
            elif src["kind"] == "codex":
                src["root"] = str(self.cx_root)
        (self.tmp / "atrium.json").write_text(json.dumps(cfg), encoding="utf-8")
        for p in (mock.patch.dict(os.environ, {"ATRIUM_CONFIG": str(self.tmp / "atrium.json")}),
                  mock.patch.object(snapshot, "REVIEW", self.review),
                  mock.patch.dict(tokens._mem, clear=True)):
            p.start()
            self.addCleanup(p.stop)

    def log(self, root: Path, rel: str, *lines: str, end: str = "\n") -> Path:
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "a", encoding="utf-8") as f:
            f.write("\n".join(lines) + end)
        return p

    def days(self, state=None, save=True):
        return tokens.update(state or {}, NOW, save=save)["days"]


class Collector(TokensBase):
    def test_claude_code_message_counts_once(self):
        # the same id once per content block, and again in a resumed session's file
        self.log(self.cc_root, "C--home/a.jsonl", cc("m1", "2026-10-12"), cc("m1", "2026-10-12"), cc("m2", "2026-10-12"))
        self.log(self.cc_root, "C--home/b.jsonl", cc("m1", "2026-10-12"))
        got = self.days()["2026-10-12"]["claude"]
        self.assertEqual(got, {"in": 20, "out": 40, "cache_read": 600, "cache_write": 80})

    def test_nothing_before_all_from(self):
        self.log(self.cc_root, "C--home/a.jsonl", cc("old", "2026-08-31"), cc("new", "2026-09-01"))
        self.log(self.cx_root, "2026/08/31/r.jsonl", cx("2026-08-31", 100, 50, 5))
        days = self.days()
        self.assertNotIn("2026-08-31", days)
        self.assertEqual(days["2026-09-01"]["claude"]["in"], 10)

    def test_ledger_keeps_a_day_whose_log_was_deleted(self):
        p = self.log(self.cc_root, "C--home/a.jsonl", cc("m1", "2026-10-12"))
        before = self.days()
        self.assertTrue((self.review / SHIPPED["live"]["board"]["tokens"]["ledger"]).exists())
        p.unlink()
        tokens._mem.clear()  # a fresh process: from the ledger on disk alone
        self.assertEqual(self.days(), before)

    def _orchestra_fixture(self):
        state = {"tasks": {"t": {"history": [{"end": "2026-11-12T10:00:00", "lane": "claude", "session_id": "s-orch",
                                              "tokens": {"in": 1, "out": 2, "cache_read": 3, "cache_write": 4}}]}}}
        # its session in an ordinary project folder (matched by session id) ...
        self.log(self.cc_root, "C--home/orch.jsonl", cc("o1", "2026-11-12", session="s-orch"))
        # ... and an unrecorded run in a worktree project
        self.log(self.cc_root, "C--Users-x-GitHub-denisse-wt-2026-11-12T0900-task/w.jsonl",
                 cc("w1", "2026-11-12", session="s-killed"))
        self.log(self.cc_root, "C--home/mine.jsonl", cc("c1", "2026-11-12"))
        return state

    def test_the_logs_win_over_state_json_for_claude_code_runs(self):
        # 15 Nov 2026: state.json recorded 0.61 Bil where the worktree logs held ~0.9B. With
        # prefer_logs (shipped) every log counts, worktrees too, and the run its log holds is
        # not counted again from state.json
        got = self.days(self._orchestra_fixture())["2026-11-12"]["claude"]
        self.assertEqual(got, {"in": 30, "out": 60, "cache_read": 900, "cache_write": 120})

    def test_a_run_with_no_log_still_counts_from_state_json(self):
        state = {"tasks": {"t": {"history": [
            {"end": "2026-11-12T10:00:00", "lane": "claude", "session_id": "s-gone",
             "tokens": {"in": 1, "out": 2, "cache_read": 3, "cache_write": 4}},
            {"end": "2026-11-12T11:00:00", "lane": "claude",
             "tokens": {"in": 100, "out": 200, "cache_read": 300, "cache_write": 400}}]}}}
        self.log(self.cc_root, "C--home/mine.jsonl", cc("c1", "2026-11-12"))
        got = self.days(state)["2026-11-12"]["claude"]
        self.assertEqual(got, {"in": 111, "out": 222, "cache_read": 603, "cache_write": 444})

    def test_a_logged_run_stays_out_after_its_log_is_pruned(self):
        state = self._orchestra_fixture()
        before = self.days(state)
        shutil.rmtree(self.cc_root)  # Claude Code prunes its old logs
        tokens._mem.clear()
        self.assertEqual(self.days(state), before)  # the ledger kept the log's total and its session

    def test_an_older_state_json_total_for_a_day_is_replaced(self):
        # a ledger written the old way holds state.json's total for the day; the logs now cover it
        state = self._orchestra_fixture()
        ledger = self.review / SHIPPED["live"]["board"]["tokens"]["ledger"]
        ledger.write_text(json.dumps({"orchestra": {"2026-11-12": {"claude": {"in": 1, "out": 2, "cache_read": 3,
                                                                               "cache_write": 4}}}}), encoding="utf-8")
        self.assertEqual(self.days(state)["2026-11-12"]["claude"]["in"], 30)

    def test_without_prefer_logs_orchestra_runs_are_not_counted_again_from_the_logs(self):
        cfg = json.loads((self.tmp / "atrium.json").read_text(encoding="utf-8"))
        for src in cfg["live"]["board"]["tokens"]["sources"]:
            src.pop("prefer_logs", None)
        (self.tmp / "atrium.json").write_text(json.dumps(cfg), encoding="utf-8")
        got = self.days(self._orchestra_fixture())["2026-11-12"]["claude"]
        self.assertEqual(got, {"in": 11, "out": 22, "cache_read": 303, "cache_write": 44})

    def test_logs_read_from_where_they_stopped(self):
        p = self.log(self.cc_root, "C--home/a.jsonl", cc("m1", "2026-10-12"))
        self.log(self.cc_root, "C--home/a.jsonl", cc("m2", "2026-10-12"), end="")  # still being written
        self.assertEqual(self.days()["2026-10-12"]["claude"]["in"], 10)
        mark = json.loads((self.review / SHIPPED["live"]["board"]["tokens"]["ledger"]).read_text())["files"][str(p)]
        self.assertLess(mark["offset"], p.stat().st_size)
        with open(p, "a", encoding="utf-8") as f:
            f.write("\n")
        self.assertEqual(self.days()["2026-10-12"]["claude"]["in"], 20)
        self.assertEqual(self.days()["2026-10-12"]["claude"]["in"], 20)  # nothing new: nothing added

    def test_codex_adds_the_running_total_difference(self):
        p = self.log(self.cx_root, "2026/11/04/r.jsonl", cx("2026-11-04", 100, 60, 10), cx("2026-11-04", 100, 60, 10),
                     cx("2026-11-04", 250, 160, 30))
        self.assertEqual(self.days()["2026-11-04"]["codex"],
                         {"in": 90, "out": 30, "cache_read": 160, "cache_write": 0})
        self.log(self.cx_root, "2026/11/04/r.jsonl", cx("2026-11-05", 300, 200, 31))
        days = self.days()
        self.assertEqual(days["2026-11-05"]["codex"], {"in": 10, "out": 1, "cache_read": 40, "cache_write": 0})
        self.assertEqual(days["2026-11-04"]["codex"]["in"], 90)
        self.assertTrue(p.exists())

    def test_the_live_page_reads_but_never_writes_the_ledger(self):
        self.log(self.cc_root, "C--home/a.jsonl", cc("m1", "2026-10-12"))
        self.assertEqual(self.days(save=False)["2026-10-12"]["claude"]["in"], 10)
        self.assertEqual(list(self.review.iterdir()), [])
        self.log(self.cc_root, "C--home/a.jsonl", cc("m2", "2026-10-12"))
        self.assertEqual(self.days(save=False)["2026-10-12"]["claude"]["in"], 20)  # carried on in memory
        self.assertEqual(list(self.review.iterdir()), [])

    def test_bad_lines_are_skipped(self):
        self.log(self.cc_root, "C--home/a.jsonl", '{"usage": broken', cc("m1", "2026-10-12"))
        self.assertEqual(self.days()["2026-10-12"]["claude"]["out"], 20)


try:
    import zstandard
except ImportError:  # requirements.txt lists it; the .gz tests still cover the stream reader
    zstandard = None


class Compressed(TokensBase):
    """Codex compresses older rollouts to .jsonl.zst (Oct 2026: 224 Mil tokens the card missed)."""

    def pack(self, plain: Path, suffix: str, remove=True) -> Path:
        data = plain.read_bytes()
        out = plain.with_name(plain.name + suffix)
        if suffix == ".zst":
            out.write_bytes(zstandard.ZstdCompressor().compress(data))
        else:
            import gzip
            out.write_bytes(gzip.compress(data))
        if remove:
            plain.unlink()
        return out

    def use_gz(self):
        cfg = json.loads((self.tmp / "atrium.json").read_text(encoding="utf-8"))
        for src in cfg["live"]["board"]["tokens"]["sources"]:
            if src["kind"] == "codex":
                src["compressed"] = [".zst", ".gz"]
        (self.tmp / "atrium.json").write_text(json.dumps(cfg), encoding="utf-8")

    def rollout(self, rel="2026/10/15/rollout-2026-10-15T09-00-00-abc.jsonl"):
        return self.log(self.cx_root, rel, cx("2026-10-15", 100, 60, 10), cx("2026-10-15", 250, 160, 30))

    @unittest.skipUnless(zstandard, "zstandard not installed")
    def test_a_zst_rollout_is_read(self):
        self.pack(self.rollout(), ".zst")
        self.assertEqual(self.days()["2026-10-15"]["codex"], {"in": 90, "out": 30, "cache_read": 160, "cache_write": 0})
        self.assertEqual(self.days()["2026-10-15"]["codex"]["in"], 90)  # read once, not again each scan

    def test_a_gz_rollout_is_read_when_listed(self):
        self.use_gz()
        p = self.rollout()
        self.log(self.cx_root, p.relative_to(self.cx_root).as_posix(), cx("2026-10-16", 300, 200, 31), end="")
        self.pack(p, ".gz")  # the last line has no newline: a finished archive, so it counts
        days = self.days()
        self.assertEqual(days["2026-10-15"]["codex"]["in"], 90)
        self.assertEqual(days["2026-10-16"]["codex"], {"in": 10, "out": 1, "cache_read": 40, "cache_write": 0})

    def test_gz_is_not_read_unless_listed(self):
        self.pack(self.rollout(), ".gz")
        self.assertNotIn("2026-10-15", self.days())

    @unittest.skipUnless(zstandard, "zstandard not installed")
    def test_a_log_compressed_after_it_was_read_is_not_counted_twice(self):
        p = self.rollout()
        self.assertEqual(self.days()["2026-10-15"]["codex"]["in"], 90)
        self.pack(p, ".zst")
        tokens._mem.clear()  # a later refresh, from the ledger on disk
        self.assertEqual(self.days()["2026-10-15"]["codex"]["in"], 90)

    @unittest.skipUnless(zstandard, "zstandard not installed")
    def test_both_copies_at_once_count_once(self):
        self.pack(self.rollout(), ".zst", remove=False)
        self.assertEqual(self.days()["2026-10-15"]["codex"]["in"], 90)

    def test_lines_added_before_compression_are_picked_up(self):
        self.use_gz()
        p = self.rollout()
        self.days()
        self.log(self.cx_root, p.relative_to(self.cx_root).as_posix(), cx("2026-10-16", 300, 200, 31))
        self.pack(p, ".gz")
        days = self.days()
        self.assertEqual(days["2026-10-15"]["codex"]["in"], 90)
        self.assertEqual(days["2026-10-16"]["codex"]["in"], 10)

    def test_missing_zstandard_says_so_on_the_card(self):
        p = self.rollout()
        p.with_name(p.name + ".zst").write_bytes(b"not read")
        p.unlink()
        real_import = __import__

        def no_zstd(name, *a, **k):
            if name == "zstandard":
                raise ImportError(name)
            return real_import(name, *a, **k)

        with mock.patch("builtins.__import__", no_zstd):
            got = tokens.update({}, NOW, save=True)
            self.assertNotIn("2026-10-15", got["days"])
            note = "1 compressed Codex logs not read (install zstandard)"
            self.assertEqual(got["notes"], [note])
            x = {"words": SHIPPED["live"]["board"]["words"], "now": NOW, "state": {"tasks": {"t": {"history": [
                {"end": "2026-11-13T09:00:00", "lane": "claude", "tokens": {"in": 1, "out": 0, "cache_read": 0,
                                                                            "cache_write": 0}}]}}},
                 "agents": [{"lane": "codex", "label": "Codex"}]}
            self.assertIn(note, board._tokens(x))


class Card(TokensBase):
    def test_all_time_cell_and_per_agent_line(self):
        self.log(self.cc_root, "C--home/a.jsonl", cc("m1", "2026-10-12", i=1000, o=0, cr=0, cw=0))
        self.log(self.cx_root, "2026/11/13/r.jsonl", cx("2026-11-13", 2500, 500, 0))
        state = {"tasks": {"t": {"history": [{"end": "2026-11-13T09:00:00", "lane": "claude", "session_id": "s",
                                              "tokens": {"in": 0, "out": 0, "cache_read": 3000, "cache_write": 0}}]}}}
        x = {"words": SHIPPED["live"]["board"]["words"], "now": NOW, "state": state,
             "agents": [{"lane": "claude", "label": "Claude"}, {"lane": "codex", "label": "Codex"},
                        {"lane": "copilot", "label": "Copilot"}]}
        html = board._tokens(x)
        self.assertIn("all time · since 01 Sep (data from 12 Oct)", html)
        self.assertIn("Claude 4.0k", html)
        self.assertIn("Codex 2.5k", html)
        self.assertIn("Copilot n/a", html)
        self.assertIn('<div class="big mid">6.5k</div>', html)  # all time
        self.assertIn('<div class="big mid">5.5k</div>', html)  # today


def rl(when: dt.datetime, p_used, s_used, p_reset: dt.datetime, s_reset: dt.datetime, info=True, zulu=False,
       limit="codex", p_mins=300, s_mins=10080, jitter=0):
    """One Codex token_count event carrying its rate_limits (as the 24 Nov 2026 rollouts do);
    info=False: the event with no token totals, only the allowance."""
    stamp = (dt.datetime.fromtimestamp(when.timestamp(), dt.timezone.utc).isoformat().replace("+00:00", "Z")
             if zulu else when.isoformat())
    return json.dumps({"timestamp": stamp, "type": "event_msg", "payload": {
        "type": "token_count",
        "info": {"total_token_usage": {"input_tokens": 10, "cached_input_tokens": 0, "cache_write_input_tokens": 0,
                                       "output_tokens": 1}} if info else None,
        "rate_limits": {"limit_id": limit, "limit_name": None,
                        "primary": {"used_percent": p_used, "window_minutes": p_mins,
                                    "resets_at": int(p_reset.timestamp()) + jitter},
                        "secondary": {"used_percent": s_used, "window_minutes": s_mins,
                                      "resets_at": int(s_reset.timestamp())}}}})


H = dt.timedelta(hours=1)
M = dt.timedelta(minutes=1)


class AllowanceBase(TokensBase):
    def setUp(self):
        super().setUp()
        self.a = board.allowance_cfg()
        self.q = next(s for s in SHIPPED["live"]["board"]["tokens"]["sources"] if s["kind"] == "codex")["quota"]
        # the loops are mocked: the real ones read this laptop's processes and logs
        p = mock.patch("atrium.loop.status", side_effect=lambda p, c, now, fresh=False: self.loops.get(p["key"], {"state": "stopped"}))
        p.start()
        self.addCleanup(p.stop)
        self.loops = {}

    def quota(self, *lines, rel="2026/11/13/rollout-a.jsonl", save=True):
        if lines:
            self.log(self.cx_root, rel, *lines)
        return tokens.update({}, NOW, save=save)["quota"]

    def window(self, quota, name="primary"):
        return next(v for v in quota.values() if v["window"] == name)

    def card(self, agents=None, usage=None, state=None):
        x = {"words": SHIPPED["live"]["board"]["words"], "now": NOW, "state": state or {"tasks": {}},
             "agents": agents if agents is not None else [
                 {"lane": "claude", "label": "Claude", "colour": "var(--claude)"},
                 {"lane": "codex", "label": "Codex", "colour": "var(--codex)"}],
             "usage": usage or {}}
        return html.unescape(board._limits(x))


class AllowanceLedger(AllowanceBase):
    """Codex's rate_limits kept in the ledger: one allowance however many sessions report it."""

    def test_samples_are_kept_per_window_and_sessions_share_one_allowance(self):
        r5, rw = NOW + 3 * H, NOW + 4 * 24 * H
        self.log(self.cx_root, "2026/11/13/rollout-a.jsonl", rl(NOW - 40 * M, 10, 20, r5, rw))
        # another session, the same allowance, one reset written 2 s later, an event with no totals
        got = self.quota(rl(NOW - 20 * M, 14, 21, r5, rw, info=False, jitter=2), rel="2026/11/13/rollout-b.jsonl")
        self.assertEqual(sorted(got), ["codex/codex/primary", "codex/codex/secondary"])
        p = self.window(got)
        self.assertEqual([s[1] for s in p["samples"]], [10.0, 14.0])
        self.assertEqual({s[3] for s in p["samples"]}, {int(r5.timestamp())})  # snapped to one window
        self.assertEqual(p["samples"][0][2], 300)

    def test_a_repeated_level_keeps_its_first_and_last_sighting(self):
        r5, rw = NOW + 3 * H, NOW + 4 * 24 * H
        got = self.quota(rl(NOW - 30 * M, 10, 20, r5, rw), rl(NOW - 20 * M, 10, 20, r5, rw),
                         rl(NOW - 5 * M, 10, 20, r5, rw, zulu=True))
        p = self.window(got)
        self.assertEqual([round(s[0]) for s in p["samples"]],
                         [round((NOW - 30 * M).timestamp()), round((NOW - 5 * M).timestamp())])  # Z read as local time
        self.assertAlmostEqual(p["at"], (NOW - 5 * M).timestamp(), places=0)

    def test_a_plateau_run_grows_across_saves_and_fresh_processes(self):
        r5, rw = NOW + 3 * H, NOW + 4 * 24 * H
        self.quota(rl(NOW - 60 * M, 10, 20, r5, rw), rl(NOW - 50 * M, 20, 20, r5, rw), rl(NOW - 40 * M, 20, 20, r5, rw))
        tokens._mem.clear()
        self.log(self.cx_root, "2026/11/13/rollout-b.jsonl", rl(NOW - 20 * M, 20, 20, r5, rw))
        tokens._mem.clear()
        got = self.quota(rl(NOW - 10 * M, 20, 20, r5, rw), rel="2026/11/13/rollout-c.jsonl")
        p = self.window(got)
        self.assertEqual([(round(s[0]), s[1]) for s in p["samples"]],
                         [(round((NOW - 60 * M).timestamp()), 10.0), (round((NOW - 50 * M).timestamp()), 20.0),
                          (round((NOW - 10 * M).timestamp()), 20.0)])  # one run: its start and its newest end

    def test_the_same_observation_from_two_sessions_is_kept_once(self):
        r5, rw = NOW + 3 * H, NOW + 4 * 24 * H
        line = rl(NOW - 30 * M, 10, 20, r5, rw)
        self.log(self.cx_root, "2026/11/13/rollout-a.jsonl", line)
        got = self.quota(line, rel="2026/11/13/rollout-b.jsonl")
        self.assertEqual(len(self.window(got)["samples"]), 1)
        self.assertEqual(len(self.window(got, "secondary")["samples"]), 1)

    def test_samples_survive_a_fresh_process_and_old_ones_are_dropped(self):
        r5, rw = NOW + 3 * H, NOW + 4 * 24 * H
        old = NOW - (self.q["keep_h"] + 1) * H
        self.quota(rl(old, 1, 2, old + 2 * H, rw), rl(NOW - 10 * M, 30, 40, r5, rw))
        tokens._mem.clear()
        got = self.quota()
        self.assertEqual([s[1] for s in self.window(got)["samples"]], [30.0])
        self.assertEqual([s[1] for s in self.window(got, "secondary")["samples"]], [40.0])

    def test_an_allowance_not_seen_for_keep_h_is_dropped(self):
        long_ago = NOW - (self.q["keep_h"] + 1) * H
        self.assertEqual(self.quota(rl(long_ago, 5, 5, long_ago + H, long_ago + 2 * H)), {})

    def test_malformed_rate_limits_are_skipped(self):
        bad = json.loads(rl(NOW - 5 * M, 5, 5, NOW + H, NOW + 2 * H))
        bad["payload"]["rate_limits"]["primary"]["used_percent"] = "lots"
        bad["payload"]["rate_limits"]["secondary"] = None
        got = self.quota(json.dumps(bad))
        self.assertEqual(got, {})
        self.assertEqual(self.days()["2026-11-13"]["codex"]["out"], 1)  # its tokens still count

    def test_a_source_without_quota_reports_none(self):
        cfg = json.loads((self.tmp / "atrium.json").read_text(encoding="utf-8"))
        for s in cfg["live"]["board"]["tokens"]["sources"]:
            s.pop("quota", None)
        (self.tmp / "atrium.json").write_text(json.dumps(cfg), encoding="utf-8")
        self.assertEqual(self.quota(rl(NOW - 5 * M, 5, 5, NOW + H, NOW + 2 * H)), {})


class AllowanceForecast(AllowanceBase):
    """usage_ledger.forecast: remaining, the reset, and when it would run out."""

    def entry(self, points, reset, mins=300, at=None):
        rows = [[(NOW - ago).timestamp(), used, mins, int(reset.timestamp())] for ago, used in points]
        return {"agent": "codex", "limit": "codex", "window": "primary", "samples": rows,
                "at": (NOW - at).timestamp() if at is not None else rows[-1][0]}

    def test_runs_out_before_the_reset_at_the_recent_rate(self):
        # 10 % per 10 min, 40 % used now: 60 % left lasts 60 min, the reset is 3 h off
        f = tokens.forecast(self.entry([(30 * M, 10), (20 * M, 20), (10 * M, 30), (0 * M, 40)], NOW + 3 * H), NOW, self.a)
        self.assertEqual(f["state"], "runs_out")
        self.assertEqual(f["left"], 60)
        self.assertAlmostEqual((f["out_at"] - NOW).total_seconds(), 3600, delta=1)

    def test_lasts_to_the_reset(self):
        f = tokens.forecast(self.entry([(60 * M, 10), (30 * M, 11), (0 * M, 12)], NOW + H), NOW, self.a)
        self.assertEqual(f["state"], "lasts")
        self.assertGreater(f["out_at"], f["reset"])

    def test_insufficient_samples_give_no_forecast(self):
        two = self.entry([(30 * M, 10), (0 * M, 20)], NOW + 3 * H)
        self.assertEqual(tokens.forecast(two, NOW, self.a)["state"], "few")
        quick = self.entry([(2 * M, 10), (M, 11), (0 * M, 12)], NOW + 3 * H)  # under min_span_min
        self.assertEqual(tokens.forecast(quick, NOW, self.a)["state"], "few")
        self.assertIsNone(tokens.forecast({"samples": []}, NOW, self.a))

    def test_only_the_current_window_counts_after_a_reset(self):
        old, new = NOW - 30 * M, NOW + 4 * H
        rows = self.entry([(90 * M, 50), (70 * M, 70), (50 * M, 90)], old)["samples"]
        rows += self.entry([(20 * M, 1), (0 * M, 2)], new)["samples"]
        f = tokens.forecast({"window": "primary", "samples": rows, "at": rows[-1][0]}, NOW, self.a)
        self.assertEqual((f["state"], f["left"]), ("few", 98))  # the old window's climb is not this one's
        self.assertEqual(f["reset"], dt.datetime.fromtimestamp(int(new.timestamp())))

    def test_a_reset_passed_since_last_seen_is_a_fresh_window(self):
        f = tokens.forecast(self.entry([(80 * M, 70), (70 * M, 95)], NOW - 10 * M), NOW, self.a)
        self.assertEqual((f["state"], f["left"]), ("reset", 100))

    def test_stale_observations_give_no_forecast(self):
        ago = (self.a["stale_min"] + 5) * M
        f = tokens.forecast(self.entry([(ago + 30 * M, 10), (ago + 15 * M, 20), (ago, 30)], NOW + 3 * H), NOW, self.a)
        self.assertEqual((f["state"], f["left"]), ("stale", 70))

    def test_used_up_and_not_rising(self):
        out = tokens.forecast(self.entry([(0 * M, 100)], NOW + H), NOW, self.a)
        self.assertEqual((out["state"], out["left"]), ("out", 0))
        flat = self.entry([(40 * M, 20), (20 * M, 20), (0 * M, 20)], NOW + 3 * H)
        self.assertEqual(tokens.forecast(flat, NOW, self.a)["state"], "steady")


class AllowancePlateau(AllowanceBase):
    """From the session logs through the ledger to the forecast: a flat stretch is evidence
    (Codex review 3, 25 Nov 2026)."""

    def climb_then_flat(self, *, sessions=1):
        # 1 % a minute from 10 to 40 over 30 min, then 40 % for the last 90 min, every 10 min
        r5, rw = NOW + 3 * H, NOW + 4 * 24 * H
        pts = [(120 - 10 * i, 10 + 10 * i) for i in range(4)] + [(80 - 10 * i, 40) for i in range(9)]
        for n in range(sessions):
            self.log(self.cx_root, f"2026/11/13/rollout-{n}.jsonl",
                     *(rl(NOW - ago * M, used, 20, r5, rw, jitter=n) for ago, used in pts))
        return self.window(self.quota())

    def test_a_climb_then_a_plateau_no_longer_runs_out_at_the_old_rate(self):
        p = self.climb_then_flat()
        f = tokens.forecast(p, NOW, self.a)
        # the climb alone (1 %/min, 60 % left) would run out in an hour, well before the 3 h reset
        self.assertEqual(f["state"], "lasts")
        self.assertEqual(f["left"], 60)
        self.assertGreater(f["out_at"], f["reset"])
        self.assertAlmostEqual(p["samples"][-1][0], (NOW - 0 * M).timestamp(), places=0)

    def test_duplicate_sessions_give_the_same_samples_and_forecast(self):
        one = self.climb_then_flat()
        f1 = tokens.forecast(one, NOW, self.a)
        tokens._mem.clear()
        for p in self.cx_root.rglob("*.jsonl"):
            p.unlink()
        tokens.ledger_path().unlink()
        three = self.climb_then_flat(sessions=3)  # three sessions, resets a second or two apart
        self.assertEqual(three["samples"], one["samples"])
        self.assertEqual(tokens.forecast(three, NOW, self.a), f1)

    def test_a_plateau_alone_keeps_both_ends(self):
        r5, rw = NOW + 3 * H, NOW + 4 * 24 * H
        p = self.window(self.quota(*(rl(NOW - ago * M, 25, 20, r5, rw) for ago in (60, 40, 20, 0))))
        self.assertEqual([round(s[0]) for s in p["samples"]],
                         [round((NOW - 60 * M).timestamp()), round(NOW.timestamp())])
        f = tokens.forecast(p, NOW, self.a)
        self.assertEqual((f["state"], f["left"]), ("few", 75))  # one level seen twice: under min_samples, no rate

    def test_an_older_ledger_without_the_plateau_end_still_counts_it(self):
        # saved before plateaus were kept: the samples stop at the climb, "at" is the newest sighting
        rows = [[(NOW - ago * M).timestamp(), float(u), 300, int((NOW + 3 * H).timestamp())]
                for ago, u in ((120, 10), (110, 20), (100, 30), (90, 40))]
        old = {"agent": "codex", "limit": "codex", "window": "primary", "samples": rows, "at": NOW.timestamp()}
        self.assertEqual(tokens.forecast(old, NOW, self.a)["state"], "lasts")
        climb = dict(old, at=rows[-1][0])
        self.assertEqual(tokens.forecast(climb, NOW - 90 * M, self.a)["state"], "runs_out")


class AllowanceCard(AllowanceBase):
    """The Limits card's allowance rows."""

    def words(self):
        return self.a["words"]

    def test_codex_windows_show_left_reset_and_forecast(self):
        r5, rw = NOW + 3 * H, NOW + 2 * 24 * H
        self.quota(*(rl(NOW - (30 - 10 * i) * M, 10 * (i + 1), 20, r5, rw) for i in range(4)))
        page, w = self.card(), self.words()
        self.assertIn(w["heading"], page)
        self.assertIn(w["row_name"].format(label="Codex", window="5 h"), page)
        self.assertIn(w["row_name"].format(label="Codex", window="week"), page)
        five = w["left"].format(left=60, reset=r5.strftime("%H:%M"), **{"in": "3 h 0 min"})
        self.assertIn(five + w["join"] + w["runs_out"].format(time=(NOW + H).strftime("%H:%M"), **{"in": "1 h 0 min"}), page)
        self.assertIn("width:60%", page)
        self.assertIn(w["few"], page)  # the weekly window has one sample only
        self.assertLess(page.index("5 h"), page.index("week"))
        self.assertIn('class="cd warn"', page)

    def test_missing_claude_allowance_is_unknown_not_zero(self):
        page = self.card()
        self.assertIn(self.words()["unknown"].format(why=self.words()["no_quota"]), page)
        # Codex reports one but none is in its logs yet
        self.assertIn(self.words()["unknown"].format(why=self.words()["no_samples"]), page)

    def test_loops_sharing_the_claude_allowance_are_grouped_with_their_reset_records(self):
        until = NOW + 2 * H
        self.loops = {"roblox": {"state": "sleeping", "until": until}, "atrium": {"state": "limit", "until": None}}
        page, w = self.card(), self.words()
        names = [p["name"] for p in SHIPPED["live"]["board"]["loop"]["projects"]]
        users = w["users_join"].join([w["user_lane"].format(label="Claude")] + [w["user_loop"].format(name=n) for n in names])
        self.assertIn(w["shared"].format(users=users), page)
        self.assertIn(w["loop_sleeping"].format(who=names[0], time=until.strftime("%H:%M")), page)
        self.assertIn(w["loop_limit"].format(who=names[1]), page)
        self.assertIn(w["unknown_held"].format(time=until.strftime("%H:%M")), page)  # used up until the record's reset

    def test_lane_records_and_orchestras_estimate(self):
        until = NOW + 5 * H
        agents = [{"lane": "codex", "label": "Codex", "colour": "var(--codex)", "until": until.isoformat()}]
        page, w = self.card(agents=agents, usage={"codex": {"allowance_left_pct": 41.6}}), self.words()
        self.assertIn(w["lane_limited"].format(who="Codex", time=until.strftime("%H:%M")), page)
        self.assertIn(w["lane_plan"].format(who="Codex", left=42), page)

    def test_a_stale_observation_says_when_it_was_seen(self):
        seen = NOW - (self.a["stale_min"] + 30) * M
        self.quota(rl(seen, 25, 30, NOW + H, NOW + 3 * 24 * H))
        page = self.card()
        self.assertIn(self.words()["stale"].format(left=75, ago="2 h 0 min", reset=(NOW + H).strftime("%H:%M")), page)

    def test_a_broken_allowance_keeps_the_lane_rows(self):
        with mock.patch.object(tokens, "forecast", side_effect=RuntimeError("boom")):
            self.quota(rl(NOW - 5 * M, 5, 5, NOW + H, NOW + 2 * H))
            page = self.card()
        self.assertIn(self.words()["cant"].format(why="RuntimeError"), page)
        self.assertIn(SHIPPED["live"]["board"]["words"]["limit_none"], page)

    def test_off_shows_no_allowance_rows(self):
        cfg = json.loads((self.tmp / "atrium.json").read_text(encoding="utf-8"))
        cfg["live"]["board"]["allowance"]["on"] = False
        (self.tmp / "atrium.json").write_text(json.dumps(cfg), encoding="utf-8")
        self.assertNotIn(self.words()["heading"], self.card())


if __name__ == "__main__":
    unittest.main()
