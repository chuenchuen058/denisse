"""Hermetic test of scripts/preview_vault_authors.py: a temp git repo, never the real vault.

    python tests/test_preview_vault_authors.py
"""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / 'scripts') not in sys.path:
    sys.path.insert(0, str(ROOT / 'scripts'))

import preview_vault_authors as pva  # noqa: E402

OLD, NEW, OTHER = 'old@example.test', 'new@example.test', 'other@example.test'


def _git(where, *args, env=None):
    return subprocess.check_output(['git', '-C', str(where), *args],
                                   env={**os.environ, **(env or {})}, stderr=subprocess.DEVNULL)


def _make_repo(path: Path):
    subprocess.run(['git', 'init', '-q', '-b', 'master', str(path)], check=True)
    for i, email in enumerate([OLD, OTHER, OLD]):
        (path / f'f{i}.txt').write_text(f'content {i}\n')
        _git(path, 'add', '.')
        env = {'GIT_AUTHOR_NAME': 'T', 'GIT_AUTHOR_EMAIL': email, 'GIT_COMMITTER_NAME': 'T',
               'GIT_COMMITTER_EMAIL': email, 'GIT_AUTHOR_DATE': f'2026-01-0{i + 1}T00:00:00',
               'GIT_COMMITTER_DATE': f'2026-01-0{i + 1}T00:00:00'}
        _git(path, '-c', 'commit.gpgsign=false', 'commit', '-q', '-m', f'c{i}', env=env)


class PreviewAuthors(unittest.TestCase):
    def test_rewrites_identity_only_and_refuses_second_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, base = Path(tmp) / 'src', Path(tmp) / 'out'
            _make_repo(src)
            head_before = _git(src, 'rev-parse', 'master')
            rep = pva.main(src, base, OLD, NEW)

            self.assertEqual(_git(src, 'rev-parse', 'master'), head_before)  # source untouched
            self.assertEqual(rep['commits'], 3)
            self.assertEqual(rep['identity_corrected'], 2)
            copy = base / 'preview.git'
            new_head = rep['preview_head']
            self.assertEqual(_git(src, 'rev-parse', 'master^{tree}'),
                             _git(copy, 'rev-parse', new_head + '^{tree}'))  # trees equal
            self.assertEqual(int(_git(copy, 'rev-list', '--count', new_head)), 3)
            log = _git(copy, 'log', '--format=%ae|%ce|%s', new_head).decode().splitlines()
            self.assertEqual(sorted(log), sorted([f'{NEW}|{NEW}|c2', f'{OTHER}|{OTHER}|c1',
                                                  f'{NEW}|{NEW}|c0']))
            with self.assertRaisesRegex(RuntimeError, 'Preview already exists'):
                pva.main(src, base, OLD, NEW)


if __name__ == '__main__':
    unittest.main()
