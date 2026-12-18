"""Snapshot of atrium.board.build() over the fixture .review and vault of atrium/test_board.py.

The snapshot (tests/snapshots/board_build.json) was captured before build() was split into named
section builders: the split must return the same figures and the same HTML. To accept a deliberate
change to the board, regenerate it:  python tests/test_board_build.py --update

    python tests/test_board_build.py
"""
import copy
import json
import re
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:  # run as a script from tests/: the atrium package is one level up
    sys.path.insert(0, str(ROOT))

from atrium import board  # noqa: E402
from atrium.test_board import BoardBase, fixture  # noqa: E402

SNAPSHOT = Path(__file__).resolve().parent / "snapshots" / "board_build.json"
# a source line ("state.json: written 18 Dec 00:03 · under a minute ago · read 12:00") carries the real
# mtime of a temp file, which is the only part of the page the fixed clock does not fix
WRITTEN = re.compile(r"written [^<]*?(?= · read|</span>)")


def steady(node):
    if isinstance(node, str):
        return WRITTEN.sub("written <mtime>", node)
    if isinstance(node, list):
        return [steady(v) for v in node]
    if isinstance(node, dict):
        return {k: steady(v) for k, v in node.items()}
    return node


class BoardBuildSnapshot(BoardBase):
    def setUp(self):
        super().setUp()
        fixture(self.review, self.vault, self.now)
        for name, value in (("_gpu_line", "37, 5120, 8192"),
                            ("_ollama", {"models": [{"name": "modelx:7b", "vram": 3 * 1073741824}]})):
            p = mock.patch.object(board, name, return_value=value)
            p.start()
            self.addCleanup(p.stop)
        cfg = copy.deepcopy(board._b())
        cfg["tokens"]["all_from"] = "2026-05-01"  # before the fixture's oldest run
        p = mock.patch.object(board, "_b", return_value=cfg)
        p.start()
        self.addCleanup(p.stop)

    def built(self) -> dict:
        return steady(json.loads(json.dumps(self.live.collect()["board"], sort_keys=True, default=str)))

    def test_build_matches_the_snapshot(self):
        got = self.built()
        if "--update" in sys.argv:
            SNAPSHOT.write_text(json.dumps(got, indent=1, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
        want = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
        self.assertEqual(sorted(got), sorted(want))
        for key in want:
            self.assertEqual(got[key], want[key], f"board[{key!r}] drifted")

    def test_build_is_deterministic_and_renders(self):
        self.assertEqual(self.built(), self.built())
        self.assertIn("<!doctype html>", board.render(self.live.collect()))


if __name__ == "__main__":
    unittest.main(argv=[a for a in sys.argv if a != "--update"])
