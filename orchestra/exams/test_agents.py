"""exams/agents.py: the agent wrappers, with every CLI and process faked."""
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from orchestra.exams import agents  # noqa: E402
from orchestra.exams.core import Reply  # noqa: E402


class AgentsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cwd = Path(tmp.name)

    def patch_lanes(self, lanes):
        return mock.patch.object(agents, "_lanes", return_value=lanes)

    def test_env_strips_claude_and_api_variables(self):
        env = {"CLAUDECODE": "1", "CLAUDE_CODE_X": "1", "ANTHROPIC_API_KEY": "k", "KEEP": "v"}
        with mock.patch.dict(agents.os.environ, env, clear=True):
            self.assertEqual(agents._env(), {"KEEP": "v"})

    def test_exe_finds_an_existing_path_or_which(self):
        self.assertEqual(agents._exe(str(self.cwd)), str(self.cwd))
        with mock.patch.object(agents.shutil, "which", return_value=None):
            self.assertIsNone(agents._exe("no-such-binary-xyz"))

    def test_codex_and_claude_unavailable_without_a_lane(self):
        with self.patch_lanes({}):
            self.assertTrue(agents.codex("q", self.cwd, 5).unavailable)
            self.assertTrue(agents.claude("q", self.cwd, 5).unavailable)

    def test_codex_prefers_the_last_message_file(self):
        calls = []

        def fake_run(argv, **kw):
            calls.append((argv, kw))
            (self.cwd / argv[argv.index("-o") + 1]).write_text(" final answer \n", encoding="utf-8")
            return Reply(text="noise")

        with self.patch_lanes({"codex": [sys.executable, "exec", "-"]}), \
                mock.patch.object(agents, "run_proc", side_effect=fake_run):
            r = agents.codex("question", self.cwd, 5)
        self.assertEqual(r.text, "final answer")
        argv, kw = calls[0]
        self.assertEqual(argv[0], sys.executable)
        self.assertEqual(argv[-1], "-")
        self.assertEqual(kw["stdin"], "question")
        self.assertFalse(Path(argv[argv.index("-o") + 1]).exists())

    def test_codex_keeps_stdout_when_no_last_file(self):
        with self.patch_lanes({"codex": [sys.executable, "exec"]}), \
                mock.patch.object(agents, "run_proc", return_value=Reply(text="stdout")):
            self.assertEqual(agents.codex("q", self.cwd, 5).text, "stdout")

    def test_claude_takes_the_last_result_line(self):
        out = "\n".join(["not json", json.dumps({"result": "first"}), json.dumps({"result": 42}), "tail"])
        with self.patch_lanes({"claude": [sys.executable, "-p"]}), \
                mock.patch.object(agents, "run_proc", return_value=Reply(text=out)):
            self.assertEqual(agents.claude("q", self.cwd, 5).text, "42")

    def test_claude_without_result_keeps_text(self):
        with self.patch_lanes({"claude": [sys.executable]}), \
                mock.patch.object(agents, "run_proc", return_value=Reply(text="plain")):
            self.assertEqual(agents.claude("q", self.cwd, 5).text, "plain")

    def test_copilot_and_gemini_unavailable_when_cli_missing(self):
        with mock.patch.object(agents, "_npm_entry", return_value=None):
            self.assertTrue(agents.copilot("q", self.cwd, 5).unavailable)
            self.assertTrue(agents.gemini("q", self.cwd, 5).unavailable)
        with mock.patch.object(agents, "_npm_entry", return_value="entry.js"), \
                mock.patch.object(agents.shutil, "which", return_value=None):
            self.assertTrue(agents.copilot("q", self.cwd, 5).unavailable)

    def test_copilot_runs_node_with_the_prompt(self):
        with mock.patch.object(agents, "_npm_entry", return_value="entry.js"), \
                mock.patch.object(agents.shutil, "which", return_value="node"), \
                mock.patch.object(agents, "run_proc", return_value=Reply(text="hi")) as run:
            self.assertEqual(agents.copilot("the prompt", self.cwd, 5).text, "hi")
        argv = run.call_args.args[0]
        self.assertEqual(argv[:2], ["node", "entry.js"])
        self.assertIn("the prompt", argv)

    def test_npm_entry_delegates_to_the_runner(self):
        from orchestra import runner
        with mock.patch.object(runner, "npm_bin", return_value="x.js") as nb:
            self.assertEqual(agents._npm_entry("pkg", "bin"), "x.js")
        nb.assert_called_once_with("pkg", "bin")

    def test_lanes_delegates_to_the_runner(self):
        from orchestra import runner
        with mock.patch.object(runner, "lanes", return_value={"a": 1}):
            self.assertEqual(agents._lanes(), {"a": 1})

    def test_opinion_picks_the_last_json_line_with_an_answer(self):
        text = "\n".join([json.dumps({"answer": "old"}), "{bad json", json.dumps({"x": 1}),
                          json.dumps({"answer": "new"}), "trailer"])
        self.assertEqual(agents._opinion(text), {"answer": "new"})
        self.assertIsNone(agents._opinion("nothing here"))
        self.assertIsNone(agents._opinion(""))
        self.assertIsNone(agents._opinion(None))

    def test_gemini_sends_the_prompt_on_stdin(self):
        with mock.patch.object(agents, "_npm_entry", return_value="g.js"), \
                mock.patch.object(agents.shutil, "which", return_value="node"), \
                mock.patch.object(agents, "run_proc", return_value=Reply(text="ok")) as run:
            self.assertEqual(agents.gemini("ask", self.cwd, 5).text, "ok")
        self.assertEqual(run.call_args.kwargs["stdin"], "ask")

    def test_available_filters_by_only(self):
        with mock.patch.object(agents, "ollama_models", return_value=["m1"]):
            self.assertEqual(set(agents.available(only="local")), {"local:m1"})
            self.assertEqual(set(agents.available(only="claude")), {"claude"})
            self.assertNotIn("claude", agents.available())
            self.assertIn("claude", agents.available(include_claude=True))

    def test_ollama_models_is_empty_for_a_reply_that_is_not_ollamas(self):
        for body in ("[]", '{"models": null}', '{"models": ["just-a-name"]}', "not json"):
            response = mock.MagicMock()
            response.__enter__.return_value = io.StringIO(body)
            with self.subTest(body=body), mock.patch.object(agents.urllib.request, "urlopen", return_value=response):
                self.assertEqual(agents.ollama_models(), [])
        response = mock.MagicMock()
        response.__enter__.return_value = io.StringIO('{"models": [{"name": "m1"}]}')
        with mock.patch.object(agents.urllib.request, "urlopen", return_value=response):
            self.assertEqual(agents.ollama_models(), ["m1"])


if __name__ == "__main__":
    unittest.main()
