"""python -m unittest atrium.test_atrium_config -v

atrium/config.json drives atrium/ (AGENTS.md Rule 0): each test edits one value in a
temp copy (ATRIUM_CONFIG), reloads, and checks the behaviour follows the data.
Temp vault, temp .review, temp home; no network, no real vault."""
import copy
import datetime as dt
import functools
import importlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from atrium import conf

ROOT = Path(__file__).resolve().parent.parent
# config.json as it is (overrides only) and the defaults file, each with its "{tutor}" words
# named as conf names them on every read (config_defaults.json "names")
RAW = conf.named(json.loads(conf.DEFAULT.read_text(encoding="utf-8")))
REAL_DEFAULTS = conf.named(json.loads(conf.DEFAULTS.read_text(encoding="utf-8")))


def full_config() -> dict:
    """config.json with every block a module reads through conf.layered() filled in from
    config_defaults.json: every value a module sees, in one dict, as config.json held them all
    before 16 Dec 2026. A test that edits a copy of this and points ATRIUM_CONFIG at it gets
    the shipped behaviour plus its edit."""
    out = copy.deepcopy(RAW)
    for _, default_at, config_at, keys in _layered_calls():
        holder = out
        for k in config_at[:-1]:
            holder = holder.setdefault(k, {})
        base = conf._at(REAL_DEFAULTS, default_at)
        holder[config_at[-1]] = conf.overlay(base if isinstance(base, dict) else {},
                                             holder.get(config_at[-1]) or {}, keys)
    return out


def w(root, rel, text):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


class ConfigDrivesAtrium(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.v = self.tmp / "vault"
        self.v.mkdir()
        self.cfg_path = self.tmp / "atrium.json"
        self.env = mock.patch.dict(os.environ, {"DENISSE_VAULT": str(self.v), "ATRIUM_CONFIG": str(self.cfg_path)})
        self.env.start()
        self.cfg = copy.deepcopy(SHIPPED)
        self.today = dt.date.today().isoformat()

    def tearDown(self):
        self.env.stop()
        self.mods()  # back to the shipped data for whatever runs next

    def mods(self):
        """Write self.cfg (if the test is still running) and reload every atrium module."""
        if "ATRIUM_CONFIG" in os.environ:
            self.cfg_path.write_text(json.dumps(self.cfg), encoding="utf-8")
        from atrium import context, handoff, credits, capture, snapshot
        ctx = importlib.reload(context)
        return (ctx, importlib.reload(handoff), importlib.reload(credits),
                importlib.reload(capture), importlib.reload(snapshot))

    # -- context ---------------------------------------------------------
    def test_context_parts_budget_and_header_come_from_data(self):
        w(self.v, "Atlas/Settled.md", "".join(f"- 2026-10-{i:02d} [Claude] fact {i}\n" for i in range(1, 21)))
        w(self.v, "hot.md", "## Active right now\n- shipping the hub\n")
        ctx = self.mods()[0]
        out = ctx.show("claude")
        self.assertIn("fact 9\n", out)        # shipped: the last 12 settled lines
        self.assertIn("shipping the hub", out)
        c = self.cfg["context"]
        next(p for p in c["parts"] if p["note"] == "Atlas/Settled.md")["last"] = 2
        c["parts"] = [p for p in c["parts"] if p.get("section") != "Active right now"]
        c["header"] = "# Pack for {lane}"
        c["lanes"].append("newlane")
        c["budget"]["newlane"] = 300
        ctx = self.mods()[0]
        out = ctx.show("claude")
        self.assertNotIn("fact 9\n", out)
        self.assertIn("fact 20", out)
        self.assertNotIn("shipping the hub", out)
        self.assertTrue(out.startswith("# Pack for claude\n"))
        self.assertIn("newlane", ctx.LANES)
        self.assertLess(len(ctx.show("newlane")), 300 + 100)

    def test_vault_fallback_is_data(self):
        os.environ.pop("DENISSE_VAULT")
        self.cfg["vault"]["fallback"] = "some/other vault"
        with mock.patch.dict(sys.modules, {"settings": None}):  # settings.vault() unavailable
            ctx = self.mods()[0]
        self.assertEqual(ctx.VAULT, Path.home() / "some/other vault")

    # -- handoff / credits -----------------------------------------------
    def test_handoff_line_and_note_shape_come_from_data(self):
        self.cfg["handoff"].update(note="Logs/{date}.md", line="* {agent} @ {time}: {text}", line_chars=5,
                                   new_note="# {date}\n")
        h = self.mods()[1]
        self.assertTrue(h.remember("codex", ["abcdefghij"]))
        text = (self.v / "Logs" / f"{self.today}.md").read_text(encoding="utf-8")
        self.assertTrue(text.startswith(f"# {self.today}\n"))
        self.assertRegex(text, r"\* codex @ \d\d:\d\d: abcde\n")

    def test_credit_tags_and_notes_come_from_data(self):
        w(self.v, "Atlas/Settled.md", "- 2026-11-01 [Thomas] picked the hub\n")
        w(self.v, "Notes/Extra.md", "- 2026-11-02 untagged\n")
        cr = self.mods()[2]
        self.assertEqual([b[2] for b in cr.check()], ["- 2026-11-01 [Thomas] picked the hub"])
        self.cfg["credits"]["tags"].append("Thomas")
        self.cfg["credits"]["notes"].append("Notes/Extra.md")
        cr = self.mods()[2]
        self.assertEqual([b[0] for b in cr.check()], ["Notes/Extra.md"])

    # -- capture ---------------------------------------------------------
    def _transcript(self, n):
        t = self.tmp / "t.jsonl"
        with t.open("w", encoding="utf-8") as f:
            for i in range(n):
                f.write(json.dumps({"type": "user", "message": {"role": "user", "content": f"ask {i}"}}) + "\n")
                f.write(json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [
                    {"type": "text", "text": f"answer {i}"},
                    {"type": "tool_use", "name": "Read", "input": {"file_path": f"C:/r{i}.py"}}]}}) + "\n")
        return t

    def test_capture_threshold_folders_caps_and_wording_come_from_data(self):
        t = self._transcript(10)
        ev = {"session_id": "abcdef1234", "transcript_path": str(t), "cwd": "C:/x/proj", "hook_event_name": "Stop"}
        cap = self.mods()[3]
        self.assertEqual(cap.handle(ev), "below threshold")  # shipped: 40,000 tokens
        c = self.cfg["capture"]
        c.update(every_tokens=10, sessions_dir="Saved", state_file="Saved/state.json", max_asks=2,
                 edit_tools=["Read"], asked_heading="## Questions", id_chars=4,
                 handoff_line="captured {id} ({reason})", reasons={"Stop": "every {every} tok"})
        _, h, _, cap, _ = self.mods()
        self.assertTrue(cap.handle(ev).startswith("saved"))
        note = next((self.v / "Saved").rglob("*abcd.md")).read_text(encoding="utf-8")
        self.assertIn("## Questions\n- ask 8\n- ask 9\n", note)
        self.assertNotIn("- ask 7", note)
        self.assertIn("`C:/r3.py`", note)
        self.assertIn("name: Session-abcd\n", note)
        self.assertIn("captured abcd (every 10 tok)", h.path().read_text(encoding="utf-8"))

    def test_capture_env_override_names_its_variable_in_data(self):
        self.cfg["capture"]["every_tokens_env"] = "MY_CAPTURE_TOKENS"
        with mock.patch.dict(os.environ, {"MY_CAPTURE_TOKENS": "7"}):
            cap = self.mods()[3]
        self.assertEqual(cap.CAPTURE_EVERY_TOKENS, 7)

    # -- snapshot --------------------------------------------------------
    def _snapshot(self):
        snap = self.mods()[4]
        review = self.tmp / "review"
        review.mkdir(exist_ok=True)
        snap.REVIEW = review
        snap.HOME = self.tmp / "home"
        return snap, review

    def test_usage_rows_and_words_come_from_data(self):
        self.cfg["snapshot"]["usage"] = [{"lane": "codex", "label": "Codex X", "plan": "p", "slots": True}]
        self.cfg["snapshot"]["usage_status"]["available"] = "free to work"
        snap, _ = self._snapshot()
        with mock.patch("urllib.request.urlopen", side_effect=OSError("offline")):
            rows = snap._usage([])
        self.assertEqual([(r["model"], r["status"]) for r in rows], [("Codex X", "free to work")])

    def test_activity_tasks_and_waiting_come_from_data(self):
        c = self.cfg["snapshot"]
        c.update(activity_days=3, activity_lanes=["copilot"], title_chars=5)
        c["waiting"].update(section="Blocked", skip=["LATER"], draft="OK? {task}")
        w(self.v, "hot.md", "## Blocked\n- LATER\n- sign the form\n")
        snap, review = self._snapshot()
        w(review, "queue/t1.md", "# A long task title\nQueue: draft\n")
        act = snap._activity()
        self.assertEqual({r["lane"] for r in act}, {"copilot"})
        self.assertEqual(len(act), 3)
        tasks = snap._task_rows()
        self.assertEqual(tasks[0]["task"], "A lon")
        self.assertEqual([r["item"] for r in snap._waiting(tasks)], ["sign the form", "OK? A lon"])

    def test_agents_and_probes_come_from_data(self):
        c = self.cfg["snapshot"]
        c["agents"] = [{"agent": "Tool", "login_file": ".tool/key", "status": "ready", "missing": "log in", "role": "r"},
                       {"agent": "Tray", "status": "{tray}", "role": "t"}]
        c["tray"]["yes"] = "up"
        snap, _ = self._snapshot()
        fake = subprocess.CompletedProcess([], 0, stdout=c["tray"]["image"], stderr="")
        with mock.patch.object(snap.subprocess, "run", return_value=fake):
            rows = snap._agents()
            self.assertEqual([(r["agent"], r["status"]) for r in rows], [("Tool", "log in"), ("Tray", "up")])
            w(self.tmp / "home", ".tool/key", "x")
            self.assertEqual(snap._agents()[0]["status"], "ready")

    def test_hub_folder_comes_from_data_and_keeps_its_eleven_tables(self):
        self.cfg["snapshot"]["paths"]["hub"] = "elsewhere"
        snap, review = self._snapshot()
        with mock.patch.object(snap.subprocess, "run", side_effect=OSError("no shell")), \
                mock.patch("urllib.request.urlopen", side_effect=OSError("offline")):
            out = snap.write()
        self.assertEqual(out, review / "elsewhere")
        self.assertEqual(sorted(p.stem for p in out.glob("*.json")),
                         sorted(["agents", "tasks", "waiting", "log", "learner", "spend", "running", "usage",
                                 "outputs", "activity", "study"]))

    # -- hook installer --------------------------------------------------
    def test_hook_events_and_timeout_come_from_data(self):
        self.cfg["hook"].update(events={"Stop": "", "Notification": "*"}, timeout=5)
        self.cfg_path.write_text(json.dumps(self.cfg), encoding="utf-8")
        home = self.tmp / "home"
        home.mkdir()
        env = dict(os.environ, DENISSE_HOME=str(home))
        subprocess.run([sys.executable, str(ROOT / "atrium" / "install_capture.py")], env=env, check=True,
                       capture_output=True, timeout=60)
        hooks = json.loads((home / ".claude" / "settings.json").read_text(encoding="utf-8"))["hooks"]
        self.assertEqual(sorted(hooks), ["Notification", "Stop"])
        self.assertEqual(hooks["Notification"][0]["matcher"], "*")
        self.assertEqual(hooks["Stop"][0]["hooks"][0]["timeout"], 5)
        self.assertIn("atrium/hook.py", hooks["Stop"][0]["hooks"][0]["command"])


# -- one place for the defaults file and laying blocks over it (ROADMAP 'Centralize configuration
# overlays', Codex 23 Nov 2026) -----------------------------------------------------------
# every block a module reads over the defaults file: (module, reader, defaults path)
LAYERED = (("loop", "cfg", ("live", "board", "loop")), ("board", "needs_cfg", ("live", "board", "needs")),
           ("board", "allowance_cfg", ("live", "board", "allowance")), ("board", "today_cfg", ("live", "board", "today")),
           ("board", "roadmaps_cfg", ("live", "board", "roadmaps")), ("board", "look_cfg", ("live", "board", "look")),
           ("board", "compact_cfg", ("live", "board", "compact")), ("board", "focus_cfg", ("live", "board", "focus")),
           ("freshness", "cfg", ("live", "board", "freshness")), ("live", "_fresh", ("live", "fresh")),
           ("backend", "cfg", ("live", "backend")), ("keats_pull", "cfg", ("live", "board", "keats")),
           ("suggest", "_c", ("suggest",)), ("snapshot", "tail_cfg", ("snapshot", "tail")))


class OverlayTest(unittest.TestCase):
    def test_deep_lays_dict_by_dict_and_drops_notes(self):
        base = {"_n": 1, "a": {"x": 1, "y": {"p": 1, "q": 2}, "_n": 0}, "l": [1, 2], "s": "base"}
        top = {"a": {"y": {"q": 3}, "z": 4}, "l": [9], "_note": "x", "new": {"k": 1}}
        self.assertEqual(conf.overlay(base, top),
                         {"a": {"x": 1, "y": {"p": 1, "q": 3}, "z": 4}, "l": [9], "s": "base", "new": {"k": 1}})
        self.assertEqual(conf.overlay({"a": 1}, ["not", "a", "dict"]), ["not", "a", "dict"])
        self.assertEqual(conf.overlay({"a": {"x": 1}}, {"a": 5}), {"a": 5})  # a word over a block: the word

    def test_flat_lays_only_the_named_blocks_key_by_key(self):
        base = {"words": {"a": "A", "b": "B"}, "legend": {"ok": 1, "bad": 2}, "work": {"words": {"w": 1}, "n": 1}}
        top = {"words": {"b": "b!", "_n": "note"}, "legend": {"ok": 9}, "work": {"words": {"v": 2}}}
        out = conf.overlay(base, top, ("words", "work", "work.words", "work.codes"))
        self.assertEqual(out["words"], {"a": "A", "b": "b!"})
        self.assertEqual(out["legend"], {"ok": 9})  # not named: top's whole, as before
        self.assertEqual(out["work"], {"n": 1, "words": {"w": 1, "v": 2}, "codes": {}})
        self.assertEqual(conf.overlay(base, None, ())["legend"], base["legend"])  # an empty top: the defaults
        with self.assertRaises(TypeError):
            conf.overlay(base, ["broken"], ("words",))  # a broken block says so, as it did
        with self.assertRaises(TypeError):
            conf.overlay(base, {"words": "broken"}, ("words",))

    def test_what_a_caller_changes_is_its_own(self):
        base = {"a": {"x": [1]}, "words": {"w": "W"}}
        for keys in (None, ("words",)):
            out = conf.overlay(base, {}, keys)
            out["a"]["x"].append(2)
            out["words"]["w"] = "changed"
            self.assertEqual(base, {"a": {"x": [1]}, "words": {"w": "W"}})


class LayeredTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.cfg_path, self.def_path = self.tmp / "atrium.json", self.tmp / "defaults.json"
        self.cfg = copy.deepcopy(SHIPPED)
        self.defaults = copy.deepcopy(REAL_DEFAULTS)
        self.write()
        patches = (mock.patch.dict(os.environ, {"ATRIUM_CONFIG": str(self.cfg_path)}),
                   mock.patch.object(conf, "DEFAULTS", self.def_path))
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def write(self):
        self.cfg_path.write_text(json.dumps(self.cfg), encoding="utf-8")
        self.def_path.write_text(json.dumps(self.defaults), encoding="utf-8")

    def _block(self, data, at):
        for k in at:
            data = data.setdefault(k, {})
        return data

    def test_every_module_reads_its_block_through_conf(self):
        import importlib
        for at in {a for _, _, a in LAYERED}:
            self._block(self.defaults, at)["probe"] = "/".join(at)
        self.write()
        for mod, fn, at in LAYERED:
            got = getattr(importlib.import_module(f"atrium.{mod}"), fn)()
            self.assertEqual(got.get("probe"), "/".join(at), f"{mod}.{fn}")
        # and no module reads the defaults file or lays blocks over it itself
        for p in sorted((ROOT / "atrium").glob("*.py")):
            if p.name.startswith("test_") or p.name == "conf.py":
                continue
            src = p.read_text(encoding="utf-8")
            for needle in ("DEFAULTS.read_text", "def _over(", "def _merge(","loop._over", "import _over"):
                self.assertNotIn(needle, src, p.name)

    def test_nested_overrides_keep_the_defaults_beside_them(self):
        from atrium import board, loop
        self.defaults["live"]["board"]["needs"]["words"] = {"a": "A", "b": "B"}
        self.cfg["live"]["board"]["needs"] = {"words": {"b": "mine"}}
        self.defaults["live"]["board"]["look"]["vars"] = {"sp-1": "1px", "sp-2": "2px"}
        self.cfg["live"]["board"]["look"] = {"vars": {"sp-2": "9px"}}
        self.write()
        self.assertEqual({k: board.needs_cfg()["words"][k] for k in "ab"}, {"a": "A", "b": "mine"})
        self.assertEqual(board.look_cfg()["vars"], {"sp-1": "1px", "sp-2": "9px"})
        self.assertEqual(loop.cfg(), conf.overlay(self.defaults["live"]["board"]["loop"], self.cfg["live"]["board"]["loop"]))

    def test_an_older_config_and_a_lost_defaults_file(self):
        from atrium import board, freshness
        self.cfg["live"]["board"].pop("needs", None)
        self.cfg["live"]["board"]["focus"] = None  # an empty block: the defaults stand
        self.write()
        self.assertEqual(board.needs_cfg(), conf.overlay(self.defaults["live"]["board"]["needs"], {}))
        self.assertEqual(board.focus_cfg()["words"], conf.overlay(self.defaults["live"]["board"]["focus"]["words"], {}))
        self.def_path.unlink()  # no defaults file: config.json's own keys
        self.assertEqual(freshness.cfg(), conf.overlay({}, self.cfg["live"]["board"]["freshness"]))
        self.def_path.write_text("[1, 2]", encoding="utf-8")  # not an object: the same
        self.assertEqual(board.needs_cfg(), {})
        self.cfg["live"].pop("board")  # a config with no board at all fails as before
        self.write()
        with self.assertRaises(KeyError):
            board.needs_cfg()

    def test_held_reads_each_file_once_and_the_next_build_reads_again(self):
        from atrium import board, loop
        real = conf._read_defaults
        with mock.patch.object(conf, "_read_defaults", side_effect=real) as rd:
            with conf.held():
                for _ in range(20):
                    board.needs_cfg(), board.look_cfg(), loop.cfg()
                with conf.held():  # nested: still the outer read
                    board.today_cfg()
            self.assertEqual(rd.call_count, 1)
            board.needs_cfg(), board.needs_cfg()  # outside a build: fresh each time
            self.assertEqual(rd.call_count, 3)
        self.assertIs(getattr(conf._held, "data", None), None)
        with conf.held():
            board.needs_cfg()
            self.defaults["live"]["board"]["needs"]["probe"] = "edited"
            self.write()
            self.assertNotIn("probe", board.needs_cfg())  # the build keeps the copy it started with
        with conf.held():
            self.assertEqual(board.needs_cfg()["probe"], "edited")  # the next build sees the edit

    def test_a_build_that_needs_no_default_never_opens_the_file(self):
        with mock.patch.object(conf, "_read_defaults", side_effect=AssertionError("read")):
            with conf.held():
                conf.section("live")

    def test_held_defaults_are_per_thread(self):
        import threading
        from atrium import board
        seen = {}
        with conf.held():
            mine = board.needs_cfg()
            self.defaults["live"]["board"]["needs"]["probe"] = "other thread"
            self.write()
            t = threading.Thread(target=lambda: seen.setdefault("other", board.needs_cfg()))
            t.start(), t.join()
            self.assertNotIn("probe", board.needs_cfg())
            self.assertEqual(board.needs_cfg(), mine)
        self.assertEqual(seen["other"]["probe"], "other thread")

    def test_changing_a_block_does_not_change_the_next_read(self):
        from atrium import board
        with conf.held():
            a = board.roadmaps_cfg()
            a["work"]["words"].clear()
            a["words"]["x"] = "y"
            b = board.roadmaps_cfg()
        self.assertTrue(b["work"]["words"])
        self.assertNotIn("x", b["words"])


class BuildReadsTest(unittest.TestCase):
    def test_a_whole_page_build_reads_each_file_once(self):
        from atrium.test_board import BoardBase, fixture

        class One(BoardBase):
            def runTest(inner):
                fixture(inner.review, inner.vault, inner.now)
                rc, rd = conf._read, conf._read_defaults
                with mock.patch.object(conf, "_read", side_effect=rc) as r, \
                        mock.patch.object(conf, "_read_defaults", side_effect=rd) as d:
                    inner.live.collect()
                    self.assertEqual((r.call_count, d.call_count), (1, 1))
                    inner.live.collect()  # the next build reads both again
                    self.assertEqual((r.call_count, d.call_count), (2, 2))

        result = unittest.TestResult()
        One().run(result)
        self.assertEqual(result.errors + result.failures, [], result.errors + result.failures)


# -- the whole configuration as atrium/ resolves it (Chuen, 16 Dec 2026: config.json holds only
# what differs from config_defaults.json) -------------------------------------------------
REFERENCE = Path(__file__).with_name("test_config_reference.json")


@functools.lru_cache(maxsize=None)
def _layered_calls():
    """Every conf.layered(default_at, config_at[, keys]) call in atrium/*.py, found in the source
    (a new reader is in the snapshot without being listed here): [(module, default_at, config_at, keys)]."""
    import ast
    import importlib
    calls = []
    for p in sorted((ROOT / "atrium").glob("*.py")):
        if p.name.startswith("test_") or p.name == "conf.py":
            continue
        for node in ast.walk(ast.parse(p.read_text(encoding="utf-8"))):
            f = getattr(node, "func", None)
            if not (isinstance(f, ast.Attribute) and f.attr == "layered"
                    and isinstance(f.value, ast.Name) and f.value.id == "conf"):
                continue
            args = []
            for a in node.args:
                try:
                    args.append(ast.literal_eval(a))
                except ValueError:  # a named tuple of keys (board.ROADMAPS_KEYS): the module's value
                    args.append(getattr(importlib.import_module(f"atrium.{p.stem}"), a.id))
            calls.append((p.stem, args[0], args[1], args[2] if len(args) > 2 else None))
    return tuple(calls)


SHIPPED = full_config()  # every value, as the modules see it


def _bare(v):
    if isinstance(v, dict):
        return {k: _bare(x) for k, x in v.items() if not (isinstance(k, str) and k.startswith("_"))}
    if isinstance(v, list):
        return [_bare(x) for x in v]
    return v


def resolved() -> dict:
    """{"layered": each layered block by its config.json path, "raw": config.json's other keys
    (notes dropped)}: everything a module can read, whichever file a value sits in."""
    calls = _layered_calls()
    out = {"layered": {}, "raw": _bare(conf.load())}
    for _, default_at, config_at, keys in calls:
        name = ".".join(config_at)
        assert name not in out["layered"], f"two readers of {name}"
        out["layered"][name] = conf.layered(default_at, config_at, keys)
    for _, _, config_at, _ in calls:  # a layered block is read only through layered()
        node = out["raw"]
        for k in config_at[:-1]:
            node = node.get(k) or {}
        node.pop(config_at[-1], None)
    return out


class ResolvedConfigTest(unittest.TestCase):
    """The shipped files, resolved, equal the committed reference: an edit to config.json or
    config_defaults.json that changes what a module reads fails here until the reference is
    rewritten on purpose (python -m atrium.test_atrium_config --write-reference)."""

    def test_the_resolved_config_equals_the_reference(self):
        with mock.patch.dict(os.environ, {"ATRIUM_CONFIG": ""}):
            got = resolved()
        want = json.loads(REFERENCE.read_text(encoding="utf-8"))
        self.assertEqual(sorted(got["layered"]), sorted(want["layered"]))
        for name in want["layered"]:
            self.assertEqual(got["layered"][name], want["layered"][name], name)
        self.assertEqual(got["raw"], want["raw"])

    def test_config_json_repeats_no_default(self):
        """Every layered block in config.json holds only what differs from its default."""
        same = []
        for _, default_at, config_at, keys in _layered_calls():
            same += repeats(conf._at(REAL_DEFAULTS, default_at), conf._at(RAW, config_at), keys, config_at)
        self.assertEqual(same, [], "config.json repeats these defaults")


def repeats(base, top, keys, at=()) -> list[tuple]:
    """The paths in top that could go without changing conf.overlay(base, top, keys): a value equal
    to base's, at any depth the overlay rule looks into (every dict for the deep rule; the top
    level and the named blocks for the flat one; elsewhere top's block stands whole)."""
    if not (isinstance(base, dict) and isinstance(top, dict)):
        return []
    out = []
    for k, v in top.items():
        if (isinstance(k, str) and k.startswith("_")) or k not in base:
            continue
        if _bare(v) == _bare(base[k]):
            out.append(at + (k,))
        elif keys is None:
            out += repeats(base[k], v, None, at + (k,))
        elif k in keys:  # a named block: one level, then the blocks named inside it
            inner = tuple(n[len(k) + 1:] for n in keys if n.startswith(k + "."))
            out += repeats(base[k], v, inner, at + (k,))
    return out


if __name__ == "__main__":
    if sys.argv[1:] == ["--write-reference"]:
        os.environ.pop("ATRIUM_CONFIG", None)
        REFERENCE.write_text(json.dumps(resolved(), indent=1, ensure_ascii=False, sort_keys=True) + "\n",
                             encoding="utf-8")
        print(REFERENCE)
    else:
        unittest.main(verbosity=2)
