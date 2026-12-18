"""Pins Brain._execute_tool: the gate, the per-tool handlers and the bookkeeping.

No model calls and no filesystem: tools.TOOL_FUNCTIONS / _run_tool are mocked.

    python tests/test_brain_execute_tool.py
"""
import ast
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import brain

ERR = brain.CONFIG["tool_errors"]


class ExecuteTool(unittest.TestCase):
    def setUp(self):
        self.brain = brain.Brain.__new__(brain.Brain)  # no Ollama needed
        self.calls = []
        self.outputs = {}

        def fake_run(name, args, confirm, used_once):
            self.calls.append((name, dict(args)))
            return self.outputs.get(name, f"{name} ok")

        patches = [
            mock.patch.object(brain, "_run_tool", fake_run),
            mock.patch.object(brain.tool_policy, "refuse", lambda *a, **k: ""),
            mock.patch.object(brain.tool_policy, "refuse_after", lambda *a, **k: ""),
            mock.patch.object(brain.tool_policy, "allowed_unoffered", lambda n: False),
            mock.patch.object(brain.tools, "prepare_args", lambda n, a, u, h: a),
            mock.patch.object(brain, "_vault_query", lambda text: ""),
            mock.patch.dict(brain.tools.TOOL_FUNCTIONS,
                            {n: object() for n in ("search_vault", "add_task", "find_files",
                                                   "recall", "get_time")}),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def turn(self, **kw):
        base = dict(messages=[], latest_user="hello", confirm=None, tool_outputs={},
                    used_once=set(), blocked_after=set(), turn_results=[],
                    successful_tools=set(), intent_text="", handoff_context="",
                    offered_names={"search_vault", "add_task", "find_files", "recall", "get_time"},
                    last_round=False)
        base.update(kw)
        return SimpleNamespace(**base)

    def test_last_round_refuses_without_running(self):
        t = self.turn(last_round=True)
        self.assertEqual(self.brain._execute_tool(t, "get_time", {}), ERR["last_round"])
        self.assertEqual(self.calls, [])

    def test_unknown_tool_name(self):
        t = self.turn()
        self.assertEqual(self.brain._execute_tool(t, "no_such", {}),
                         ERR["no_such_tool"].format(name="no_such"))
        self.assertEqual(t.turn_results, [ERR["no_such_tool"].format(name="no_such")])

    def test_unoffered_tool_is_refused(self):
        t = self.turn(offered_names=set())
        self.assertEqual(self.brain._execute_tool(t, "get_time", {}),
                         ERR["not_offered"].format(name="get_time"))
        self.assertEqual(self.calls, [])

    def test_plain_tool_runs_and_is_recorded(self):
        t = self.turn()
        self.assertEqual(self.brain._execute_tool(t, "get_time", {"a": 1}), "get_time ok")
        self.assertEqual(self.calls, [("get_time", {"a": 1})])
        self.assertEqual(t.tool_outputs, {"get_time": "get_time ok"})
        self.assertEqual(t.turn_results, ["get_time ok"])
        self.assertIn("get_time", t.successful_tools)

    def test_policy_refusal_is_returned(self):
        with mock.patch.object(brain.tool_policy, "refuse", lambda *a, **k: "no"):
            self.assertEqual(self.brain._execute_tool(self.turn(), "get_time", {}), "no")
        self.assertEqual(self.calls, [])

    def test_repeat_call_is_refused(self):
        self.brain._retry_avoid = {brain._call_key("get_time", {})}
        self.assertEqual(self.brain._execute_tool(self.turn(), "get_time", {}),
                         ERR["retry_repeated"].format(name="get_time"))

    def test_add_task_drops_a_due_date_the_user_did_not_say(self):
        with mock.patch.object(brain, "_due_said", lambda due, text: False):
            self.brain._execute_tool(self.turn(), "add_task", {"title": "x", "due": "friday"})
        self.assertEqual(self.calls, [("add_task", {"title": "x", "due": ""})])

    def test_add_task_keeps_a_due_date_the_user_said(self):
        with mock.patch.object(brain, "_due_said", lambda due, text: True):
            self.brain._execute_tool(self.turn(), "add_task", {"title": "x", "due": "friday"})
        self.assertEqual(self.calls, [("add_task", {"title": "x", "due": "friday"})])

    def test_search_vault_uses_the_known_query(self):
        with mock.patch.object(brain, "_vault_query", lambda text: "known"), \
                mock.patch("instincts.wants_vault_overview", lambda text, *a: False):
            self.brain._execute_tool(self.turn(), "search_vault", {"query": "model wrote"})
        self.assertEqual(self.calls, [("search_vault", {"query": "known"})])

    def test_find_files_retries_a_glob_as_a_plain_word(self):
        results = iter(["No files matching *.cv", "found cv"])
        brain_run = lambda name, args, confirm, used: (self.calls.append((name, dict(args))),
                                                       next(results))[1]
        with mock.patch.object(brain, "_run_tool", brain_run):
            out = self.brain._execute_tool(self.turn(), "find_files", {"query": "*.cv"})
        self.assertEqual(out, "found cv")
        self.assertEqual(self.calls[1], ("find_files", {"query": "cv"}))

    def test_find_files_miss_falls_back_to_the_vault_once(self):
        self.outputs = {"find_files": "No files matching x", "search_vault": "note says y"}
        notes = mock.Mock()
        notes.search.return_value = True
        with mock.patch.dict(brain.tool_router._COMPILED, {"notes": notes}):
            t = self.turn()
            out = self.brain._execute_tool(t, "find_files", {"query": "x"})
        self.assertTrue(out.startswith("No files matching x"))
        self.assertTrue(out.endswith("note says y"))
        self.assertEqual(t.tool_outputs["search_vault"], "note says y")
        self.assertIn("search_vault", t.successful_tools)

    def test_recall_also_reads_the_vault_when_a_query_is_known(self):
        self.outputs = {"recall": "one fact", "search_vault": "notes"}
        with mock.patch.object(brain, "_vault_query", lambda text: "projects"):
            t = self.turn()
            out = self.brain._execute_tool(t, "recall", {})
        self.assertTrue(out.startswith("one fact"))
        self.assertTrue(out.endswith("notes"))
        self.assertEqual(self.calls[-1], ("search_vault", {"query": "projects"}))

    def test_recall_without_a_known_query_does_not_search(self):
        self.brain._execute_tool(self.turn(), "recall", {})
        self.assertEqual([c[0] for c in self.calls], ["recall"])


class Size(unittest.TestCase):
    def test_execute_tool_stays_small(self):
        tree = ast.parse((ROOT / "brain.py").read_text(encoding="utf-8"))
        fn = next(n for n in ast.walk(tree)
                  if isinstance(n, ast.FunctionDef) and n.name == "_execute_tool")
        self.assertLessEqual(fn.end_lineno - fn.lineno + 1, 25)


if __name__ == "__main__":
    unittest.main()
