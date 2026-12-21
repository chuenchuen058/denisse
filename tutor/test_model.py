"""tutor/model.py ollama_call: the request it builds and how it reads the reply.

local_llm.chat is replaced for every test, so no Ollama server is reached.

    .venv\\Scripts\\python.exe -m unittest tutor.test_model -v
"""
from __future__ import annotations

import json
import os
import sys
import unittest
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

import local_llm  # noqa: E402
from ollama_output import schema_from_example  # noqa: E402
from tutor import model  # noqa: E402

_M = model._M


class OllamaCallTest(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.reply = {"message": {"role": "assistant", "content": '{"outcomes": ["x"]}'}}

        def fake_chat(job=None, **kw):
            self.calls.append({"job": job, **kw})
            return self.reply

        patcher = mock.patch.object(local_llm, "chat", side_effect=fake_chat)
        self.chat = patcher.start()
        self.addCleanup(patcher.stop)
        named = mock.patch.object(model, "model_name", return_value="stub-model:1b")
        named.start()
        self.addCleanup(named.stop)

    def last(self):
        self.assertEqual(len(self.calls), 1)
        return self.calls[0]

    def test_returns_reply_content(self):
        self.assertEqual(model.ollama_call("sys", "usr"), '{"outcomes": ["x"]}')

    def test_reply_as_client_object(self):
        msg = mock.Mock(content="plain text")
        self.reply = mock.Mock(message=msg)
        self.assertEqual(model.ollama_call("s", "u"), "plain text")

    def test_empty_reply_is_empty_string(self):
        self.reply = {"message": {"content": None}}
        self.assertEqual(model.ollama_call("s", "u"), "")

    def test_messages_model_and_defaults(self):
        model.ollama_call("the system", "the user")
        c = self.last()
        self.assertEqual(c["messages"], [{"role": "system", "content": "the system"},
                                         {"role": "user", "content": "the user"}])
        self.assertEqual(c["model"], "stub-model:1b")
        self.assertEqual(c["keep_alive"], _M["keep_alive"])
        self.assertEqual(c["options"], {"temperature": _M["temperature"]})
        self.assertEqual(c["structured"], _M["structured_output"])

    def test_options_laid_over_defaults(self):
        tweak = {"temperature": _M["temperature"] + 0.3, "repeat_penalty": 1.7}
        model.ollama_call("s", "u", tweak)
        self.assertEqual(self.last()["options"], tweak)

    def test_no_schema_no_format_no_validator(self):
        model.ollama_call("s", "u")
        c = self.last()
        self.assertIsNone(c["schema"])
        self.assertIsNone(c["valid"])

    def test_schema_converted_and_reply_validated(self):
        example = model._PR["schema"]
        model.ollama_call("s", "u", schema=example)
        c = self.last()
        self.assertEqual(c["schema"], schema_from_example(json.loads(example)))
        self.assertTrue(c["valid"]('{"outcomes": []}'))
        self.assertFalse(c["valid"]("no json here"))

    def test_job_routes_to_its_model_routing_job(self):
        with model.job("extract"):
            model.ollama_call("s", "u")
        self.assertEqual(self.last()["job"], _M["route_jobs"]["extract"])

    def test_no_job_is_none(self):
        model.ollama_call("s", "u")
        self.assertIsNone(self.last()["job"])

    def test_think_from_config_unless_mode_overrides(self):
        model.ollama_call("s", "u")
        if _M.get("think") is None:
            self.assertNotIn("think", self.calls[-1])
        else:
            self.assertEqual(self.calls[-1]["think"], _M["think"])
        with model.think(not _M.get("think")):
            model.ollama_call("s", "u")
        self.assertEqual(self.calls[-1]["think"], not _M.get("think"))

    def test_think_absent_when_config_and_mode_unset(self):
        with mock.patch.dict(_M, {"think": None}):
            model.ollama_call("s", "u")
        self.assertNotIn("think", self.last())

    def test_model_error_from_chat_propagates(self):
        self.chat.side_effect = ConnectionRefusedError("down")
        with self.assertRaises(model.model_errors()):
            model.ollama_call("s", "u")

    def test_default_call_used_by_extract_lecture(self):
        """extract_lecture with no `call` goes through ollama_call, so the stub sees its prompt."""
        self.reply = {"message": {"content": json.dumps({"outcomes": ["Sampling"], "methods": [],
                                                         "examples": [], "check": [], "topics": []})}}
        result, parts = model.extract_lecture("Signals", "5CCYB020", 2, ["a.pdf"], "short text",
                                              num_ctx=8192)
        self.assertEqual(parts, 1)
        self.assertEqual(result["outcomes"], ["Sampling"])
        c = self.last()
        self.assertEqual(c["job"], _M["route_jobs"]["extract"])
        self.assertIn("short text", c["messages"][1]["content"])
        self.assertEqual(c["messages"][0]["content"], model._PR["system"])


class ModelNameTest(unittest.TestCase):
    def test_own_model_passed_through_routing(self):
        import model_routing
        with mock.patch.object(model_routing, "model_for", return_value="routed") as mf:
            with model.own_model("mine"), model.job("teach"):
                self.assertEqual(model.model_name(), "routed")
        mf.assert_called_once_with(_M["route_jobs"]["teach"], "mine")

    def test_default_uses_config_entry(self):
        import model_routing
        with mock.patch.object(model_routing, "model_for", return_value="routed") as mf:
            self.assertEqual(model.model_name(), "routed")
        mf.assert_called_once_with(None, entry=_M["config_entry"])


if __name__ == "__main__":
    unittest.main()
