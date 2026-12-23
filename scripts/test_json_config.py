"""json_config.py: the shape checks every *.json / *.defaults.json pair goes through.

    .venv\\Scripts\\python.exe scripts\\test_json_config.py
"""
import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import json_config  # noqa: E402

DEFAULTS = {"_about": "note", "wait_s": 1.5, "tries": 3, "steps": [0.5, 1.5], "ports": [80],
            "words": ["a"], "on": True, "say": "hi {name}", "inner": {"_note": "n", "n": 2}}


class Check(unittest.TestCase):
    def load(self, live):
        folder = tempfile.mkdtemp()
        paths = [os.path.join(folder, n) for n in ("live.json", "defaults.json")]
        self.addCleanup(lambda: ([os.remove(p) for p in paths if os.path.exists(p)], os.rmdir(folder)))
        for path, data in zip(paths, (live, DEFAULTS)):
            if data is not None:
                with open(path, "w", encoding="utf-8") as f:
                    f.write(data if isinstance(data, str) else json.dumps(data))
        self.warnings = []
        return json_config.load("t", paths[0], paths[1], warn=self.warnings.append)

    def good(self, **over):
        return {**{k: v for k, v in DEFAULTS.items()}, **over}

    def test_a_good_file_is_returned_without_notes_or_warnings(self):
        got = self.load(self.good())
        self.assertEqual(got, {"wait_s": 1.5, "tries": 3, "steps": [0.5, 1.5], "ports": [80], "words": ["a"],
                               "on": True, "say": "hi {name}", "inner": {"n": 2}})
        self.assertEqual(self.warnings, [])

    def test_whole_numbers_are_fine_in_a_list_of_decimals(self):
        # JSON has one number type: [1, 2.5] is what a person writes for [1.0, 2.5].
        self.assertEqual(self.load(self.good(steps=[1, 2.5]))["steps"], [1, 2.5])
        self.assertEqual(self.warnings, [])

    def test_a_list_still_refuses_the_wrong_kind(self):
        for key, bad in (("steps", [1, "2"]), ("steps", [True]), ("ports", [80.5]), ("ports", [True]),
                         ("words", [1]), ("steps", "x")):
            self.assertEqual(self.load(self.good(**{key: bad}))[key], DEFAULTS[key], (key, bad))
            self.assertEqual(len(self.warnings), 1, (key, bad))

    def test_nan_and_infinity_are_not_numbers(self):
        # json.load accepts both; NaN also passes "value <= 0" as False.
        for raw in ("NaN", "Infinity", "-Infinity"):
            text = json.dumps(self.good()).replace('"wait_s": 1.5', f'"wait_s": {raw}')
            self.assertEqual(self.load(text)["wait_s"], 1.5, raw)
            self.assertEqual(len(self.warnings), 1, raw)
            text = json.dumps(self.good()).replace('"steps": [0.5, 1.5]', f'"steps": [{raw}]')
            self.assertEqual(self.load(text)["steps"], [0.5, 1.5], raw)

    def test_numbers(self):
        self.assertEqual(self.load(self.good(wait_s=2))["wait_s"], 2.0)
        self.assertEqual(self.load(self.good(tries=4.0))["tries"], 4)
        for key, bad in (("tries", 2.5), ("tries", 0), ("tries", True), ("wait_s", "1"), ("wait_s", -1)):
            self.assertEqual(self.load(self.good(**{key: bad}))[key], DEFAULTS[key], (key, bad))
            self.assertEqual(len(self.warnings), 1, (key, bad))

    def test_text_bool_object_and_unknown_keys(self):
        self.assertEqual(self.load(self.good(say="{name}!"))["say"], "{name}!")
        self.assertEqual(self.load(self.good(say="{other}"))["say"], "hi {name}")
        self.assertEqual(self.load(self.good(say="{broken"))["say"], "hi {name}")
        self.assertIs(self.load(self.good(on="yes"))["on"], True)
        self.assertEqual(self.load(self.good(inner=[]))["inner"], {"n": 2})
        got = self.load(self.good(extra=1))
        self.assertNotIn("extra", got)
        self.assertEqual(len(self.warnings), 1)

    def test_missing_or_unreadable_file_uses_the_defaults(self):
        want = {"wait_s": 1.5, "tries": 3, "steps": [0.5, 1.5], "ports": [80], "words": ["a"],
                "on": True, "say": "hi {name}", "inner": {"n": 2}}
        self.assertEqual(self.load(None), want)
        self.assertEqual(len(self.warnings), 1)
        self.assertEqual(self.load("{not json"), want)
        self.assertEqual(self.load("[1]"), want)

    def test_a_failing_extra_check_uses_the_defaults(self):
        folder = tempfile.mkdtemp()
        path = os.path.join(folder, "d.json")
        self.addCleanup(lambda: (os.remove(path), os.rmdir(folder)))
        with open(path, "w", encoding="utf-8") as f:
            json.dump(DEFAULTS, f)
        warnings = []

        def extra(data, defaults, checker):
            raise KeyError("boom")
        got = json_config.load("t", path, path, extra=extra, warn=warnings.append)
        self.assertEqual(got["tries"], 3)
        self.assertEqual(len(warnings), 1)


if __name__ == "__main__":
    unittest.main()
