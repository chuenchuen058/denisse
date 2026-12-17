"""Offline checks for scripts/download_vosk_model.py: how the model name and URL
resolve (env var, then config.json, then default) and main()'s skip / download /
failure branches. urlretrieve is stubbed and every path is a temp dir.

    python tests/test_download_vosk_model.py
"""
import importlib.util
import io
import os
import tempfile
import unittest
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "download_vosk_model.py"
ENV = ("DENISSE_VOSK_MODEL", "DENISSE_VOSK_MODEL_URL")


def load():
    spec = importlib.util.spec_from_file_location("download_vosk_model_under_test", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def clean_env(**extra):
    env = {k: v for k, v in os.environ.items() if k not in ENV}
    env.update(extra)
    return mock.patch.dict(os.environ, env, clear=True)


class Resolve(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with clean_env():
            cls.mod = load()

    def resolve(self, config=None, **env):
        """_model_config() with a fake config.json (None = file absent)."""
        import json
        with clean_env(**env), \
                mock.patch.object(self.mod.os.path, "exists", return_value=config is not None), \
                mock.patch("builtins.open", mock.mock_open(read_data=json.dumps(config or {}))):
            return self.mod._model_config()

    def test_default_name_and_url_derived_from_it(self):
        name, url = self.resolve(None)
        self.assertTrue(name)
        self.assertEqual(url, f"https://alphacephei.com/vosk/models/{name}.zip")

    def test_default_matches_documented_model(self):
        # the docstring names the default; the code must still agree
        name, _ = self.resolve(None)
        self.assertIn(name, SCRIPT.read_text(encoding="utf-8"))

    def test_config_overrides_default(self):
        cfg = {"models": {"vosk": {"value": "cfg-model"}}}
        name, url = self.resolve(cfg)
        self.assertEqual(name, "cfg-model")
        self.assertTrue(url.endswith("/cfg-model.zip"))

    def test_config_url_overrides_derived_url(self):
        cfg = {"voice": {"vosk_model_url": {"value": "https://example.invalid/m.zip"}}}
        self.assertEqual(self.resolve(cfg)[1], "https://example.invalid/m.zip")

    def test_env_beats_config(self):
        cfg = {"models": {"vosk": {"value": "cfg-model"}},
               "voice": {"vosk_model_url": {"value": "https://cfg.invalid/m.zip"}}}
        name, url = self.resolve(cfg, DENISSE_VOSK_MODEL="env-model",
                                 DENISSE_VOSK_MODEL_URL="https://env.invalid/e.zip")
        self.assertEqual((name, url), ("env-model", "https://env.invalid/e.zip"))

    def test_env_name_feeds_derived_url(self):
        name, url = self.resolve(None, DENISSE_VOSK_MODEL="env-model")
        self.assertEqual(url, "https://alphacephei.com/vosk/models/env-model.zip")

    def test_unreadable_config_falls_back_to_default(self):
        with clean_env(), \
                mock.patch.object(self.mod.os.path, "exists", return_value=True), \
                mock.patch("builtins.open", mock.mock_open(read_data="{not json")):
            name, _ = self.mod._model_config()
        self.assertEqual(name, self.resolve(None)[0])


class Progress(unittest.TestCase):
    def test_progress_percent_and_zero_total(self):
        with clean_env():
            mod = load()
        out = io.StringIO()
        with redirect_stdout(out):
            mod._progress(1, 50, 0)      # unknown size: prints nothing
            mod._progress(1, 50, 100)
            mod._progress(9, 50, 100)    # capped at 100
        text = out.getvalue()
        self.assertIn("50%", text)
        self.assertIn("100%", text)
        self.assertNotIn("150%", text)


class Main(unittest.TestCase):
    def setUp(self):
        with clean_env():
            self.mod = load()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.models = os.path.join(self.tmp.name, "models")
        self.model_dir = os.path.join(self.models, "m")
        for k, v in (("MODELS_DIR", self.models), ("MODEL_DIR", self.model_dir),
                     ("MODEL_NAME", "m"), ("MODEL_URL", "https://example.invalid/m.zip")):
            p = mock.patch.object(self.mod, k, v)
            p.start()
            self.addCleanup(p.stop)

    def run_main(self, fake):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(self.mod, "urlretrieve", side_effect=fake) as m, \
                redirect_stdout(out), redirect_stderr(err):
            try:
                self.mod.main()
                code = None
            except SystemExit as e:
                code = e.code
        return m, out.getvalue(), err.getvalue(), code

    @staticmethod
    def make_zip(top):
        def fake(url, path, hook=None):
            with zipfile.ZipFile(path, "w") as z:
                z.writestr(f"{top}/conf.txt", "x")
        return fake

    def test_skips_when_already_present(self):
        os.makedirs(self.model_dir)
        m, out, _, code = self.run_main(self.make_zip("m"))
        m.assert_not_called()
        self.assertIn("Already present", out)
        self.assertIsNone(code)

    def test_downloads_extracts_and_removes_zip(self):
        m, out, _, code = self.run_main(self.make_zip("m"))
        self.assertEqual(m.call_args.args[0], "https://example.invalid/m.zip")
        self.assertTrue(os.path.isfile(os.path.join(self.model_dir, "conf.txt")))
        self.assertFalse(os.path.exists(os.path.join(self.models, "m.zip")))
        self.assertIn("Done", out)
        self.assertIsNone(code)

    def test_wrong_top_level_folder_exits_1(self):
        _, _, err, code = self.run_main(self.make_zip("other"))
        self.assertEqual(code, 1)
        self.assertIn("expected folder not found", err)

    def test_download_error_propagates_and_cleans_zip(self):
        def boom(url, path, hook=None):
            Path(path).write_bytes(b"partial")
            raise OSError("offline")
        with self.assertRaises(OSError):
            with mock.patch.object(self.mod, "urlretrieve", side_effect=boom):
                self.mod.main()
        self.assertFalse(os.path.exists(os.path.join(self.models, "m.zip")))


if __name__ == "__main__":
    unittest.main()
