"""Builds a small stream-json lane log for tests/test_graphify_trial.py (no real logs)."""
import json

CWD = "C:\\wt\\repo"


def _use(mid, tid, name, inp, thread=None):
    ev = {"type": "assistant", "message": {"id": mid, "usage": {"cache_read_input_tokens": 100, "input_tokens": 5},
          "content": [{"type": "tool_use", "id": tid, "name": name, "input": inp}]}}
    if thread:
        ev["parent_tool_use_id"] = thread
    return ev


def _res(tid, content):
    return {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": tid, "content": content}]}}


def events():
    return [
        {"type": "system", "subtype": "init", "cwd": CWD},
        _use("m1", "t1", "Read", {"file_path": CWD + "\\a.py"}),
        _res("t1", "x" * 400),
        _use("m2", "t2", "Read", {"file_path": "C:/wt/repo/b.py"}),
        _res("t2", [{"type": "text", "text": "y" * 80}]),
        _use("m3", "t3", "Read", {"file_path": "a.py"}),
        _res("t3", "z" * 40),
        _use("m4", "t4", "Read", {"file_path": ".review/task.md"}),
        _res("t4", "q" * 20),
        _use("m5", "t5", "Edit", {"file_path": "b.py"}),
        _res("t5", "ok"),
        _use("m6", "t6", "Grep", {"pattern": "x"}),
        _res("t6", "g" * 60),
        _use("m7", "t7", "Bash", {"command": "cat scripts/foo.py | head -5"}),
        _res("t7", "c" * 100),
        _use("m8", "t8", "Bash", {"command": "ls docs && echo 'hi'"}),
        _res("t8", "l" * 10),
        _use("m9", "t9", "Bash", {"command": "pytest -q"}),
        _res("t9", "p" * 30),
        _use("m10", "t10", "Bash", {"command": "cat <<EOF\nx\nEOF"}),
        _use("s1", "t11", "WebFetch", {}, thread="t6"),
        _use("s2", "t12", "Read", {"file_path": "c.py"}, thread="t6"),
        _res("t12", "w" * 12),
        {"type": "result", "usage": {"cache_read_input_tokens": 999, "output_tokens": 7}, "total_cost_usd": 0.5},
    ]


def write(path):
    with open(path, "w", encoding="utf-8") as f:
        for ev in events():
            f.write(json.dumps(ev) + "\n")
        f.write("not json\n")
