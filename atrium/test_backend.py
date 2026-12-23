"""python -m unittest atrium.test_backend -v

Detect outdated backend code (atrium/ROADMAP.md): the running hub served the
new app.js while its old Python left the keyboard block and every source line out of /data.
Here: the hub knows the code it imported (atrium/backend.py) and says when the disk has newer,
in /data and in the stream's quiet beat; the page keeps the page files it runs while that is so;
Restart hub restarts only this server (a stand-in loop process is still running afterwards and
no loop file is written), and refuses while a loop control is being handled or another write is
in flight; every word and number is config, with the same keys in the defaults file.
Temp .review, temp vault, temp module files; no browser, no network beyond loopback."""
import http.client
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path
from unittest import mock

from atrium import conf
from atrium.test_board import BoardBase, fixture
from atrium.test_live import SHIPPED, w

BACK = SHIPPED["live"]["backend"]
HERE = Path(__file__).resolve().parent
JS = (HERE / SHIPPED["live"]["page_dir"] / "app.js").read_text(encoding="utf-8")


class Base(BoardBase):
    def setUp(self):
        super().setUp()
        fixture(self.review, self.vault, self.now)
        self.code = self.tmp / "code"
        self.code.mkdir()
        cfg = json.loads((self.tmp / "atrium.json").read_text(encoding="utf-8"))
        cfg["live"]["backend"]["roots"] = [str(self.code)]  # only the temp modules count as the hub's code
        cfg["live"]["backend"]["check_s"] = 0
        cfg["live"]["backend"]["restart"]["delay_s"] = 0
        (self.tmp / "atrium.json").write_text(json.dumps(cfg), encoding="utf-8")
        from atrium import backend
        self.backend = backend

    def module(self, name="hubpart.py", text="X = 1\n"):
        """A module of 'the hub' in the temp roots, imported into this process."""
        p = self.code / name
        p.write_text(text, encoding="utf-8")
        mod_name = f"atrium_test_code_{uuid.uuid4().hex}"
        spec = importlib.util.spec_from_file_location(mod_name, p)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        sys.modules[mod_name] = mod
        self.addCleanup(sys.modules.pop, mod_name, None)
        return p

    @staticmethod
    def change(p: Path, text="X = 2  # changed on disk\n"):
        before = p.stat().st_mtime_ns
        p.write_text(text, encoding="utf-8")
        os.utime(p, ns=(before + 2_000_000_000, before + 2_000_000_000))  # a later mtime, whatever the clock's grain

    def data(self, srv):
        code, _, body = self.get(srv, "/data")
        self.assertEqual(code, 200)
        return json.loads(body)

    def post(self, srv, path, body):
        c = http.client.HTTPConnection(*srv.server_address[:2], timeout=10)
        c.request("POST", path, json.dumps(body), {"Content-Type": "application/json"})
        r = c.getresponse()
        out = r.status, r.read()
        c.close()
        return out


class IdentityTest(Base):
    def test_unchanged_code_is_not_stale(self):
        self.module()
        self.assertEqual(self.backend.view(self.backend.Identity())["stale"], False)

    def test_a_changed_module_makes_the_hub_stale_and_is_named(self):
        p = self.module()
        ident = self.backend.Identity()
        self.change(p)
        v = self.backend.view(ident)
        self.assertTrue(v["stale"])
        self.assertEqual(v["n"], 1)
        self.assertIn(p.name, v["text"])
        self.assertIn(ident.started.strftime(BACK["time_format"]), v["text"])
        self.assertIn(p.name, v["newer"])

    def test_a_deleted_module_counts_as_changed(self):
        p = self.module()
        ident = self.backend.Identity()
        os.remove(p)  # a temp file of this test
        self.assertEqual(len(ident.check(force=True)), 1)

    def test_tests_and_other_folders_do_not_count(self):
        t = self.module("test_hubpart.py")
        ident = self.backend.Identity()
        self.change(t)
        self.assertEqual(ident.check(force=True), [])

    def test_a_module_imported_after_start_is_taken_as_it_was_then(self):
        ident = self.backend.Identity()
        p = self.module("late.py")  # imported later, as the hub's lazy imports are
        self.assertEqual(ident.check(force=True), [])
        self.change(p)
        self.assertEqual([Path(f).name for f in ident.check(force=True)], ["late.py"])

    def test_checks_are_spaced_by_check_s(self):
        cfg = json.loads((self.tmp / "atrium.json").read_text(encoding="utf-8"))
        cfg["live"]["backend"]["check_s"] = 60
        (self.tmp / "atrium.json").write_text(json.dumps(cfg), encoding="utf-8")
        p = self.module()
        t = [100.0]
        ident = self.backend.Identity(clock=lambda: t[0])
        self.assertEqual(ident.check(), [])
        self.change(p)
        self.assertEqual(ident.check(), [])  # not looked again yet
        t[0] += 61
        self.assertEqual(len(ident.check()), 1)

    def test_many_files_are_capped_in_the_words(self):
        ps = [self.module(f"m{i}.py") for i in range(BACK["files_max"] + 2)]
        ident = self.backend.Identity()
        for p in ps:
            self.change(p)
        v = self.backend.view(ident)
        self.assertIn(BACK["files_more"].format(what="", n=2).strip(), v["text"])

    def test_the_command_line_is_this_ones_without_drop_args(self):
        with mock.patch.object(sys, "orig_argv", ["python", "-m", "atrium", "live", "--open"], create=True):
            self.assertEqual(self.backend.command(), [sys.executable, "-m", "atrium", "live"])
        with mock.patch.object(sys, "orig_argv", [], create=True):
            self.assertIsNone(self.backend.command())

    @unittest.skipUnless(os.name == "nt", "8.3 short names are a Windows filesystem feature")
    def test_a_root_and_module_under_a_short_name_still_count(self):
        """GitHub's runner has TEMP under C:\\Users\\RUNNER~1: the roots and the imported modules
        were spelt short, resolve() made the roots long, and nothing matched (CI, 16 Dec 2026)."""
        import ctypes
        buf = ctypes.create_unicode_buffer(1024)
        n = ctypes.windll.kernel32.GetShortPathNameW(str(self.code), buf, len(buf))
        if not n or buf.value.lower() == str(self.code).lower():
            self.skipTest("this volume gives no 8.3 short name")  # the CI runner's does
        self.code = Path(buf.value)
        cfg = json.loads((self.tmp / "atrium.json").read_text(encoding="utf-8"))
        cfg["live"]["backend"]["roots"] = [str(self.code)]
        (self.tmp / "atrium.json").write_text(json.dumps(cfg), encoding="utf-8")
        p = self.module()
        ident = self.backend.Identity()
        self.assertEqual(len(ident.files), 1)
        self.change(p)
        self.assertEqual([Path(f).name for f in ident.check(force=True)], [p.name])


class OpenTabTest(Base):
    """A tab that is open while the hub's code changes under it."""

    def test_data_and_the_beat_say_the_code_changed(self):
        p = self.module()
        srv = self.serve()
        first = self.data(srv)
        self.assertFalse(first["fresh"]["code"]["stale"])
        self.assertEqual(first["backend"]["http_path"], BACK["restart"]["http_path"])
        from atrium import run_claude
        self.assertEqual(first["backend"]["token"], run_claude.TOKEN)
        self.change(p)
        later = self.data(srv)
        self.assertTrue(later["fresh"]["code"]["stale"])
        self.assertEqual(later["version"], first["version"])  # the board itself did not change
        self.assertEqual(later["fresh"]["boot"], first["fresh"]["boot"])
        beat = srv.RequestHandlerClass.hub.stamp()
        self.assertTrue(beat["code"]["stale"])

    def test_the_page_has_no_words_of_its_own(self):
        for word in BACK["words"].values():
            self.assertNotIn(word.split("{")[0].strip(), JS)


ASSETS = SHIPPED["live"]["assets"]
NODE = shutil.which("node")
# The served app.js under node, as an open tab: each step hands it one real /data answer, stream
# update or quiet beat taken from the test's servers, and prints what the tab then shows and how
# many times it asked to reload. draw() and the timers only count (atrium/test_fresh.py's LATE).
TAB = r"""
const fs = require("fs"), vm = require("vm");
const asks = [], streams = [];
let reloads = 0;
class EventSource {
  constructor(url) { this.url = url; this.on = {}; this.readyState = 1; streams.push(this); }
  addEventListener(t, f) { this.on[t] = f; }
  close() { this.readyState = 2; }
}
EventSource.CLOSED = 2;
const document = {hidden: false, documentElement: {style: {setProperty() {}, removeProperty() {}}, dataset: {}},
  addEventListener() {}, getElementById() { return null; }, querySelectorAll() { return []; }};
const ctx = vm.createContext({document, location: {search: "", reload() { reloads++; }},
  URLSearchParams, console, setTimeout, clearTimeout, EventSource,
  matchMedia: () => ({matches: false, addEventListener() {}}), addEventListener() {}, confirm: () => true,
  localStorage: {getItem() { return null; }, setItem() {}}, Date, JSON, Promise, String, Object, Math,
  fetch(url) { return new Promise(res => asks.push(d => res({ok: true, json: () => Promise.resolve(d)}))); }});
vm.runInContext(fs.readFileSync(process.argv[2], "utf8"), ctx);
ctx.draw = () => {}; ctx.tick = () => {}; ctx.stamp = () => {}; ctx.outdated = () => {};
const settle = async () => { for (let i = 0; i < 20; i++) await new Promise(r => setImmediate(r)); };  // turns, not 0 ms timers (test_fresh's LATE)
const steps = JSON.parse(fs.readFileSync(process.argv[3], "utf8"));
const S = () => streams[streams.length - 1];
const out = [];
(async () => {
  for (const [kind, d] of steps) {
    if (kind === "data") { if (!asks.length) ctx.fetchData(); asks.shift()(d); }
    else S().on[kind]({data: JSON.stringify(d)});
    await settle();
    while (asks.length > 1) asks.shift();  // a beat that asked for /data: answered by the next "data" step
    out.push(Object.assign({reloads}, vm.runInContext("D && {version: D.version, boot: D.fresh.boot, page: D.fresh.page}", ctx)));
  }
  console.log(JSON.stringify(out));
})().catch(e => { console.error(e && e.stack || e); process.exit(1); });
"""


class AssetsTest(Base):
    """atrium/ROADMAP.md "Keep browser assets compatible with the running backend":
    a stale server read freshly changed page files from disk, so a fresh tab ran the
    new app.js against the old Python's /data, and an open tab saw the new page stamp (unthrottled)
    before the restart notice (checked every check_s) and reloaded into the same mismatch. Here the
    page files are a temp copy, changed while a server runs, as an update landing would."""

    def setUp(self):
        super().setUp()
        self.app = self.tmp / "app"
        shutil.copytree(HERE / SHIPPED["live"]["page_dir"], self.app / SHIPPED["live"]["page_dir"])
        self.page = self.app / SHIPPED["live"]["page_dir"]
        patch = mock.patch.object(self.live, "HERE", self.app)
        patch.start()
        self.addCleanup(patch.stop)
        self.old = {n: (self.page / n).read_bytes() for n in ("index.html", "app.js", "style.css")}

    def body(self, srv, path):
        code, ctype, body = self.get(srv, path)
        return code, body

    def update(self, *names):
        """New page files on disk, as a commit landing writes them."""
        for n in names:
            p = self.page / n
            self.change(p, p.read_text(encoding="utf-8") + f"\n/* {n} updated {uuid.uuid4().hex} */\n")

    def test_a_fresh_tab_during_an_update_gets_the_files_its_server_runs(self):
        mod = self.module()
        srv = self.serve()
        before = self.data(srv)["fresh"]
        self.update("app.js", "index.html")
        self.change(mod)  # and the Python with it: this server is now the old version
        for path, name in (("/", "index.html"), ("/app.js", "app.js"), ("/style.css", "style.css")):
            code, body = self.body(srv, path)
            self.assertEqual(code, 200, path)
            self.assertEqual(body, self.old[name], path)  # byte for byte the run's own copy
        for name in ("index.html", "app.js"):
            self.assertNotEqual(self.old[name], (self.page / name).read_bytes(), name)  # the disk has newer
        after = self.data(srv)["fresh"]
        self.assertEqual(after["page"], before["page"])  # the served generation's stamp: no reload into new files
        self.assertTrue(after["code"]["stale"])
        self.assertEqual(after["code"]["n"], 3)  # the module and both page files need the restart
        for name in ("app.js", "index.html", mod.name):
            self.assertIn(name, after["code"]["text"])
        (self.page / "extra.js").write_text("// new\n", encoding="utf-8")
        self.assertEqual(self.body(srv, "/extra.js")[0], 404)  # not in this run's set

    def test_page_files_alone_changing_ask_for_a_restart(self):
        srv = self.serve()
        self.assertFalse(self.data(srv)["fresh"]["code"]["stale"])
        self.update("style.css")
        code = self.data(srv)["fresh"]["code"]
        self.assertTrue(code["stale"])
        self.assertEqual(code["n"], 1)
        self.assertIn("style.css", code["text"])
        self.assertEqual(self.body(srv, "/style.css")[1], self.old["style.css"])

    def test_the_restarted_run_serves_the_new_files(self):
        one = self.serve()
        first = self.data(one)["fresh"]
        self.update("app.js")
        two = self.serve()  # what Restart hub starts: another run, which reads the disk's files
        self.assertEqual(self.body(two, "/app.js")[1], (self.page / "app.js").read_bytes())
        again = self.data(two)["fresh"]
        self.assertNotEqual(again["page"], first["page"])
        self.assertFalse(again["code"]["stale"])
        self.assertEqual(self.body(one, "/app.js")[1], self.old["app.js"])  # the old run still serves its own

    def test_a_file_changing_while_read_is_read_again(self):
        real, hits = self.live._read_page, []

        def read(p):
            out = real(p)
            if p.name == "app.js" and not hits:  # written to while the start read it
                hits.append(p)
                self.update("app.js")
            return out
        with mock.patch.object(self.live, "_read_page", side_effect=read):
            srv = self.serve()
        self.assertEqual(len(hits), 1)
        self.assertEqual(self.body(srv, "/app.js")[1], (self.page / "app.js").read_bytes())
        self.assertFalse(self.data(srv)["fresh"]["code"]["stale"])

    def test_page_files_that_never_hold_still_serve_only_the_restart_line(self):
        real = self.live._read_page

        def read(p):
            out = real(p)
            if p.name == "app.js":
                self.update("app.js")  # every try
            return out
        with mock.patch.object(self.live, "_read_page", side_effect=read) as r:
            srv = self.serve()
        self.assertEqual(sum(1 for c in r.call_args_list if c.args[0].name == "app.js"), ASSETS["read_tries"])
        for path in ("/", "/app.js", "/style.css"):
            code, body = self.body(srv, path)
            self.assertEqual(code, ASSETS["unavailable_status"], path)
            self.assertEqual(body.decode("utf-8"), ASSETS["words"]["restart_only"])
        self.assertEqual(self.body(srv, "/nope.txt")[0], 404)
        self.assertIn("board", self.data(srv))  # the data still serves; the notice is the page's

    @unittest.skipUnless(NODE, "node is not on PATH")
    def test_an_open_tab_reloads_only_into_files_its_server_matches(self):
        """The served app.js itself, open while the update lands: it keeps running while its hub is
        stale (whatever the check_s spacing), and reloads once the restarted hub answers."""
        mod = self.module()
        cfg = json.loads((self.tmp / "atrium.json").read_text(encoding="utf-8"))
        cfg["live"]["backend"]["check_s"] = 3600  # the Python check lags: the old reload window
        (self.tmp / "atrium.json").write_text(json.dumps(cfg), encoding="utf-8")
        one = self.serve()
        hub = one.RequestHandlerClass.hub
        served = self.body(one, "/app.js")[1]
        beat = lambda h: dict(h.stamp(), **self.live._clock())  # noqa: E731 -- the stream's quiet beat
        steps = [("data", self.data(one))]
        self.update("app.js", "style.css")
        self.change(mod)
        steps += [("stamp", beat(hub)), ("data", self.data(one))]  # in the check_s window
        w(self.review, "runner.log", "more\n")  # a new board from the stale hub
        steps += [("update", self.data(one))]
        two = self.serve()  # restarted
        self.change(mod, "X = 3  # changed again since the restart\n")
        steps += [("update", self.data(two))]  # stale too, yet its page files match its Python
        self.assertTrue(steps[-1][1]["fresh"]["code"]["stale"])
        with tempfile.TemporaryDirectory() as t:
            js, plan, script = Path(t) / "app.js", Path(t) / "steps.json", Path(t) / "tab.js"
            js.write_bytes(served)
            plan.write_text(json.dumps(steps), encoding="utf-8")
            script.write_text(TAB, encoding="utf-8")
            run = subprocess.run([NODE, str(script), str(js), str(plan)], capture_output=True, text=True,
                                 encoding="utf-8", timeout=60)
        self.assertEqual(run.returncode, 0, run.stderr)
        out = json.loads(run.stdout.strip().splitlines()[-1])
        first = steps[0][1]["fresh"]
        self.assertEqual([o["reloads"] for o in out], [0, 0, 0, 0, 1])
        self.assertTrue(all(o["page"] == first["page"] for o in out))  # it never took another run's files
        self.assertEqual(out[3]["version"], steps[3][1]["version"])  # the stale hub's new board was shown
        self.assertNotEqual(steps[4][1]["fresh"]["page"], first["page"])
        self.assertEqual(self.body(two, "/app.js")[1], (self.page / "app.js").read_bytes())

    def test_defaults_file_has_the_same_keys(self):
        d = json.loads(conf.DEFAULT.with_name("config_defaults.json").read_text(encoding="utf-8"))["live"]["assets"]
        real = {k: v for k, v in ASSETS.items() if not k.startswith("_")}
        self.assertEqual(sorted(d), sorted(real))
        self.assertEqual(sorted(d["words"]), sorted(real["words"]))
        self.assertNotIn(ASSETS["words"]["restart_only"].split("(")[0].strip(), JS)


class RestartTest(Base):
    def running(self):
        srv = self.live.make_server()
        popen = mock.Mock()
        done = {}
        t = threading.Thread(target=lambda: done.setdefault("again", self.live.run(srv, popen=popen)), daemon=True)
        t.start()
        self.addCleanup(lambda: (srv.shutdown(), t.join(5)) if t.is_alive() else None)
        return srv, popen, t, done

    def token(self):
        from atrium import run_claude
        return run_claude.TOKEN

    def test_restart_needs_the_token(self):
        srv, popen, t, _ = self.running()
        code, _ = self.post(srv, BACK["restart"]["http_path"], {"token": "nope"})
        self.assertEqual(code, 403)
        self.assertTrue(t.is_alive())
        popen.assert_not_called()

    def test_a_token_with_other_letters_is_forbidden_too(self):
        # secrets.compare_digest raises TypeError on a non-ASCII str: that was a 400, not the 403
        srv, popen, t, _ = self.running()
        code, _ = self.post(srv, BACK["restart"]["http_path"], {"token": "n\u00f6pe"})
        self.assertEqual(code, 403)
        self.assertTrue(t.is_alive())
        popen.assert_not_called()

    def test_restart_stops_this_server_starts_it_again_and_leaves_loops_running(self):
        # a stand-in for a coding loop the hub started: its own process, as loop._start launches it
        loop_proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(loop_proc.wait, 10)
        self.addCleanup(loop_proc.kill)
        loop_dir = self.tmp / "repo" / ".claude-loop"
        loop_dir.mkdir(parents=True)
        srv, popen, t, done = self.running()
        from atrium import loop
        with mock.patch.object(sys, "orig_argv", ["python", "-m", "atrium", "live", "--open"], create=True), \
                mock.patch.object(loop, "act") as loop_act:
            code, body = self.post(srv, BACK["restart"]["http_path"], {"token": self.token()})
            self.assertEqual(code, 200)
            self.assertEqual(json.loads(body), {"ok": True, "said": BACK["words"]["restarting"]})
            t.join(10)
        self.assertFalse(t.is_alive())  # the server stopped
        self.assertTrue(done["again"])
        popen.assert_called_once()
        argv = popen.call_args[0][0]
        self.assertEqual(argv, [sys.executable, "-m", "atrium", "live"])  # --open dropped: no second tab
        with self.assertRaises(OSError):  # its port was freed before the new hub was started
            http.client.HTTPConnection(*srv.server_address[:2], timeout=1).request("GET", "/data")
        loop_act.assert_not_called()
        self.assertIsNone(loop_proc.poll())  # the loop is still running
        self.assertEqual(list(loop_dir.iterdir()), [])  # and no STOP file was written for it

    def test_restart_waits_while_a_loop_control_is_pending(self):
        srv, popen, t, _ = self.running()
        from atrium import loop
        with mock.patch.object(loop, "controls_busy", return_value=True), \
                mock.patch.object(sys, "orig_argv", ["python", "x"], create=True):
            code, body = self.post(srv, BACK["restart"]["http_path"], {"token": self.token()})
        self.assertEqual((code, json.loads(body)["ok"]), (200, False))
        self.assertEqual(json.loads(body)["said"], BACK["words"]["busy"])
        time.sleep(0.2)
        self.assertTrue(t.is_alive())
        popen.assert_not_called()

    def test_restart_waits_while_another_write_is_in_flight(self):
        srv, popen, t, _ = self.running()
        srv.inflight = 1  # another POST being handled
        with mock.patch.object(sys, "orig_argv", ["python", "x"], create=True):
            _, body = self.post(srv, BACK["restart"]["http_path"], {"token": self.token()})
        self.assertFalse(json.loads(body)["ok"])
        self.assertTrue(t.is_alive())

    def test_a_real_pending_start_counts_as_busy(self):
        from atrium import loop
        proc = mock.Mock(poll=mock.Mock(return_value=None))
        with mock.patch.dict(loop._PENDING, {"repo": {"t": time.time(), "proc": proc, "at": None, "pid": 1}}):
            self.assertTrue(loop.controls_busy())
        self.assertFalse(loop.controls_busy())

    def test_without_a_relaunch_nothing_is_started(self):
        srv = self.live.make_server()
        threading.Timer(0.1, srv.shutdown).start()
        popen = mock.Mock()
        self.assertFalse(self.live.run(srv, popen=popen))
        popen.assert_not_called()

    def test_restart_off_refuses(self):
        cfg = json.loads((self.tmp / "atrium.json").read_text(encoding="utf-8"))
        cfg["live"]["backend"]["restart"]["on"] = False
        (self.tmp / "atrium.json").write_text(json.dumps(cfg), encoding="utf-8")
        srv, popen, t, _ = self.running()
        code, _ = self.post(srv, BACK["restart"]["http_path"], {"token": self.token()})
        self.assertEqual(code, 405)  # no such route while it is off
        self.assertIsNone(self.data(srv)["backend"])


class ConfigTest(Base):
    def test_defaults_file_has_the_same_keys(self):
        d = json.loads(conf.DEFAULT.with_name("config_defaults.json").read_text(encoding="utf-8"))["live"]["backend"]
        real = {k: v for k, v in BACK.items() if not k.startswith("_")}
        self.assertEqual(sorted(d), sorted(real))
        self.assertEqual(sorted(d["words"]), sorted(real["words"]))
        self.assertEqual(sorted(d["restart"]), sorted(real["restart"]))

    def test_a_config_without_the_section_uses_the_defaults(self):
        cfg = json.loads((self.tmp / "atrium.json").read_text(encoding="utf-8"))
        del cfg["live"]["backend"]
        (self.tmp / "atrium.json").write_text(json.dumps(cfg), encoding="utf-8")
        self.assertEqual(self.backend.cfg()["words"], BACK["words"])
        self.assertEqual(self.data(self.serve())["backend"]["words"]["button"], BACK["words"]["button"])


if __name__ == "__main__":
    import unittest
    unittest.main(verbosity=2)
