"""Prepare an isolated author-only history preview. Never pushes or changes source refs.

    python scripts/preview_vault_authors.py --source <vault repo> --base <output dir> \
        --old-email denisse@local --new-email <address>

Clones the source repo bare into <base>/preview.git, rewrites every commit whose author or
committer carries the old email, and checks trees, messages and commit count are untouched.
"""
import argparse
import json
import subprocess
from pathlib import Path


def git(where, *args, input=None):
    return subprocess.check_output(['git', '-C', str(where), *args], input=input)


def main(source: Path, base: Path, old_email: str, new_email: str, branch: str = 'master') -> dict:
    old_id = b'<' + old_email.encode() + b'>'
    new_id = b'<' + new_email.encode() + b'>'
    source, base = Path(source), Path(base)
    base.mkdir(parents=True, exist_ok=True)
    copy = base / 'preview.git'

    source_head = git(source, 'rev-parse', branch).decode().strip()
    if copy.exists():
        raise RuntimeError('Preview already exists; preserve it rather than overwrite')
    subprocess.run(['git', 'clone', '--bare', '--shared', str(source), str(copy)], check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    commits = git(source, 'rev-list', '--reverse', '--topo-order', branch).decode().splitlines()
    mapping, targets, rewritten = {}, [], []
    for old in commits:
        raw = git(source, 'cat-file', 'commit', old)
        header, body = raw.split(b'\n\n', 1)
        lines, changed_identity = [], False
        for line in header.split(b'\n'):
            if line.startswith(b'parent '):
                parent = line.split(b' ', 1)[1].decode()
                line = b'parent ' + mapping[parent].encode()
            elif line.startswith((b'author ', b'committer ')) and old_id in line:
                line = line.replace(old_id, new_id)
                changed_identity = True
            lines.append(line)
        new_raw = b'\n'.join(lines) + b'\n\n' + body
        if new_raw != raw and b'\ngpgsig ' in b'\n' + header:
            raise RuntimeError('Signed commit needs separate review; no signature modified')
        new = git(copy, 'hash-object', '-t', 'commit', '-w', '--stdin', input=new_raw).decode().strip()
        mapping[old] = new
        if new != old:
            rewritten.append(old)
        if changed_identity:
            targets.append(old)

    new_head = mapping[source_head]
    git(copy, 'update-ref', 'refs/heads/corrected-preview', new_head)
    assert git(source, 'rev-parse', branch).decode().strip() == source_head
    assert git(source, 'rev-parse', source_head + '^{tree}') == git(copy, 'rev-parse', new_head + '^{tree}')
    assert int(git(copy, 'rev-list', '--count', new_head)) == len(commits)

    for old, new in mapping.items():
        old_raw = git(source, 'cat-file', 'commit', old)
        new_raw = git(copy, 'cat-file', 'commit', new)
        oh, ob = old_raw.split(b'\n\n', 1)
        nh, nb = new_raw.split(b'\n\n', 1)
        assert ob == nb
        ot = next(x for x in oh.split(b'\n') if x.startswith(b'tree '))
        nt = next(x for x in nh.split(b'\n') if x.startswith(b'tree '))
        assert ot == nt
        for role in (b'author ', b'committer '):
            before = next(x for x in oh.split(b'\n') if x.startswith(role))
            after = next(x for x in nh.split(b'\n') if x.startswith(role))
            assert before.replace(old_id, new_id) == after

    report = {'source_head': source_head, 'preview_head': new_head, 'commits': len(commits),
              'identity_corrected': len(targets), 'commit_ids_changed': len(rewritten),
              'file_trees_dates_messages_preserved': True, 'source_refs_unchanged': True,
              'preview_path': str(copy), 'old_to_new': mapping}
    (base / 'report.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
    return report


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--source', required=True, type=Path)
    ap.add_argument('--base', required=True, type=Path)
    ap.add_argument('--old-email', required=True)
    ap.add_argument('--new-email', required=True)
    ap.add_argument('--branch', default='master')
    a = ap.parse_args()
    out = main(a.source, a.base, a.old_email, a.new_email, a.branch)
    print(json.dumps({k: v for k, v in out.items() if k != 'old_to_new'}, indent=2), flush=True)
