"""optimize.py's startup-program disable/restore, against a fake registry.

The Startup folder, the disabled folder and the backup file are temp paths and
winreg is a stand-in, so nothing on this machine's login is touched.
"""
import os
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import optimize  # noqa: E402
import safe_json  # noqa: E402

RUN = "Software\\Run"


class FakeRegistry(types.SimpleNamespace):
    """Just enough of winreg: values per hive, and a hive that refuses writes."""
    HKEY_CURRENT_USER, HKEY_LOCAL_MACHINE = "hkcu", "hklm"
    KEY_READ, KEY_SET_VALUE, KEY_ALL_ACCESS = 1, 2, 3
    REG_SZ, REG_EXPAND_SZ = 1, 2

    def __init__(self, read_only=()):
        super().__init__()
        self.values = {self.HKEY_CURRENT_USER: {}, self.HKEY_LOCAL_MACHINE: {}}
        self.read_only = set(read_only)

    def OpenKey(self, hive, subkey, reserved=0, access=1):
        if access != self.KEY_READ and hive in self.read_only:
            raise PermissionError(5, "Access is denied")
        return _Key(hive)

    def QueryValueEx(self, key, name):
        if name not in self.values[key.hive]:
            raise FileNotFoundError(2, "no such value")
        return self.values[key.hive][name]

    def DeleteValue(self, key, name):
        del self.values[key.hive][name]

    def SetValueEx(self, key, name, reserved, kind, value):
        self.values[key.hive][name] = (value, kind)


class _Key:
    def __init__(self, hive):
        self.hive = hive

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class Startup(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.startup = os.path.join(self.tmp.name, "Startup")
        self.disabled = os.path.join(self.tmp.name, "kept", "disabled_startup")
        os.makedirs(self.startup)
        self.registry = FakeRegistry()
        values = {"winreg": self.registry, "STARTUP_FOLDER": self.startup, "DISABLED_STARTUP_DIR": self.disabled,
                  "DISABLED_REGISTRY_FILE": os.path.join(self.tmp.name, "kept", "registry.json"),
                  "STARTUP_RUN_KEYS": [(FakeRegistry.HKEY_CURRENT_USER, RUN), (FakeRegistry.HKEY_LOCAL_MACHINE, RUN)]}
        for name, value in values.items():
            patcher = patch.object(optimize, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def shortcut(self, name):
        with open(os.path.join(self.startup, name), "w", encoding="utf-8") as f:
            f.write("x")

    def test_a_shortcut_is_moved_out_and_back_by_name_without_its_extension(self):
        self.shortcut("Spotify.lnk")
        self.assertEqual(optimize.disable_startup_program("spotify"),
                         optimize._text("disabled_file", name="Spotify.lnk"))
        self.assertEqual(os.listdir(self.startup), [])
        self.assertEqual(optimize.restore_startup_program("spotify"),
                         optimize._text("restored_file", name="Spotify.lnk"))
        self.assertEqual(os.listdir(self.startup), ["Spotify.lnk"])

    def test_restore_takes_a_bare_name_only(self):
        self.shortcut("Spotify.lnk")
        optimize.disable_startup_program("Spotify")
        outside = os.path.join(self.tmp.name, "kept", "registry.json")
        safe_json.write_json_atomic(outside, {})
        for name in ("", "  ", ".", "..", os.path.join("..", "registry.json"), outside):
            with self.subTest(name=name):
                self.assertEqual(optimize.restore_startup_program(name),
                                 optimize._text("restore_not_found", name=name.strip()))
        self.assertEqual(os.listdir(self.startup), [])                  # nothing was moved in
        self.assertEqual(os.listdir(self.disabled), ["Spotify.lnk"])    # the folder is where it was
        self.assertTrue(os.path.exists(outside))

    def test_a_registry_entry_comes_back_with_the_type_it_had(self):
        hkcu = self.registry.values[FakeRegistry.HKEY_CURRENT_USER]
        hkcu["Teams"] = ("%LOCALAPPDATA%\\Teams\\Update.exe", FakeRegistry.REG_EXPAND_SZ)
        self.assertEqual(optimize.disable_startup_program("Teams"), optimize._text("disabled_registry", name="Teams"))
        self.assertEqual(hkcu, {})
        self.assertEqual(optimize.restore_startup_program("Teams"), optimize._text("restored_registry", name="Teams"))
        self.assertEqual(hkcu["Teams"], ("%LOCALAPPDATA%\\Teams\\Update.exe", FakeRegistry.REG_EXPAND_SZ))
        self.assertEqual(optimize._load_registry_backup(), {})

    def test_a_backup_written_without_a_type_restores_as_plain_text(self):
        safe_json.write_json_atomic(optimize.DISABLED_REGISTRY_FILE, {"Old": {"hive": "HKLM", "value": "old.exe"}})
        optimize.restore_startup_program("Old")
        self.assertEqual(self.registry.values[FakeRegistry.HKEY_LOCAL_MACHINE]["Old"],
                         ("old.exe", FakeRegistry.REG_SZ))

    def test_an_entry_that_cannot_be_removed_is_an_error_not_missing(self):
        self.registry.read_only.add(FakeRegistry.HKEY_LOCAL_MACHINE)
        hklm = self.registry.values[FakeRegistry.HKEY_LOCAL_MACHINE]
        hklm["Updater"] = ("updater.exe", FakeRegistry.REG_SZ)
        said = optimize.disable_startup_program("Updater")
        self.assertIn("Access is denied", said)
        self.assertNotEqual(said, optimize._text("disable_not_found", name="Updater"))
        self.assertIn("Updater", hklm)
        self.assertEqual(optimize._load_registry_backup(), {})
        # the per-user hive is still writable
        self.registry.values[FakeRegistry.HKEY_CURRENT_USER]["Mine"] = ("mine.exe", FakeRegistry.REG_SZ)
        self.assertEqual(optimize.disable_startup_program("Mine"), optimize._text("disabled_registry", name="Mine"))

    def test_an_unknown_or_empty_name_is_not_found(self):
        self.registry.values[FakeRegistry.HKEY_CURRENT_USER][""] = ("default value", FakeRegistry.REG_SZ)
        for name in ("Nothing", "", "  "):
            with self.subTest(name=name):
                self.assertEqual(optimize.disable_startup_program(name),
                                 optimize._text("disable_not_found", name=name.strip()))
        self.assertIn("", self.registry.values[FakeRegistry.HKEY_CURRENT_USER])


if __name__ == "__main__":
    unittest.main()
