import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # run_checks runs this file as a script
from orchestra import gateslots as G  # noqa: E402


class TestGateSlots(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        self.cfg = {"gate_slots": 2, "gate_slot_name": "t", "gate_slot_wait_s": 2,
                    "gate_slot_stale_s": 3600, "gate_slot_poll_s": 0.05}

    def test_takes_and_frees(self):
        with G.slot(self.cfg, self.d) as n:
            self.assertEqual(n, 0)
            self.assertTrue((self.d / "t-0.lock").exists())
        self.assertFalse((self.d / "t-0.lock").exists())

    def test_two_slots_then_wait(self):
        order = []
        with G.slot(self.cfg, self.d) as a, G.slot(self.cfg, self.d) as b:
            self.assertEqual({a, b}, {0, 1})

            def third():
                with G.slot(self.cfg, self.d) as c:
                    order.append(("got", c))
            t = threading.Thread(target=third)
            t.start()
            time.sleep(0.3)
            self.assertEqual(order, [])  # both slots busy: it waits
        t.join(3)
        self.assertEqual(len(order), 1)
        self.assertIsNotNone(order[0][1])

    def test_dead_owner_taken_over(self):
        (self.d / "t-0.lock").write_text("999999999 0\n", encoding="utf-8")
        (self.d / "t-1.lock").write_text("999999999 0\n", encoding="utf-8")
        with G.slot(self.cfg, self.d) as n:
            self.assertIn(n, (0, 1))

    def test_runs_anyway_after_wait(self):
        cfg = dict(self.cfg, gate_slots=1, gate_slot_wait_s=0.2)
        (self.d / "t-0.lock").write_text(f"{os.getpid()} {time.time():.0f}\n", encoding="utf-8")
        said = []
        with G.slot(cfg, self.d, log=said.append) as n:
            self.assertIsNone(n)
        self.assertTrue(said)
        self.assertTrue((self.d / "t-0.lock").exists())  # someone else's slot is left alone

    def test_a_slot_taken_over_meanwhile_is_not_freed(self):
        lock = self.d / "t-0.lock"
        with G.slot(self.cfg, self.d) as n:
            self.assertEqual(n, 0)
            # this gate outlived gate_slot_stale_s and another process took the slot over
            lock.write_text("424242 1\n", encoding="utf-8")
        self.assertEqual(lock.read_text(encoding="utf-8"), "424242 1\n")

    def test_keys_the_caller_leaves_out_come_from_the_config(self):
        shipped = G.settings()
        with G.slot({"gate_slot_name": "t"}, self.d) as n:
            self.assertEqual(n, 0)
            self.assertTrue((self.d / "t-0.lock").exists())
        with mock.patch.object(G, "settings", return_value=dict(shipped, gate_slots=1, gate_slot_wait_s=0)):
            said = []
            with G.slot({"gate_slot_name": "t"}, self.d) as a, \
                    G.slot({"gate_slot_name": "t"}, self.d, log=said.append) as b:
                self.assertEqual((a, b), (0, None))  # one slot, no wait: both numbers are the config's
            self.assertTrue(said)

    def test_config_has_keys(self):
        here = Path(G.__file__).resolve().parent
        for name in ("config.json", "config_defaults.json"):
            data = json.loads((here / name).read_text(encoding="utf-8"))
            for k in G.KEYS:
                self.assertIn(k, data, f"{k} missing from {name}")


if __name__ == "__main__":
    unittest.main()
