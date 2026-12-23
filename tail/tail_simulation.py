"""Sweep tail designs through kinematics_model, filter by print limits, rank.

    .venv\\Scripts\\python.exe tail\\tail_simulation.py [--top N] [--json]

All ranges, limits and weights come from tail_config.json.
"""
import argparse
import itertools
import json
import math
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kinematics_model as km

CONFIG = Path(__file__).resolve().parent / "tail_config.json"


def load_config(path=CONFIG):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def violations(design, cfg):
    lim = cfg["limits"]
    out = []
    seg = design.segment_length_mm
    if seg < lim["min_segment_length_mm"]:
        out.append("segment too short to print/route")
    if seg > lim["max_segment_length_mm"]:
        out.append("segment too long for print bed/stiffness")
    if design.joint_pulley_radius_mm + lim["min_joint_pulley_clearance_mm"] > lim["segment_half_width_mm"]:
        out.append("pulley does not fit in segment")
    need = km.servo_for_full_bend(design, lim["max_joint_angle_deg"])
    if need > lim["servo_range_deg"]:
        out.append("servo cannot reach full bend")
    if km.tendon_pull_mm(design, min(need, lim["servo_range_deg"])) > lim["max_tendon_pull_mm"]:
        out.append("tendon pull exceeds travel limit")
    return out


def evaluate(design, cfg):
    lim, w = cfg["limits"], cfg["score_weights"]
    need = km.servo_for_full_bend(design, lim["max_joint_angle_deg"])
    servo_used = min(need, lim["servo_range_deg"])
    theta = km.joint_angle_rad(design, servo_used, lim["max_joint_angle_deg"])
    x, y, heading = km.tip_pose(design, theta)
    sweep = abs(heading) * 180 / math.pi
    reach = x / design.total_length_mm
    n_all = cfg["search"]["segment_count"]
    score = (w["sweep_utilisation"] * sweep / (design.segment_count * lim["max_joint_angle_deg"])
             + w["fewer_segments"] * (1 - (design.segment_count - min(n_all)) / max(1, max(n_all) - min(n_all)))
             + w["smoothness"] * (1 - theta / (math.pi / 2))
             + w["servo_margin"] * (1 - servo_used / lim["servo_range_deg"]))
    return {"segment_count": design.segment_count, "total_length_mm": design.total_length_mm,
            "segment_length_mm": round(design.segment_length_mm, 2),
            "joint_pulley_radius_mm": design.joint_pulley_radius_mm,
            "drive_ratio": design.drive_ratio, "servo_deg_for_full_bend": round(servo_used, 1),
            "tip_sweep_deg": round(sweep, 1), "tip_x_mm": round(x, 1), "tip_y_mm": round(y, 1),
            "reach_ratio": round(reach, 3), "score": round(score, 4)}


def run(cfg):
    """Return (valid designs best-first, rejected count)."""
    s, t = cfg["search"], cfg["targets"]
    valid, rejected = [], 0
    for n, length, r, ratio in itertools.product(
            s["segment_count"], t["total_length_mm"],
            s["joint_pulley_radius_mm"], s["drive_to_joint_pulley_ratio"]):
        d = km.Design(n, length, r, ratio)
        if violations(d, cfg):
            rejected += 1
            continue
        row = evaluate(d, cfg)
        if row["tip_sweep_deg"] >= t["min_tip_sweep_deg"] and row["reach_ratio"] >= t["min_tip_reach_ratio"]:
            valid.append(row)
        else:
            rejected += 1
    valid.sort(key=lambda r: (-r["score"], r["segment_count"]))
    return valid, rejected


def positive_int(ap, value):
    try:
        number = int(value)
    except ValueError:
        ap.error("top must be a positive integer")
    if number <= 0:
        ap.error("top must be a positive integer")
    return number


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--top", type=lambda value: positive_int(ap, value), default=5)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--config", default=str(CONFIG))
    a = ap.parse_args(argv)
    valid, rejected = run(load_config(a.config))
    if not valid:
        print(f"no valid design ({rejected} rejected); loosen tail_config.json", file=sys.stderr)
        return 1
    if a.json:
        print(json.dumps(valid[:a.top], indent=2))
    else:
        print(f"{len(valid)} valid, {rejected} rejected. Top {a.top}:")
        for r in valid[:a.top]:
            print("  " + ", ".join(f"{k}={v}" for k, v in r.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
