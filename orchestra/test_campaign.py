"""Tests for orchestra/campaign.py and the runner's use of it: fake clock, fake lane,
mocked process killing. No model calls, no real processes killed.

    .venv\\Scripts\\python.exe -m unittest orchestra.test_campaign -v
"""
import datetime as dt
import importlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "hooks"))
import campaign  # noqa: E402
import guard  # noqa: E402
sys.path.append(str(HERE.parent))  # testing_git; appended so it never shadows a local module
import testing_git  # noqa: E402
import test_runner as TR  # noqa: E402  (its fake lane and task template; its tests are not re-run here)
# Never a real window or toast from a test (orchestra/visible.py: the live window and toasts).
os.environ["ORCHESTRA_LIVE_WINDOW"] = "false"
os.environ["ORCHESTRA_TOASTS"] = "false"


# Shipped amounts are read, never hardcoded: Chuen raises them (10x on 16 Dec 2026).
SHIPPED = json.loads((HERE / "config.json").read_text(encoding="utf-8"))
BASE_CAP = float(SHIPPED["daily_spend_cap_usd"])
NIGHT_CAP = float(SHIPPED["standing_campaigns"][0]["overrides"]["daily_spend_cap_usd"])
NIGHT_CLAUDE = SHIPPED["standing_campaigns"][0]["overrides"]["lane_slots"]["claude"]
# The daytime rule (Chuen, 23 Dec 2026: "i want it auto work"): with nightly it covers the whole day, so no
# weekly campaign has to be renewed by hand for Orchestra to keep dispatching.
DAYTIME = next(r for r in SHIPPED["standing_campaigns"] if r["name"] == "daytime")
DAY_CAP = float(DAYTIME["overrides"]["daily_spend_cap_usd"])
UTC = dt.timezone.utc
START = dt.datetime(2026, 11, 2, 20, 0, tzinfo=UTC)
STOP = dt.datetime(2026, 11, 4, 18, 0, tzinfo=UTC)  # 18:00 Europe/London: GMT in November
BEFORE = dt.datetime(2026, 11, 2, 20, 0, tzinfo=UTC)
AFTER = dt.datetime(2026, 11, 4, 18, 0, 1, tzinfo=UTC)
CFG = {"lane_slots": {"claude": 1, "codex": 1}, "daily_spend_cap_usd": 5.0, "other": 7}


def sprint(**over):
    c = {"schema": 1, "id": "sprint", "purpose": "test", "enabled": True,
         "started_at": "2026-11-02T20:00:00Z", "stop_at": "2026-11-04T18:00:00Z",
         "stop_at_source": "Chuen in chat, 2 Nov", "timezone": "Europe/London",
         "overrides": {"lane_slots": {"claude": 3, "codex": 1}, "daily_spend_cap_usd": 400},
         "restart_after_stop": False}
    c.update(over)
    return c


class CampaignFileTest(unittest.TestCase):
    """campaign.json on its own: validation, overrides before/after stop_at."""

    def setUp(self):
        self.review = Path(tempfile.mkdtemp())
        self.logged = []

    def tearDown(self):
        shutil.rmtree(self.review, ignore_errors=True)

    def write(self, data):
        (self.review / "campaign.json").write_text(data if isinstance(data, str) else json.dumps(data))

    def eff(self, now):
        return campaign.apply(CFG, self.review, now, self.logged.append)

    def test_overrides_win_before_stop_at_and_end_after_it(self):
        self.write(sprint())
        e = self.eff(BEFORE)
        self.assertEqual(e["lane_slots"], {"claude": 3, "codex": 1})
        self.assertEqual(e["daily_spend_cap_usd"], 400.0)
        self.assertEqual(e["other"], 7)
        self.assertEqual(self.eff(STOP - dt.timedelta(seconds=1))["lane_slots"]["claude"], 3)
        for t in (STOP, AFTER, AFTER + dt.timedelta(days=30), START - dt.timedelta(seconds=1)):
            self.assertEqual(self.eff(t), CFG, t)
        self.assertEqual(self.logged, [])

    def test_disabled_campaign_applies_nothing(self):
        self.write(sprint(enabled=False))
        self.assertEqual(self.eff(BEFORE), CFG)

    def test_no_campaign_is_config_json(self):
        self.assertEqual(self.eff(BEFORE), CFG)

    def test_malformed_campaign_is_ignored_whole_and_logged(self):
        bad = [
            "{not json",
            "[]",
            json.dumps(sprint(schema=2)),
            json.dumps(sprint(stop_at="2026-11-04T18:00")),  # no offset: zone is a guess
            json.dumps(sprint(stop_at="2026-11-01T18:00:00Z")),  # before started_at
            json.dumps(sprint(enabled="yes")),
            json.dumps(sprint(timezone="UTC")),
            json.dumps(sprint(extra_field=1)),
            # lane_slots fine, cap bad: neither may apply (never half a file)
            json.dumps(sprint(overrides={"lane_slots": {"claude": 3}, "daily_spend_cap_usd": "lots"})),
            json.dumps(sprint(overrides={"lane_slots": {"claude": 0}})),
            json.dumps(sprint(overrides={"timeout_s": {"heavy": 99999}})),  # not an overridable key
            json.dumps({k: v for k, v in sprint().items() if k != "stop_at_source"}),
        ]
        for text in bad:
            self.logged.clear()
            self.write(text)
            self.assertEqual(self.eff(BEFORE), CFG, text)
            self.assertEqual(len(self.logged), 1, text)
            self.assertIn("ignored", self.logged[0])

    def test_underscore_keys_are_comments(self):
        self.write(sprint(_note="why"))
        self.assertEqual(self.eff(BEFORE)["daily_spend_cap_usd"], 400.0)

    def test_tracked_seed_is_the_sprint_chuen_set(self):
        seed = json.loads((HERE / "campaign_seed.json").read_text(encoding="utf-8"))
        self.assertEqual(campaign.validate(seed), [])
        self.assertEqual(campaign.parse_utc(seed["stop_at"]), STOP)
        self.assertEqual(campaign.london(STOP).strftime("%a %d %b %H:%M"), "Wed 04 Nov 18:00")
        self.assertEqual(seed["overrides"], {"lane_slots": {"claude": 3, "codex": 1}, "daily_spend_cap_usd": 400})
        self.assertEqual(seed["stop_at_source"], "Chuen in chat, 2 Nov")
        self.assertFalse(seed["restart_after_stop"])
        cfg = json.loads((HERE / "config.json").read_text(encoding="utf-8"))
        # gemini: 1 added by Chuen's request, 12 Nov 2026 (Gemini via the Antigravity CLI)
        self.assertEqual(cfg["lane_slots"], {"claude": 1, "codex": 1, "copilot": 1, "gemini": 1})
        self.assertEqual(cfg["daily_spend_cap_usd"], BASE_CAP)

    def test_seed_installs_once_and_a_deleted_campaign_stays_deleted(self):
        repo = Path(tempfile.mkdtemp())
        try:
            (repo / "orchestra").mkdir()
            (repo / "orchestra" / "campaign_seed.json").write_text(json.dumps(sprint()))
            self.assertTrue(campaign.seed(self.review, repo))
            self.assertEqual(json.loads((self.review / "campaign.json").read_text())["id"], "sprint")
            self.assertFalse(campaign.seed(self.review, repo))  # already there
            (self.review / "campaign.json").unlink()
            self.assertFalse(campaign.seed(self.review, repo))  # Chuen deleted it: not resurrected
            self.assertFalse((self.review / "campaign.json").exists())
        finally:
            shutil.rmtree(repo, ignore_errors=True)

    def test_state_now_line(self):
        self.write(sprint())
        now = dt.datetime(2026, 11, 2, 20, 0, tzinfo=UTC)
        line = campaign.campaign_line(self.review, now)
        self.assertTrue(line.startswith("**Sprint:** ends Wed 18:00, 1 d 22 h left, Claude ×3, Codex ×1"), line)
        self.assertIn("ended", campaign.campaign_line(self.review, AFTER))
        campaign.pause(self.review, BEFORE)
        self.assertIn("paused by Chuen", campaign.campaign_line(self.review, now))


class ControlTest(unittest.TestCase):
    """control.json: pause / resume / stop, persistence, the deadline on resume."""

    def setUp(self):
        self.review = Path(tempfile.mkdtemp())
        (self.review / "campaign.json").write_text(json.dumps(sprint()))

    def tearDown(self):
        shutil.rmtree(self.review, ignore_errors=True)

    def test_autopilot_switch_is_runtime_and_does_not_block_dispatch(self):
        self.assertFalse(campaign.autopilot_off(self.review))
        campaign.set_autopilot(self.review, False, BEFORE)
        self.assertTrue(campaign.autopilot_off(self.review))
        self.assertIsNone(campaign.dispatch_block(self.review))  # queued tasks still run
        campaign.set_autopilot(self.review, True, BEFORE)
        self.assertFalse(campaign.autopilot_off(self.review))

    def test_autopilot_off_makes_refill_write_nothing(self):
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "atrium"))
        import autopilot
        campaign.set_autopilot(self.review, False, BEFORE)
        made = autopilot.refill(cfg={"autopilot": True}, review=self.review, repo=self.review, vault=None,
                                state={}, available={}, power={}, busy={}, files_of=None, log=lambda *_: None)
        self.assertEqual(made, [])
        self.assertFalse((self.review / "queue").exists())

    def test_pause_and_resume_within_the_deadline(self):
        self.assertIsNone(campaign.dispatch_block(self.review))
        campaign.pause(self.review, BEFORE)
        self.assertEqual(campaign.dispatch_block(self.review), "paused by Chuen")
        ok, msg = campaign.resume(self.review, BEFORE + dt.timedelta(hours=1))
        self.assertTrue(ok, msg)
        self.assertIsNone(campaign.dispatch_block(self.review))

    def test_resume_is_refused_after_the_deadline(self):
        campaign.pause(self.review, BEFORE)
        ok, msg = campaign.resume(self.review, AFTER)
        self.assertFalse(ok)
        self.assertIn("refused", msg)
        self.assertEqual(campaign.dispatch_block(self.review), "paused by Chuen")
        ok, msg = campaign.resume(self.review, AFTER, after_deadline=True)  # explicit, on config.json values
        self.assertTrue(ok, msg)
        self.assertIsNone(campaign.dispatch_block(self.review))
        self.assertEqual(campaign.apply(CFG, self.review, AFTER), CFG)

    def test_stop_ends_the_campaign_and_blocks_dispatch(self):
        campaign.stop(self.review, BEFORE)
        self.assertEqual(campaign.dispatch_block(self.review), "campaign ended")
        self.assertEqual(campaign.apply(CFG, self.review, BEFORE), CFG)  # overrides off at once
        ok, msg = campaign.resume(self.review, BEFORE + dt.timedelta(hours=1))
        self.assertTrue(ok, msg)
        self.assertIn("stays ended", msg)  # restart_after_stop: false
        self.assertIsNone(campaign.dispatch_block(self.review))
        self.assertEqual(campaign.apply(CFG, self.review, BEFORE), CFG)

    def test_restart_after_stop_true_brings_the_overrides_back_on_resume(self):
        (self.review / "campaign.json").write_text(json.dumps(sprint(restart_after_stop=True)))
        campaign.stop(self.review, BEFORE)
        campaign.resume(self.review, BEFORE + dt.timedelta(hours=1))
        self.assertEqual(campaign.apply(CFG, self.review, BEFORE)["daily_spend_cap_usd"], 400.0)

    def test_disable_schedule_holds_until_resume(self):
        campaign.disable_schedule(self.review, BEFORE)
        self.assertEqual(campaign.dispatch_block(self.review), "scheduled dispatch disabled by Chuen")
        campaign.resume(self.review, BEFORE)
        self.assertIsNone(campaign.dispatch_block(self.review))

    def test_no_campaign_resume_is_always_allowed(self):
        (self.review / "campaign.json").unlink()
        campaign.pause(self.review, AFTER)
        self.assertTrue(campaign.resume(self.review, AFTER)[0])


def build_campaign_repo(repo):
    """The repo every RunnerCampaignTest starts from (built once per class, copied per test)."""
    g = lambda *a: subprocess.run(["git", *a], cwd=repo, check=True, capture_output=True)
    g("init", "-q", "-b", "main")
    g("config", "user.name", "t"); g("config", "user.email", "t@t")
    (repo / ".gitignore").write_text(".review/*\n.venv\n")
    (repo / "orchestra").mkdir()
    shutil.copy(HERE / "review_prompt.md", repo / "orchestra" / "review_prompt.md")
    g("add", "."); g("commit", "-qm", "init")
    (repo / ".review").mkdir()
    (repo / ".review" / "lanes.json").write_text(json.dumps({"fake": [sys.executable, "-c", TR.FAKE]}))


class RunnerCampaignTest(unittest.TestCase):
    """The runner honours the controls: a throwaway git repo and the fake lane from test_runner."""

    def setUp(self):
        testing_git.hermetic_git(self)  # first: no inherited GIT_* reaches a real repo
        self.tmp = Path(tempfile.mkdtemp())
        self.repo = testing_git.from_template(self, self.tmp / "repo", build_campaign_repo)
        self.saved_env = {k: os.environ.get(k) for k in ("ORCHESTRA_REPO", "ORCHESTRA_BACKOFF_MIN",
                                                          "ORCHESTRA_DAILY_SPEND_CAP_USD", "ORCHESTRA_TIMEOUT_S",
                                                          "ORCHESTRA_POWER", *TR.FAKE_ENV)}
        os.environ["ORCHESTRA_REPO"] = str(self.repo)
        os.environ["ORCHESTRA_BACKOFF_MIN"] = "0"
        os.environ.pop("ORCHESTRA_DAILY_SPEND_CAP_USD", None)
        os.environ["ORCHESTRA_TIMEOUT_S"] = json.dumps({"light": 10, "heavy": 10})
        os.environ["ORCHESTRA_POWER"] = "ac"  # a tick on battery dispatches nothing; never depend on the plug
        for k in TR.FAKE_ENV:
            os.environ.pop(k, None)
        import runner
        self.R = importlib.reload(runner)
        self.real_utcnow = campaign.utcnow

    def tearDown(self):
        campaign.utcnow = self.real_utcnow
        for k, v in self.saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        for wt in (self.R.WORKTREES.glob("*") if self.R.WORKTREES.exists() else []):
            self.R.unlink_link(wt / ".venv")
        # No `git worktree prune`: the worktrees (R.WORKTREES) and the repo both live in self.tmp.
        shutil.rmtree(self.tmp, ignore_errors=True)

    def add(self, slug, extra=""):
        p = self.R.QUEUE / f"{slug}.md"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(TR.TASK.format(title=slug, queue="auto", priority="normal", kind="work",
                                    written=dt.datetime.now().strftime("%Y-%m-%dT%H:%M"),
                                    gate=TR.GATE_OK, extra=extra))
        return p

    def why(self, slug):
        t = next(t for t in self.R.load_queue() if t.slug == slug)
        return self.R.why_not_runnable(t, self.R.load_state())

    def test_runner_config_follows_the_fake_clock(self):
        (self.R.REVIEW / "campaign.json").write_text(json.dumps(sprint()))
        self.assertEqual(self.R.load_config(now_utc=BEFORE)["lane_slots"]["claude"], 3)
        self.assertEqual(self.R.load_config(now_utc=BEFORE)["daily_spend_cap_usd"], 400.0)
        self.assertEqual(self.R.load_config(now_utc=AFTER)["lane_slots"]["claude"], 1)
        self.assertEqual(self.R.load_config(now_utc=AFTER)["daily_spend_cap_usd"], BASE_CAP)
        # and a tick re-reads it: the cap in force follows the clock with no config edit
        campaign.utcnow = lambda: BEFORE
        self.R.tick()
        self.assertEqual(self.R.C["daily_spend_cap_usd"], 400.0)
        campaign.utcnow = lambda: AFTER
        self.R.tick()
        self.assertEqual(self.R.C["daily_spend_cap_usd"], BASE_CAP)

    def test_malformed_campaign_never_crashes_a_tick(self):
        (self.R.REVIEW / "campaign.json").write_text("{half a file")
        self.add("m")
        self.assertEqual(self.R.tick(), "PASS")
        self.assertEqual(self.R.C["daily_spend_cap_usd"], BASE_CAP)
        self.assertIn("campaign.json ignored", self.R.LOG_FILE.read_text(encoding="utf-8"))

    def test_pause_blocks_dispatch_but_not_a_running_task(self):
        self.add("running", extra=" 1")
        os.environ["FAKE_SLEEP"] = "2"
        os.environ["FAKE_COMMIT"] = "1"
        out = {}
        th = threading.Thread(target=lambda: out.setdefault("r", self.R.tick()))
        th.start()
        # Bounds are for a loaded machine: on the full suite this tick has outlived a 30 s join
        # (master-health 21 Dec 2026), and teardown then deleted the repo under the live thread.
        deadline = time.monotonic() + 120
        started = False
        while not started and th.is_alive() and time.monotonic() < deadline:
            try:  # wait until the lane has started (its pid is in the lock)
                started = "lane_pid" in json.loads(self.R.LOCK_FILE.read_text())
            except (OSError, ValueError):
                pass
            time.sleep(0.1)
        self.assertTrue(started, "the lane never started, so the pause would not test a running task")
        campaign.pause(self.R.REVIEW)
        th.join(300)
        self.assertFalse(th.is_alive(), "the running task's tick never finished")
        self.assertEqual(out.get("r"), "PASS")  # the running task finished and merged
        self.assertTrue((self.repo / "done.txt").exists())
        os.environ.pop("FAKE_SLEEP")
        self.add("next", extra=" 2")
        self.assertEqual(self.why("next"), "paused by Chuen")
        self.assertEqual(self.R.tick(), "idle")
        self.assertTrue((self.R.QUEUE / "next.md").exists())
        # nothing the runner does undoes a manual pause: more ticks, a fresh process, a reload
        importlib.reload(self.R)
        self.R.tick()
        self.assertEqual(self.why("next"), "paused by Chuen")
        campaign.resume(self.R.REVIEW)
        self.assertIsNone(self.why("next"))

    def test_stop_reason_is_campaign_ended(self):
        (self.R.REVIEW / "campaign.json").write_text(json.dumps(sprint()))
        self.add("s")
        campaign.stop(self.R.REVIEW, BEFORE)
        self.assertEqual(self.why("s"), "campaign ended")

    def test_emergency_stop_kills_only_the_owned_tree_and_parks_as_cancelled(self):
        self.add("busy")
        self.add("queued", extra=" 2")
        subprocess.run(["git", "branch", "review/busy"], cwd=self.repo, check=True, capture_output=True)
        (self.R.REVIEW / "runner.fake.lock").write_text(json.dumps(
            {"pid": 4101, "created": 11, "lane_pid": 4102, "lane_created": 22, "lane_job": "orchestra-lane-4101-1",
             "task": "busy", "since": "2026-11-02T20:05:00"}))
        alive = {(4101, 11), (4102, 22), (9999, 33)}  # 9999: an unrelated claude/python/ollama process
        killed, asked = [], []
        real_alive, real_kill = campaign.proc_alive, campaign.kill_tree_pid
        campaign.proc_alive = lambda pid, created=None: (asked.append((pid, created)), (pid, created) in alive)[1]
        campaign.kill_tree_pid = killed.append
        try:
            lines = campaign.emergency_stop(self.R, BEFORE)
        finally:
            campaign.proc_alive, campaign.kill_tree_pid = real_alive, real_kill
        self.assertEqual(killed, [4102, 4101])  # lane tree, then the tick waiting on it; nothing else
        self.assertEqual(asked, [(4101, 11), (4102, 22)], "each pid is checked with the lock's creation time")
        self.assertFalse((self.R.REVIEW / "runner.fake.lock").exists())
        self.assertFalse((self.R.QUEUE / "busy.md").exists())
        why = (self.R.PARKED / "busy.why.txt").read_text(encoding="utf-8")
        self.assertIn("cancelled by Chuen", why)
        self.assertIn("review/busy", why)
        branches = subprocess.run(["git", "branch", "--list", "review/busy"], cwd=self.repo,
                                  capture_output=True, text=True).stdout
        self.assertIn("review/busy", branches)  # branch kept
        self.assertTrue((self.R.QUEUE / "queued.md").exists())  # tasks not running are untouched
        self.assertEqual(self.R.load_state()["tasks"]["busy"]["last_result"], "CANCELLED")
        self.assertEqual(campaign.dispatch_block(self.R.REVIEW), "campaign ended")
        self.assertTrue(any("parked busy" in l for l in lines))

    def test_emergency_stop_leaves_a_lane_pid_alone_when_its_runner_is_gone(self):
        self.add("orphan")
        (self.R.REVIEW / "runner.fake.lock").write_text(json.dumps(
            {"pid": 4201, "lane_pid": 4202, "task": "orphan"}))
        killed = []
        real_alive, real_kill = campaign.proc_alive, campaign.kill_tree_pid
        campaign.proc_alive = lambda pid, created=None: pid == 4202  # runner dead; 4202 may now be anyone's
        campaign.kill_tree_pid = killed.append
        try:
            campaign.emergency_stop(self.R, BEFORE)
        finally:
            campaign.proc_alive, campaign.kill_tree_pid = real_alive, real_kill
        self.assertEqual(killed, [])
        self.assertTrue((self.R.PARKED / "orphan.why.txt").exists())

    def test_emergency_stop_spares_a_reused_pid(self):
        """The tick's pid is alive but with another creation time: it is not the runner any more."""
        self.add("reused")
        (self.R.REVIEW / "runner.fake.lock").write_text(json.dumps(
            {"pid": 4301, "created": 11, "lane_pid": 4302, "lane_created": 22, "task": "reused"}))
        killed = []
        real_alive, real_kill = campaign.proc_alive, campaign.kill_tree_pid
        # pid 4301 exists, but was created at 99, not the 11 the lock recorded
        campaign.proc_alive = lambda pid, created=None: (pid, created) in {(4301, 99), (4302, 22)}
        campaign.kill_tree_pid = killed.append
        try:
            campaign.emergency_stop(self.R, BEFORE)
        finally:
            campaign.proc_alive, campaign.kill_tree_pid = real_alive, real_kill
        self.assertEqual(killed, [])

    def test_proc_alive_is_the_runners_creation_time_rule(self):
        """Not mocked: campaign.proc_alive must delegate to runner._alive, with the
        same pid-reuse semantics."""
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(lambda: (child.kill(), child.wait()))
        created = self.R.proc_created(child.pid)
        self.assertTrue(created, "own child's creation time must be readable")
        self.assertTrue(campaign.proc_alive(child.pid, created))
        self.assertTrue(campaign.proc_alive(child.pid, None), "a lock written before creation times: pid alone")
        self.assertFalse(campaign.proc_alive(child.pid, created + 1), "a reused pid is not the old worker")
        dead = subprocess.Popen([sys.executable, "-c", "pass"])
        dead.wait()
        self.assertFalse(campaign.proc_alive(dead.pid, 1))

    def cli(self, *args):
        env = {**os.environ, "ORCHESTRA_REPO": str(self.repo)}
        return subprocess.run([sys.executable, str(HERE / "campaign.py"), *args], capture_output=True,
                              text=True, env=env, timeout=120)

    def test_cli_status_pause_resume_and_the_deadline(self):
        r = self.cli("status")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Campaign: none", r.stdout)
        self.assertIn("Dispatch: on", r.stdout)
        r = self.cli("pause")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(campaign.load_control(self.R.REVIEW)["paused"])
        self.assertIn("campaign.py pause", self.R.LOG_FILE.read_text(encoding="utf-8"))
        self.assertIn("paused by Chuen", (self.R.REVIEW / "STATE_NOW.md").read_text(encoding="utf-8"))
        self.assertIn("paused by Chuen", self.cli("status").stdout)
        # a campaign whose deadline has passed: resume is refused (exit 2) unless explicit
        (self.R.REVIEW / "campaign.json").write_text(json.dumps(sprint(
            started_at="2020-01-01T00:00:00Z", stop_at="2020-01-02T00:00:00Z")))
        r = self.cli("resume")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("refused", r.stdout)
        self.assertTrue(campaign.load_control(self.R.REVIEW)["paused"], "still paused")
        r = self.cli("resume", "--after-deadline")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("paused", campaign.load_control(self.R.REVIEW))
        r = self.cli("status")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("-- ended", r.stdout)

    def test_lock_records_the_lane_pid(self):
        self.add("p")
        seen = []
        real = self.R.update_lock
        self.R.update_lock = lambda **extra: (seen.append(extra.get("lane_pid")), real(**extra))
        try:
            self.R.tick()
        finally:
            self.R.update_lock = real
        self.assertTrue(any(isinstance(p, int) and p > 0 for p in seen), seen)

    def test_status_command_shows_slots_and_pause(self):
        (self.R.REVIEW / "campaign.json").write_text(json.dumps(sprint()))
        (self.R.REVIEW / "runner.claude.2.lock").write_text(json.dumps({"pid": 1, "task": "t2", "since": "x"}))
        campaign.pause(self.R.REVIEW, BEFORE)
        text = campaign.status_text(self.R, BEFORE)
        self.assertIn("sprint (test) -- active", text)
        self.assertIn("1 d 22 h left", text)
        self.assertIn("claude 3: free", text)
        self.assertIn("claude 2: t2 since x", text)
        self.assertIn("paused by Chuen", text)


NIGHTLY = {"name": "nightly", "days": ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"], "from": "20:00",
           "until": "09:00", "timezone": "Europe/London",
           "overrides": {"daily_spend_cap_usd": 60, "lane_slots": {"claude": 2}}}
SCFG = {**CFG, "standing_campaigns": [NIGHTLY]}
NIGHT = dt.datetime(2026, 11, 15, 22, 0, tzinfo=UTC)   # Sun 22:00 GMT
NOON = dt.datetime(2026, 11, 16, 12, 0, tzinfo=UTC)    # Mon 12:00 GMT
IN_FORCE = {**SCFG, "daily_spend_cap_usd": 60.0, "lane_slots": {"claude": 2, "codex": 1}}


class StandingRuleTest(unittest.TestCase):
    """config.json standing_campaigns: the nightly allowance without a hand-written campaign.json."""

    def setUp(self):
        self.review = Path(tempfile.mkdtemp())
        self.logged = []

    def tearDown(self):
        shutil.rmtree(self.review, ignore_errors=True)

    def eff(self, now, cfg=SCFG):
        return campaign.apply(cfg, self.review, now, self.logged.append)

    def test_shipped_default_is_the_nightly_allowance(self):
        for name in ("config.json", "config_defaults.json"):
            rules = json.loads((HERE / name).read_text(encoding="utf-8"))["standing_campaigns"]
            self.assertEqual({**rules[0], "overrides": None}, {**NIGHTLY, "overrides": None}, name)  # window shape; amounts are Chuen's to change
            self.assertEqual([r["name"] for r in rules], ["nightly", "daytime"], name)
            self.assertEqual((rules[1]["from"], rules[1]["until"]), (NIGHTLY["until"], NIGHTLY["from"]), name)  # together: all day
            for r in rules:
                self.assertEqual(campaign.validate_standing(r), [])
                self.assertLessEqual(set(r["overrides"]), campaign.OVERRIDE_KEYS)

    def test_inside_the_window_the_overrides_are_in_force(self):
        self.assertEqual(self.eff(NIGHT), IN_FORCE)
        self.assertEqual(self.eff(dt.datetime(2026, 11, 15, 20, 0, tzinfo=UTC)), IN_FORCE)  # from is inclusive
        self.assertEqual(self.eff(dt.datetime(2026, 11, 16, 8, 59, 59, tzinfo=UTC)), IN_FORCE)  # past midnight
        self.assertEqual(self.logged, [])

    def test_outside_the_window_config_values_apply(self):
        for t in (NOON, dt.datetime(2026, 11, 16, 9, 0, tzinfo=UTC), dt.datetime(2026, 11, 15, 19, 59, 59, tzinfo=UTC)):
            self.assertEqual(self.eff(t), SCFG, t)
        self.assertEqual(campaign.apply(SCFG, self.review, NIGHT, standing=False), SCFG)  # a test's temp repo

    def test_days_are_the_day_a_window_starts(self):
        fri = {**NIGHTLY, "days": ["Fri"]}
        cfg = {**CFG, "standing_campaigns": [fri]}
        self.assertEqual(self.eff(dt.datetime(2026, 11, 13, 21, 0, tzinfo=UTC), cfg)["daily_spend_cap_usd"], 60.0)
        self.assertEqual(self.eff(dt.datetime(2026, 11, 14, 1, 0, tzinfo=UTC), cfg)["daily_spend_cap_usd"], 60.0)  # Sat early
        self.assertEqual(self.eff(dt.datetime(2026, 11, 14, 21, 0, tzinfo=UTC), cfg), cfg)  # Sat evening
        day = {**NIGHTLY, "from": "09:00", "until": "17:00"}  # a same-day window
        cfg = {**CFG, "standing_campaigns": [day]}
        self.assertEqual(self.eff(NOON, cfg)["daily_spend_cap_usd"], 60.0)
        self.assertEqual(self.eff(NIGHT, cfg), cfg)

    def test_an_explicit_campaign_wins(self):
        (self.review / "campaign.json").write_text(json.dumps(sprint(
            started_at="2026-11-15T18:00:00Z", stop_at="2026-11-16T06:00:00Z")))
        e = self.eff(NIGHT)
        self.assertEqual(e["daily_spend_cap_usd"], 400.0)
        self.assertEqual(e["lane_slots"], {"claude": 3, "codex": 1})
        self.assertEqual(campaign.in_force([NIGHTLY], self.review, NIGHT)[0], "campaign")
        # once that campaign's stop_at has passed, the standing rule is what's left of the night
        self.assertEqual(self.eff(dt.datetime(2026, 11, 16, 7, 0, tzinfo=UTC)), IN_FORCE)
        # a disabled campaign is not in force either
        (self.review / "campaign.json").write_text(json.dumps(sprint(
            enabled=False, started_at="2026-11-15T18:00:00Z", stop_at="2026-11-16T06:00:00Z")))
        self.assertEqual(self.eff(NIGHT), IN_FORCE)

    def test_pause_wins(self):
        campaign.pause(self.review, NIGHT)
        self.assertEqual(campaign.dispatch_block(self.review), "paused by Chuen")
        campaign.disable_schedule(self.review, NIGHT)
        self.assertEqual(campaign.dispatch_block(self.review), "scheduled dispatch disabled by Chuen")
        campaign.resume(self.review, NIGHT)
        self.assertIsNone(campaign.dispatch_block(self.review))
        self.assertEqual(self.eff(NIGHT), IN_FORCE)  # resume inside the window: the rule is still on

    def test_stop_ends_this_window_only(self):
        msg = campaign.stop(self.review, NIGHT, rules=[NIGHTLY])
        self.assertIn("nightly", msg)
        self.assertEqual(campaign.dispatch_block(self.review), "campaign ended")
        self.assertEqual(self.eff(NIGHT), SCFG)
        ok, _ = campaign.resume(self.review, NIGHT + dt.timedelta(minutes=5))
        self.assertTrue(ok)
        self.assertEqual(self.eff(NIGHT + dt.timedelta(hours=1)), SCFG)  # stays off tonight
        self.assertIn("stopped by Chuen", campaign.in_force([NIGHTLY], self.review, NIGHT)[2])
        self.assertEqual(self.eff(NIGHT + dt.timedelta(days=1)), IN_FORCE)  # back next night

    def test_dst_boundaries_keep_the_wall_clock(self):
        # Spring forward: Sat 27 Mar 2027 20:00 GMT -> Sun 28 Mar 09:00 BST = 08:00 UTC
        self.assertEqual(self.eff(dt.datetime(2027, 3, 27, 20, 0, tzinfo=UTC)), IN_FORCE)
        self.assertEqual(self.eff(dt.datetime(2027, 3, 28, 7, 59, tzinfo=UTC)), IN_FORCE)
        self.assertEqual(self.eff(dt.datetime(2027, 3, 28, 8, 0, tzinfo=UTC)), SCFG)
        self.assertEqual(self.eff(dt.datetime(2027, 3, 28, 19, 0, tzinfo=UTC)), IN_FORCE)  # 20:00 BST
        self.assertEqual(self.eff(dt.datetime(2027, 3, 28, 18, 59, tzinfo=UTC)), SCFG)
        # Fall back: Sat 24 Oct 2026 20:00 BST = 19:00 UTC -> Sun 25 Oct 09:00 GMT = 09:00 UTC
        self.assertEqual(self.eff(dt.datetime(2026, 10, 24, 18, 59, tzinfo=UTC)), SCFG)
        self.assertEqual(self.eff(dt.datetime(2026, 10, 24, 19, 0, tzinfo=UTC)), IN_FORCE)
        self.assertEqual(self.eff(dt.datetime(2026, 10, 25, 8, 30, tzinfo=UTC)), IN_FORCE)
        self.assertEqual(self.eff(dt.datetime(2026, 10, 25, 9, 0, tzinfo=UTC)), SCFG)
        win = campaign.standing_window(NIGHTLY, dt.datetime(2026, 10, 25, 1, 30, tzinfo=UTC))
        self.assertEqual(win[1] - win[0], dt.timedelta(hours=14))  # the long night

    def test_a_bad_rule_is_ignored_whole_and_logged(self):
        bad = [{**NIGHTLY, "overrides": {"timeout_s": 1}},
               {**NIGHTLY, "overrides": {"lane_slots": {"claude": 0}}},
               {**NIGHTLY, "from": "25:00"}, {**NIGHTLY, "days": ["Funday"]},
               {**NIGHTLY, "timezone": "Mars/Olympus"}, {k: v for k, v in NIGHTLY.items() if k != "until"},
               "nightly"]
        for rule in bad:
            self.logged.clear()
            cfg = {**CFG, "standing_campaigns": [rule]}
            self.assertEqual(self.eff(NIGHT, cfg), cfg, rule)
            self.assertTrue(any("ignored" in m for m in self.logged), rule)
        # a bad rule does not hide a good one after it
        self.assertEqual(self.eff(NIGHT, {**SCFG, "standing_campaigns": [bad[0], NIGHTLY]})["daily_spend_cap_usd"], 60.0)

    def test_state_now_line(self):
        line = campaign.campaign_line(self.review, NIGHT, rules=[NIGHTLY])
        self.assertTrue(line.startswith("**Standing:** nightly until Mon 09:00, 11 h 0 min left, Claude ×2, $60/day"), line)
        self.assertIsNone(campaign.campaign_line(self.review, NOON, rules=[NIGHTLY]))
        self.assertIsNone(campaign.campaign_line(self.review, NIGHT))  # no rules given: nothing


class StandingRunnerTest(unittest.TestCase):
    """The runner and `status` with the shipped standing rule (aftercare_on mocked: real repo only)."""

    setUp, tearDown = RunnerCampaignTest.setUp, RunnerCampaignTest.tearDown  # its repo, not its tests

    def test_temp_repo_ignores_the_standing_rule(self):
        self.assertEqual(self.R.load_config(now_utc=NIGHT)["daily_spend_cap_usd"], BASE_CAP)

    def test_real_repo_follows_it_and_status_says_why(self):
        from unittest import mock
        with mock.patch.object(self.R, "aftercare_on", return_value=True):
            self.assertEqual(self.R.load_config(now_utc=NIGHT)["daily_spend_cap_usd"], NIGHT_CAP)
            self.assertEqual(self.R.load_config(now_utc=NOON)["daily_spend_cap_usd"], DAY_CAP)
            text = campaign.status_text(self.R, NIGHT)
            self.assertIn("In force: standing rule -- standing rule nightly: inside its window", text)
            self.assertIn("Standing rule nightly:", text)
            self.assertIn("(in force until Mon 16 Nov 09:00 GMT", text)
            self.assertIn(f"Spend cap today: ${NIGHT_CAP:.2f}", text)
            self.assertIn(f"claude {NIGHT_CLAUDE}: free", text)
            self.assertIn("In force: standing rule -- standing rule daytime: inside its window", campaign.status_text(self.R, NOON))
            (self.R.REVIEW / "campaign.json").write_text(json.dumps(sprint(
                started_at="2026-11-15T18:00:00Z", stop_at="2026-11-16T06:00:00Z")))
            text = campaign.status_text(self.R, NIGHT)
            self.assertIn("In force: campaign.json -- .review/campaign.json sprint is in force", text)
            self.assertIn("Spend cap today: $400.00", text)
            (self.R.REVIEW / "campaign.json").unlink()
            campaign.pause(self.R.REVIEW, NIGHT)
            self.assertIn("nothing new starts", campaign.status_text(self.R, NIGHT))


class GuardCampaignTest(unittest.TestCase):
    main = os.path.abspath("/x/GitHub/denisse")
    wt = os.path.abspath("/x/GitHub/denisse-wt/task-1")

    def d(self, tool, **inp):
        return guard.decide({"tool_name": tool, "tool_input": inp, "cwd": self.wt}, self.wt, self.main)

    def test_workers_cannot_touch_the_controls(self):
        for p in (os.path.join(self.wt, ".review", "campaign.json"), os.path.join(self.wt, ".review", "control.json"),
                  ".review/campaign.json", os.path.join(self.main, ".review", "control.json"),
                  os.path.join(self.wt, "orchestra", "campaign_seed.json")):
            self.assertIsNotNone(self.d("Write", file_path=p), p)
            self.assertIsNotNone(self.d("Edit", file_path=p), p)
        for cmd in ("echo {} > .review/campaign.json", "cp x.json .review/control.json",
                    "python -c \"open('.review/campaign.json','w').write('{}')\"",
                    ".venv/Scripts/python.exe orchestra/campaign.py resume",
                    "python orchestra\\campaign.py resume --after-deadline",
                    "python orchestra/campaign.py pause", "python orchestra/campaign.py disable-schedule"):
            self.assertIsNotNone(self.d("Bash", command=cmd), cmd)

    def test_reading_and_status_are_fine(self):
        self.assertIsNone(self.d("Write", file_path=os.path.join(self.wt, "orchestra", "campaign.py")))
        for cmd in ("cat .review/campaign.json", "python orchestra/campaign.py status",
                    ".venv/Scripts/python.exe -m unittest orchestra.test_campaign -v"):
            self.assertIsNone(self.d("Bash", command=cmd), cmd)


if __name__ == "__main__":
    unittest.main(verbosity=2)
