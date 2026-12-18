"""demo/report.py render(): pins the rendered page byte-for-byte for a synthetic
results pair that exercises every branch (ran / not ran parts, voice, voice stages,
learning, areas, >25 cases, failures, previous-run table). No model or real data.

    python tests/test_demo_report.py
    python tests/test_demo_report.py --update   # rewrite the snapshot after a deliberate change
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "demo"))

import report  # noqa: E402

SNAPSHOT = ROOT / "tests" / "snapshots" / "demo_report.md"


def _case(i, passes, k, failures=()):
    return {"id": f"case_{i:02d}", "passes": passes, "attempts": k, "k": k,
            "pass_hat_k": round(passes / k, 3), "failures": list(failures)}


def _summary(cases, k=3, **extra):
    passes = sum(c["passes"] for c in cases)
    return {"cases": len(cases), "k": k, "passes": passes, "attempts": k * len(cases),
            "pass_at_1": passes / (k * len(cases)), "pass_hat_k": 0.75,
            "cases_all_pass": sum(c["passes"] == k for c in cases), **extra}


def _suite(n, bad=()):
    cases = [_case(i, 2 if i in bad else 3, 3, ["missing reply text"] if i in bad else ())
             for i in range(n)]
    part = {"status": "ran", "seconds": 12.5, "cases": cases,
            "summary": _summary(cases, median_seconds=1.5, p90_seconds=3.25, robotic_replies=1)}
    return part


def _data(n_suite, bad, full):
    area = {"cases": 2, "passes": 5, "attempts": 6, "pass_hat_k": 0.5, "cases_all_pass": 1}
    suite = _suite(n_suite, bad)
    suite["areas"] = {"multistep": area, "look_right": area}
    learning = _suite(2)
    learning["summary"]["learning_off"] = {"passes": 1, "attempts": 6}
    learning["summary"]["learning_on"] = {"passes": 5, "attempts": 6}
    parts = {"suite": suite, "dialogue": _suite(3, bad=(1,)), "learning": learning,
             "actions": {"status": "skipped", "reason": "no model"}}
    if full:
        parts["voice"] = {"status": "ran", "summary": {
            "sentences": 4, "whisper_model": "small", "tts_mean_s": 0.5,
            "whisper_mean_wer": 0.05, "vosk_error": "no vosk model"}}
        parts["voice_stages"] = {"status": "ran", "summary": {"turns": 7}, "sources": {
            "wake_word": {"stt_done": {"n": 7, "p50": 0.4, "p95": 0.9},
                          "odd_stage": {"n": 7, "p50": 1.0, "p95": 2.0}}}}
    return {"generated": "2026-12-01T10:00:00", "finished": "2026-12-01T10:30:00",
            "command": "run_demo.py --rounds 3", "parts": parts,
            "machine": {"model": "llama3.1:8b", "gpu": "RTX", "num_ctx": 8192,
                        "model_details": {"quantization_level": "Q4"}},
            "git": {"commit": "abcdef1234567", "branch": "master", "dirty_tracked_files": 0}}


def render_fixture():
    with tempfile.TemporaryDirectory() as d:
        res = Path(d) / "demo" / "results"
        res.mkdir(parents=True)
        (res / "2026-11-01.json").write_text(json.dumps(_data(4, (), False)), encoding="utf-8")
        new = res / "2026-12-01.json"
        data = _data(30, (3, 7), True)
        new.write_text(json.dumps(data), encoding="utf-8")
        return {
            "full": report.render(data, new, Path(d) / "docs" / "e.md").replace(d.replace("\\", "/"), "<TMP>"),
            "empty": report.render({}, new, Path(d) / "docs" / "e.md"),
            "first": report.render(_data(3, (), False), res / "2026-11-01.json", Path(d) / "docs" / "e.md"),
        }


def snapshot_text():
    out = render_fixture()
    return "\n=====\n".join(f"[{k}]\n{v}" for k, v in out.items())


class DemoReportTests(unittest.TestCase):
    def test_render_matches_snapshot(self):
        self.assertEqual(snapshot_text(), SNAPSHOT.read_text(encoding="utf-8"))

    def test_render_covers_branches(self):
        text = snapshot_text()
        for needle in ("Not measured: skipped", "Vosk | not measured", "Timed turns",
                       "odd_stage", "Cases below k/k", "learning on: passed", "By area",
                       "Known failures", "Against [", "No earlier results file"):
            self.assertIn(needle, text)


if __name__ == "__main__":
    if "--update" in sys.argv:
        SNAPSHOT.write_text(snapshot_text(), encoding="utf-8", newline="\n")
        print("wrote", SNAPSHOT)
    else:
        unittest.main()
