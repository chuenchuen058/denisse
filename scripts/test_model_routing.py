"""model_routing.py: which model a job gets, and a damaged routing file.

MODEL_ROUTING and DENISSE_CONFIG point at temp files; no model is called.
"""
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import model_config  # noqa: E402
import model_routing  # noqa: E402


class Routing(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.routing = os.path.join(self.tmp.name, "routing.json")
        config = os.path.join(self.tmp.name, "config.json")
        with open(config, "w", encoding="utf-8") as f:
            json.dump({"models": {"chat": {"env": "TEST_CHAT_MODEL", "value": "configured"}}}, f)
        env = patch.dict(os.environ, {"MODEL_ROUTING": self.routing, "DENISSE_CONFIG": config})
        env.start()
        self.addCleanup(env.stop)
        for name in ("TEST_CHAT_MODEL", "TEST_BENCH_MODEL"):
            os.environ.pop(name, None)
        model_config._models.cache_clear()
        self.addCleanup(model_config._models.cache_clear)

    def write(self, data):
        with open(self.routing, "w", encoding="utf-8") as f:
            json.dump(data, f)

    def test_order_bench_override_then_own_env_then_pin_then_default(self):
        self.write({"override_env": "TEST_BENCH_MODEL",
                    "jobs": {"_note": "ignored", "cards": {"model": "pinned"}, "free": {"model": None}}})
        self.assertEqual(model_routing.model_for("cards", entry="chat"), "pinned")
        self.assertEqual(model_routing.model_for("free", entry="chat"), "configured")
        self.assertEqual(model_routing.model_for("free", "fallback"), "fallback")
        self.assertEqual(model_routing.model_for(None, "fallback"), "fallback")
        with patch.dict(os.environ, {"TEST_CHAT_MODEL": "from-env"}):
            self.assertEqual(model_routing.model_for("cards", entry="chat"), "from-env")
            self.assertEqual(model_routing.model_for("cards", "fallback"), "pinned")
            with patch.dict(os.environ, {"TEST_BENCH_MODEL": "measured"}):
                self.assertEqual(model_routing.model_for("cards", entry="chat"), "measured")

    def test_a_missing_or_damaged_file_keeps_todays_model(self):
        cases = (None, "{not json", json.dumps(["jobs"]), json.dumps({"jobs": ["cards"]}),
                 json.dumps({"jobs": {"cards": "pinned"}}))
        for text in cases:
            with self.subTest(text=text):
                if text is None:
                    if os.path.exists(self.routing):
                        os.remove(self.routing)
                else:
                    with open(self.routing, "w", encoding="utf-8") as f:
                        f.write(text)
                self.assertEqual(model_routing.model_for("cards", "fallback"), "fallback")
                self.assertEqual(model_routing.model_for("cards", entry="chat"), "configured")


if __name__ == "__main__":
    unittest.main()
