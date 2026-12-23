import math
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kinematics_model as km
import tail_simulation as sim


class Kinematics(unittest.TestCase):
    def test_straight_at_zero(self):
        d = km.Design(6, 300, 8, 2)
        x, y, h = km.tip_pose(d, 0)
        self.assertAlmostEqual(x, 300)
        self.assertAlmostEqual(y, 0)

    def test_pulley_radius_cancels_in_joint_angle(self):
        a = km.joint_angle_rad(km.Design(6, 300, 6, 2), 60, 90)
        b = km.joint_angle_rad(km.Design(6, 300, 10, 2), 60, 90)
        self.assertAlmostEqual(a, b)
        self.assertAlmostEqual(a, math.radians(60) * 2 / 6)

    def test_joint_stop_clips(self):
        self.assertAlmostEqual(km.joint_angle_rad(km.Design(4, 300, 8, 3), 180, 30), math.radians(30))

    def test_full_bend_servo_angle(self):
        d = km.Design(6, 300, 8, 2)
        self.assertAlmostEqual(km.servo_for_full_bend(d, 30), 90)

    def test_invalid_geometry_is_rejected(self):
        with self.assertRaises(ValueError):
            km.joint_angle_rad(km.Design(0, 300, 8, 2), 60, 30)
        with self.assertRaises(ValueError):
            km.servo_for_full_bend(km.Design(6, 300, 0, 2), 30)

    def test_chord_never_exceeds_length(self):
        d = km.Design(8, 300, 8, 2)
        x, y, _ = km.tip_pose(d, math.radians(20))
        self.assertLess(math.hypot(x, y), 300)


class Simulation(unittest.TestCase):
    def test_default_config_gives_valid_design(self):
        cfg = sim.load_config()
        valid, _ = sim.run(cfg)
        self.assertTrue(valid)
        best = valid[0]
        d = km.Design(best["segment_count"], best["total_length_mm"],
                      best["joint_pulley_radius_mm"], best["drive_ratio"])
        self.assertEqual(sim.violations(d, cfg), [])
        self.assertGreaterEqual(best["tip_sweep_deg"], cfg["targets"]["min_tip_sweep_deg"])

    def test_impossible_target_returns_nonzero(self):
        cfg = sim.load_config()
        cfg["targets"]["min_tip_sweep_deg"] = 10000
        valid, _ = sim.run(cfg)
        self.assertEqual(valid, [])

    def test_main_runs(self):
        self.assertEqual(sim.main(["--top", "2"]), 0)

    def test_top_must_be_positive(self):
        with self.assertRaises(SystemExit):
            sim.main(["--top", "0"])


if __name__ == "__main__":
    unittest.main()
