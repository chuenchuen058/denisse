"""Dispatch tests for tutor.__main__._run and its per-subcommand helpers, on
stubbed dependencies (no vault, Ollama or Anki), plus the size limit.

    python tests/test_tutor_main.py
"""
import ast
import contextlib
import io
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tutor import __main__ as tm

MAX_FUNCTION_LINES = 40
MOD = types.SimpleNamespace(title="Mod", slug="mod")


def ns(cmd, **kw):
    base = dict(cmd=cmd, module="m", dry=False, week=None, topic=None, text=[], status=False,
                minutes=None, submit=None, file=None, page=None, follow=None, question=["q"],
                notes_only=False, json=False)
    base.update(kw)
    return types.SimpleNamespace(**base)


def call(a, **kw):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = tm._run(a, "P", "anki", {"local": 1}, "core", "checks")
    return rc, out.getvalue()


class SizeLimit(unittest.TestCase):
    def test_every_function_is_short(self):
        tree = ast.parse(Path(tm.__file__).read_text(encoding="utf-8"))
        for n in ast.walk(tree):
            if isinstance(n, ast.FunctionDef) and n.name != "main":  # main is outside this task
                self.assertLessEqual(n.end_lineno - n.lineno + 1, MAX_FUNCTION_LINES, n.name)


class Interactive(unittest.TestCase):
    def test_simple_modules_get_their_arguments(self):
        for cmd, modname, attrs in (("mock", "mock", {}), ("drill", "drill", {}), ("dive", "dive", {}),
                                    ("study", "study", {}), ("session", "session", {}),
                                    ("classroom", "classroom", {})):
            with self.subTest(cmd=cmd):
                stub = types.SimpleNamespace(run_cli=mock.Mock(return_value=7))
                with mock.patch.dict(sys.modules, {"tutor." + modname: stub}), \
                        mock.patch.object(tm, "_module", return_value=MOD), \
                        mock.patch.object(tm.don, "migrate", return_value=[]):
                    import tutor
                    with mock.patch.object(tutor, modname, stub, create=True):
                        self.assertEqual(call(ns(cmd))[0], 7)
                self.assertEqual(stub.run_cli.call_count, 1)

    def test_session_and_classroom_stop_on_unknown_module(self):
        for cmd in ("session", "classroom"):
            stub = types.SimpleNamespace(run_cli=mock.Mock())
            import tutor
            with mock.patch.dict(sys.modules, {"tutor." + cmd: stub}), \
                    mock.patch.object(tutor, cmd, stub, create=True), \
                    mock.patch.object(tm, "_module", return_value=None):
                self.assertEqual(call(ns(cmd))[0], 1)
            stub.run_cli.assert_not_called()


class Consult(unittest.TestCase):
    def stub(self, answered):
        return types.SimpleNamespace(
            from_notes=mock.Mock(return_value="N"), consult=mock.Mock(return_value="R"),
            answered=lambda r: answered, render=lambda r: "rendered " + r,
            record=mock.Mock(return_value={"touched": ["f"]}))

    def run_consult(self, stub, **kw):
        import tutor
        with mock.patch.dict(sys.modules, {"tutor.consult": stub}), \
                mock.patch.object(tutor, "consult", stub, create=True), \
                mock.patch.object(tm.don, "commit") as commit:
            return call(ns("consult", **kw)), commit

    def test_notes_only_records_nothing(self):
        stub = self.stub(True)
        (rc, out), commit = self.run_consult(stub, notes_only=True)
        self.assertEqual((rc, out.strip()), (0, "rendered N"))
        stub.consult.assert_not_called()
        commit.assert_not_called()

    def test_answered_is_recorded_and_committed(self):
        stub = self.stub(True)
        (rc, out), commit = self.run_consult(stub)
        self.assertEqual((rc, out.strip()), (0, "rendered R"))
        commit.assert_called_once()

    def test_unanswered_exits_1_and_records_nothing(self):
        stub = self.stub(False)
        (rc, _), commit = self.run_consult(stub)
        self.assertEqual(rc, 1)
        stub.record.assert_not_called()


class Chat(unittest.TestCase):
    def test_each_chat_command_prints_its_tool(self):
        import tutor
        stub = types.SimpleNamespace(explain=lambda t, m: "ex", quiz=lambda m, t: "qz",
                                     weak_topics=lambda m: "wk", exam_question=lambda m, t: "em",
                                     mark_answer=lambda t, m: "mk")
        with mock.patch.dict(sys.modules, {"tutor.chat": stub}), mock.patch.object(tutor, "chat", stub, create=True):
            for cmd, want in (("explain", "ex"), ("quiz", "qz"), ("weak", "wk"), ("exam", "em"), ("mark", "mk")):
                rc, out = call(ns(cmd))
                self.assertEqual((rc, out.strip()), (0, want))
        self.assertEqual((stub.PATHS, stub.BACKGROUND), ("P", False))


class Data(unittest.TestCase):
    def test_ingest_dry_does_not_migrate_and_failure_exits_1(self):
        res = {"touched": [], "notes": [], "incomplete": [], "unchanged": [], "failed": ["x"]}
        with mock.patch.object(tm.ingest, "run", return_value=res) as run, \
                mock.patch.object(tm.don, "migrate") as mig, mock.patch.object(tm.don, "commit"), \
                mock.patch.object(tm.rules, "handoff") as hand:
            self.assertEqual(call(ns("ingest", dry=True))[0], 1)
        mig.assert_not_called()
        hand.assert_not_called()
        self.assertFalse(run.call_args.kwargs["apply"])

    def test_ingest_applied_migrates_and_hands_off(self):
        res = {"touched": [], "notes": [], "incomplete": [], "unchanged": [], "failed": []}
        with mock.patch.object(tm.ingest, "run", return_value=res), \
                mock.patch.object(tm.don, "migrate", return_value=["m"]) as mig, \
                mock.patch.object(tm.don, "commit") as commit, mock.patch.object(tm.rules, "handoff") as hand:
            self.assertEqual(call(ns("ingest"))[0], 0)
        mig.assert_called_once()
        self.assertEqual(commit.call_count, 2)
        hand.assert_called_once()

    def test_topics_missing_map_and_unknown_module(self):
        with mock.patch.object(tm, "_module", return_value=None):
            self.assertEqual(call(ns("topics"))[0], 1)
        with mock.patch.object(tm, "_module", return_value=MOD), mock.patch.object(tm.topics, "load", return_value=None):
            rc, out = call(ns("topics"))
        self.assertEqual(rc, 1)
        self.assertIn("Mod", out)
        with mock.patch.object(tm, "_module", return_value=MOD), mock.patch.object(tm.topics, "load", return_value={"a": 1}):
            rc, out = call(ns("topics"))
        self.assertEqual((rc, '"a": 1' in out), (0, True))


class Migrating(unittest.TestCase):
    def patches(self):
        return (mock.patch.object(tm.don, "migrate", return_value=["m"]), mock.patch.object(tm.don, "commit"),
                mock.patch.object(tm.rules, "handoff"))

    def test_cards_failure_only_exits_1(self):
        out = {"touched": [], "cards": [], "made": [], "held": [], "failed": ["x"]}
        mig, commit, hand = self.patches()
        with mig, commit, hand, mock.patch.object(tm, "_module", return_value=MOD), \
                mock.patch.object(tm.rules, "check_kinds"), mock.patch.object(tm.cards, "run", return_value=out), \
                mock.patch.object(tm.rules, "on", return_value=True), mock.patch.object(tm, "_sync") as sync:
            self.assertEqual(call(ns("cards"))[0], 1)
        sync.assert_not_called()

    def test_progress_scopes_to_module(self):
        mig, commit, hand = self.patches()
        with mig as m, commit, hand as h, mock.patch.object(tm, "_module", return_value=MOD), \
                mock.patch.object(tm.progress, "run", return_value={"touched": [], "records": [1]}) as run:
            self.assertEqual(call(ns("progress"))[0], 0)
        self.assertEqual(run.call_args.args[1], [MOD])
        self.assertEqual(m.call_count, 1)
        self.assertEqual(h.call_args.args[1], "progress")

    def test_anki_sync_is_the_fallthrough(self):
        out = {"synced": {"a": {"added": 1, "updated": 2}}, "scoped": {"a": {"suspended": 3, "unsuspended": 4}},
               "reachable": True}
        mig, commit, hand = self.patches()
        with mig, commit, hand as h, mock.patch.object(tm, "_sync", return_value=out):
            self.assertEqual(call(ns("anki-sync", module=None))[0], 0)
        kw = h.call_args.kwargs
        self.assertEqual((kw["added"], kw["updated"], kw["suspended"], kw["unsuspended"]), (1, 2, 3, 4))

    def test_unknown_module_stops_progress_and_sync(self):
        mig, commit, hand = self.patches()
        with mig, commit, hand, mock.patch.object(tm, "_module", return_value=None):
            self.assertEqual(call(ns("progress"))[0], 1)
            self.assertEqual(call(ns("anki-sync"))[0], 1)


if __name__ == "__main__":
    unittest.main()
