"""Synthetic Moodle pages and disposable vaults only; safe under run_checks."""
from contextlib import contextmanager
import copy
import datetime as dt
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

import testing_git
from keats import conf, pull
from keats.ingest import commands
from keats.scan import LoginRequired, Resource, Response, discover, filename, resolve

FIXTURES = Path(__file__).with_name("fixtures")


def tree(root):
    """Every file under root with its bytes: a dry run must leave this unchanged."""
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class FakeBrowser:
    def __init__(self, config):
        self.base = config["browser"]["base_url"].rstrip("/")
        self.downloaded = []
        self.fetched = []
        self.fail_download = None
        self.slow = {}  # url fragment -> seconds the fake clock moves (a slow server)
        self.hang = None  # url fragment whose fetch times out
        self.clock = None
        self.body = b"%PDF-1.4 synthetic nonempty file"
        self.pages = {
            "/course/view.php?id=101": (FIXTURES / "course.html").read_text(),
            "/course/view.php?id=101&section=2": '<main id="region-main"><section id="section-2">'
                '<h3 class="sectionname">Week 2</h3><a href="/mod/resource/view.php?id=6">Lecture slides</a>'
                '</section></main>',
            "/mod/resource/view.php?id=1": (FIXTURES / "resource.html").read_text(),
            "/mod/folder/view.php?id=3": '<main role="main">'
                '<a href="/pluginfile.php/8/mod_folder/content/0/Answers.pdf?forcedownload=1">Answers</a>'
                '<a href="/pluginfile.php/8/mod_folder/content/0/solver.m?forcedownload=1">MATLAB</a>'
                '</main>',
        }
        for key, name in [(2, "Questions.docx"), (4, "Video.mp4"), (6, "Slides.pptx")]:
            self.pages[f"/mod/resource/view.php?id={key}"] = Response(
                self.base + f"/pluginfile.php/{key}/mod_resource/content/1/{name}",
                {"content-type": "application/octet-stream"})

    def fetch(self, url):
        self.fetched.append(url)
        for fragment, seconds in self.slow.items():
            if fragment in url and self.clock:
                self.clock.now += seconds
        if self.hang and self.hang in url:
            raise TimeoutError("synthetic request timeout")
        value = self.pages[url.removeprefix(self.base)]
        return value if isinstance(value, Response) else Response(url, {"content-type": "text/html"}, value)

    def download(self, url, destination):
        if self.fail_download and self.fail_download in url:
            raise OSError("synthetic download failure")
        self.downloaded.append(url)
        Path(destination).write_bytes(self.body)

    @contextmanager
    def factory(self, config, **kwargs):
        yield self


class PullTests(unittest.TestCase):
    def setUp(self):
        testing_git.hermetic_git(self)  # first: no inherited GIT_* reaches a real repo
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        # Resolved, as pull.run() resolves the vault: on GitHub's runner TEMP is an 8.3 short name
        # (C:\Users\RUNNER~1), and paths pull.run hands out came back long (CI, 16 Dec 2026).
        self.root = Path(self.tmp.name).resolve()
        self.vault = self.root / "vault"
        self.vault.mkdir()
        self.config = conf.load()
        self.config["paths"]["profile"] = str(self.root / "profile")
        self.config["browser"]["base_url"] = "https://moodle.invalid/"
        self.manifest = self.vault / self.config["paths"]["manifest"]
        self.manifest.parent.mkdir(parents=True)
        self.module = "TEST101 Example Module"
        self.data = {"courses": {"101": self.module}, "captured": [], "last_sync": "2000-01-01", "unknown": "keep"}
        self.save_manifest()
        self.browser = FakeBrowser(self.config)
        self.recorder, self.notifier, self.ingester = Mock(), Mock(), Mock()
        self.checker = Mock(return_value={"errors": 0, "text": "vault contract: 0 errors"})

    def save_manifest(self):
        self.manifest.write_text(json.dumps(self.data), encoding="utf-8")

    def run_pull(self, **kwargs):
        return pull.run(self.config, self.vault, browser_factory=self.browser.factory,
                        recorder=self.recorder, notifier=self.notifier, ingester=self.ingester,
                        checker=self.checker, say=lambda text: None, **kwargs)

    def test_full_pull_repeat_and_names(self):
        result = self.run_pull(ingest=True)
        self.assertEqual(result["count"], 5)
        week = self.manifest.parent / self.module / "Week 1"
        for name in ["Lecture - Notes.pdf", "Tutorial - Questions.docx", "Tutorial - Solutions (official).pdf", "solver.m"]:
            self.assertTrue((week / name).is_file(), name)
        note = week / "Example Module Week 1.md"
        text = note.read_text(encoding="utf-8")
        self.assertIn("status: files-only", text)
        self.assertIn("[[Atlas/Academic/SEM 1 Modules/TEST101 Example Module/Week 1/Lecture - Notes.pdf|", text)
        self.assertIn("[[Example Module notes|", text)
        data = json.loads(self.manifest.read_text())
        self.assertIn("lecture source.pdf", data["captured"])
        self.assertNotIn("Lecture - Notes.pdf", data["captured"])
        self.assertNotIn("Video.mp4", data["captured"])
        self.assertEqual(data["unknown"], "keep")
        self.assertEqual(data["last_sync"], dt.date.today().isoformat())
        self.notifier.assert_called_once_with(5, self.config)
        self.ingester.assert_called_once()
        note.write_text("human-owned text", encoding="utf-8")
        self.assertEqual(self.run_pull()["count"], 0)
        self.assertEqual(len(self.browser.downloaded), 5)
        self.assertEqual(note.read_text(), "human-owned text")

    def test_dry_run_writes_nothing_in_the_vault(self):
        before = tree(self.vault)
        result = self.run_pull(dry=True, ingest=True)
        self.assertEqual(result["count"], 5)
        self.assertEqual(self.browser.downloaded, [])
        self.assertEqual(tree(self.vault), before)
        self.recorder.assert_not_called()
        self.checker.assert_not_called()
        self.notifier.assert_not_called()
        self.ingester.assert_not_called()

    def test_original_captured_name_skipped(self):
        self.data["captured"] = ["lecture source.pdf", "solver.m"]
        self.save_manifest()
        self.assertEqual(self.run_pull()["count"], 3)
        self.assertFalse(any("lecture%20source" in p for p in self.browser.downloaded))

    def test_collision_and_existing_note_never_overwritten(self):
        week = self.manifest.parent / self.module / "Week 1"
        week.mkdir(parents=True)
        original = week / "Lecture - Notes.pdf"
        original.write_bytes(b"old")
        note = week / "Example Module Week 1.md"
        note.write_text("my notes")
        self.run_pull()
        self.assertEqual(original.read_bytes(), b"old")
        self.assertTrue((week / "Lecture - Notes (2).pdf").exists())
        text = note.read_text()
        self.assertTrue(text.startswith("my notes"))  # added to, never replaced
        self.assertIn("## Files", text)
        self.assertIn("Week 1/Lecture - Notes (2).pdf|", text)

    def test_partial_download_records_success_without_advancing_sync(self):
        self.browser.fail_download = "Questions.docx"
        with self.assertRaisesRegex(OSError, "synthetic"):
            self.run_pull()
        data = json.loads(self.manifest.read_text())
        self.assertEqual(data["captured"], ["lecture source.pdf"])
        self.assertEqual(data["last_sync"], "2000-01-01")
        self.recorder.assert_called_once()
        self.assertIsInstance(self.recorder.call_args.args[6], OSError)
        self.ingester.assert_not_called()

    def test_login_or_unrecognized_course_does_not_claim_success(self):
        for content, exception in [('<input type="password">', LoginRequired),
                                   ('<main id="region-main">Changed layout</main>', ValueError)]:
            with self.subTest(content=content):
                self.browser.pages["/course/view.php?id=101"] = content
                with self.assertRaises(exception):
                    self.run_pull()
                self.assertEqual(json.loads(self.manifest.read_text())["last_sync"], "2000-01-01")
                self.assertEqual(self.browser.downloaded, [])

    def test_configuration_changes_types_names_week_and_note(self):
        self.config["scan"]["take_extensions"] = [".pdf"]
        self.config["scan"]["skip_original_names"] = ["Answers.pdf"]
        self.config["paths"]["week"] = "Teaching {week}"
        self.config["paths"]["note"] = "{module} Teaching {week}.md"
        self.config["naming"]["rules"][3]["stem"] = "Reading"
        self.config["note"]["template"] = "{module} {week}:\n{links}\n"
        self.assertEqual(self.run_pull()["count"], 1)
        self.assertTrue((self.manifest.parent / self.module / "Teaching 1" / "Reading.pdf").exists())

    def test_resource_main_region_embed_and_redirect(self):
        resources = list(discover(self.browser, self.data, self.config))
        self.assertEqual(len(resources), 6)
        self.assertEqual(resources[0].original, "lecture source.pdf")
        self.assertFalse(any("setcheck" in r.url or "outside" in r.url for r in resources))
        self.assertEqual(resources[-1].week, 2)
        self.assertFalse(any("999" in url for url in self.browser.fetched))

    def test_all_embedding_types_and_missing_resource_error(self):
        url = self.browser.base + "/mod/resource/view.php?id=1"
        for tag, attr in [("iframe", "src"), ("embed", "src"), ("object", "data"), ("a", "href")]:
            self.browser.pages["/mod/resource/view.php?id=1"] = (
                f'<main role="main"><{tag} {attr}="/pluginfile.php/1/mod_resource/content/1/notes.pdf"></{tag}></main>')
            self.assertEqual(resolve(self.browser, url, "Notes", self.config)[0][2], "notes.pdf")
        self.browser.pages["/mod/resource/view.php?id=1"] = '<main role="main">Nothing</main>'
        with self.assertRaisesRegex(ValueError, "No content file"):
            resolve(self.browser, url, "Notes", self.config)

    def test_filename_headers_and_traversal(self):
        self.assertEqual(filename("https://moodle.invalid/file", {
            "content-disposition": "attachment; filename*=UTF-8''notes%20%C3%A9.pdf"}), "notes é.pdf")
        for name in ["../escape.pdf", "..\\escape.pdf", ""]:
            with self.subTest(name=name), self.assertRaises(ValueError):
                filename("https://moodle.invalid/", {"content-disposition": f'attachment; filename="{name}"'})

    def test_guard_paths_and_remote_origin(self):
        for path in ["../outside", ".obsidian/workspace.json", ".git/config"]:
            with self.subTest(path=path), self.assertRaises(ValueError):
                conf.inside(self.vault, path, self.config)
        self.data["courses"]["101"] = "../../../../../outside"
        self.save_manifest()
        with self.assertRaises(ValueError):
            self.run_pull()
        self.assertFalse((self.root / "outside").exists())

    def test_guard_names_are_compared_as_windows_opens_them(self):
        # Windows opens ".GIT" and ".git." as .git: the never_write guard must refuse them too.
        for path in [".GIT/config", ".Obsidian/workspace.json", ".git./config"]:
            with self.subTest(path=path), self.assertRaises(ValueError):
                conf.inside(self.vault, path, self.config)

    def test_a_second_pull_is_told_one_is_running(self):
        profile = conf.profile(self.config)
        with pull.exclusive(profile, self.config):
            with self.assertRaises(OSError) as refused, pull.exclusive(profile, self.config):
                self.fail("Lock should refuse concurrent pull")
        self.assertEqual(str(refused.exception), self.config["output"]["busy"])

    def test_a_failed_atomic_write_leaves_no_temporary_file(self):
        before = self.manifest.read_bytes()
        for write, value in [(pull.atomic_json, {"x": object()}), (pull.atomic_text, 5)]:
            with self.subTest(write=write.__name__), self.assertRaises(TypeError):
                write(self.manifest, value)
        self.assertEqual([p.name for p in self.manifest.parent.iterdir()], [self.manifest.name])
        self.assertEqual(self.manifest.read_bytes(), before)

    def test_a_manifest_that_is_not_an_object_is_a_plain_error(self):
        self.manifest.write_text("[]", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Manifest needs"):
            self.run_pull()

    def test_links_added_to_a_crlf_note_keep_its_line_endings(self):
        note = self.root / "note.md"
        note.write_bytes(b"# W\r\n\r\n## Files\r\n\r\n- [[a.pdf|a]]\r\n\r\nMine.\r\n")
        self.assertEqual(pull.add_links(note, [("b.pdf", "- [[b.pdf|b]]")], self.config), 1)
        self.assertEqual(note.read_bytes(),
                         b"# W\r\n\r\n## Files\r\n\r\n- [[a.pdf|a]]\r\n- [[b.pdf|b]]\r\n\r\nMine.\r\n")

    def test_a_cached_resource_from_another_origin_is_resolved_again(self):
        # Before: one such entry in resolved.json failed every pull until it aged out.
        self.run_pull()
        cache = conf.profile(self.config) / self.config["paths"]["resolved"]
        data = json.loads(cache.read_text(encoding="utf-8"))
        page = self.browser.base + "/mod/resource/view.php?id=1"
        data[page]["files"][0][0] = "https://elsewhere.invalid/pluginfile.php/1/mod_resource/content/1/x.pdf"
        cache.write_text(json.dumps(data), encoding="utf-8")
        self.browser.fetched.clear()
        self.assertEqual(self.run_pull()["count"], 0)
        self.assertIn(page, self.browser.fetched)
        again = json.loads(cache.read_text(encoding="utf-8"))
        self.assertTrue(again[page]["files"][0][0].startswith(self.browser.base))

    def test_multiple_instances_lock_releases(self):
        profile = conf.profile(self.config)
        with pull.exclusive(profile, self.config):
            with self.assertRaises(OSError), pull.exclusive(profile, self.config):
                self.fail("Lock should refuse concurrent pull")
        with pull.exclusive(profile, self.config):
            pass

    def test_card_and_anki_opt_ins(self):
        configured = list(commands(self.config, self.vault, ["Example Module"]))
        self.assertEqual(len(configured), 1)
        self.assertEqual(configured[0][1:4], ["-m", "tutor", "ingest"])
        self.config["ingest"].update(cards=True, anki_sync=True)
        self.assertEqual([c[3] for c in commands(self.config, self.vault, ["Example Module"])],
                         ["ingest", "cards", "anki-sync"])

    def test_git_handoff_and_owned_files_preserve_staged_work(self):
        def git(*args):
            return subprocess.run(["git", *args], cwd=self.vault, capture_output=True,
                                  text=True, check=True).stdout.strip()
        git("init")
        git("config", "user.name", "Fixture User")
        git("config", "user.email", "fixture@example.invalid")
        git("add", "--", self.manifest.relative_to(self.vault).as_posix())
        git("commit", "-m", "fixture")
        unrelated = self.vault / "unrelated.txt"
        unrelated.write_text("other session")
        git("add", "--", "unrelated.txt")
        # atrium.context resolves settings at import; point it only at this temp vault.
        with patch.dict("os.environ", {"DENISSE_VAULT": str(self.vault)}):
            pull.run(self.config, self.vault, browser_factory=self.browser.factory, checker=self.checker,
                     notifier=self.notifier, ingester=self.ingester, say=lambda text: None)
            dry = pull.run(self.config, self.vault, dry=True, browser_factory=self.browser.factory,
                           checker=self.checker, notifier=self.notifier, ingester=self.ingester,
                           say=lambda text: None)
        self.assertEqual(dry["count"], 0)
        self.assertEqual(git("diff", "--cached", "--name-only"), "unrelated.txt")
        from atrium import handoff
        text = handoff.path(vault=self.vault).read_text(encoding="utf-8")
        self.assertEqual(text.count("[keats]"), 1)  # the dry run wrote no handoff line
        self.assertNotIn("dry run", text)
        self.assertNotIn("unrelated.txt", git("show", "--format=", "--name-only", "HEAD"))

    def test_commit_failure_is_reported(self):
        self.recorder.side_effect = RuntimeError("commit failed")
        with self.assertRaisesRegex(RuntimeError, "commit failed"):
            self.run_pull()
        self.ingester.assert_not_called()

    def test_notification_failure_is_recorded_and_not_silent(self):
        self.notifier.side_effect = RuntimeError("toast unavailable")
        with self.assertRaisesRegex(RuntimeError, "toast unavailable"):
            self.run_pull()
        self.assertIn("toast unavailable", str(self.recorder.call_args.args[6]))

    def test_notification_command_uses_configured_text_without_shell(self):
        self.config["output"]["toast"] = "New course files: {count}"
        with patch("keats.pull.subprocess.run") as run:
            pull.notify(3, self.config)
        self.assertEqual(run.call_args.args[0][-1], "New course files: 3")
        self.assertTrue(run.call_args.kwargs["check"])
        self.assertNotIn("shell", run.call_args.kwargs)

    def test_ingest_is_detached_with_current_checkout_and_log(self):
        profile = conf.profile(self.config)
        profile.mkdir()
        with patch("keats.pull.subprocess.Popen") as popen:
            pull.start_ingest(self.vault, profile, ["Example Module"], self.config)
        self.assertEqual(popen.call_args.args[0][1:3], ["-m", "keats.ingest"])
        self.assertEqual(popen.call_args.kwargs["cwd"], Path(__file__).resolve().parents[1])
        self.assertEqual(popen.call_args.kwargs["stdin"], subprocess.DEVNULL)


class OneCommandTests(unittest.TestCase):
    """23 Nov 2026: `python -m keats pull` hung and never finished. The one-command path: a time
    budget, a run log and state, week mapping, the vault's names and notes, nothing for a dry run."""
    setUp, save_manifest, run_pull = PullTests.setUp, PullTests.save_manifest, PullTests.run_pull

    def week(self, n):
        return self.manifest.parent / self.module / f"Week {n}"

    def state(self):
        return json.loads((conf.profile(self.config) / self.config["paths"]["state"]).read_text(encoding="utf-8"))

    def log_text(self):
        return (conf.profile(self.config) / self.config["paths"]["log"]).read_text(encoding="utf-8")

    def test_tests_skip_the_real_contract(self):
        # every test here mocks the contract run; this guards that the default is the real one
        self.assertIs(pull.run.__kwdefaults__["checker"], pull.contract)

    def test_force_download_resource_named_from_its_header(self):
        self.browser.pages["/mod/resource/view.php?id=2"] = Response(
            self.browser.base + "/pluginfile.php/2/mod_resource/content/1/x",
            {"content-type": "application/pdf",
             "content-disposition": 'attachment; filename="Problem Sheet 9.pdf"'})
        self.run_pull()
        self.assertTrue((self.week(1) / "Tutorial - Questions.pdf").is_file())
        self.assertIn("Problem Sheet 9.pdf", json.loads(self.manifest.read_text())["captured"])

    def test_expired_login_fails_fast_with_one_message(self):
        @contextmanager
        def expired(config, **kwargs):
            raise LoginRequired(config["output"]["login_required"])
            yield
        before = tree(self.vault)
        with self.assertRaisesRegex(LoginRequired, "python -m keats login"):
            pull.run(self.config, self.vault, browser_factory=expired, recorder=self.recorder,
                     notifier=self.notifier, ingester=self.ingester, checker=self.checker,
                     say=lambda text: None)
        self.assertEqual(self.state()["state"], "login")
        self.assertIn("python -m keats login", self.log_text())
        self.assertEqual(json.loads(self.manifest.read_text())["last_sync"], "2000-01-01")
        self.ingester.assert_not_called()
        self.assertEqual(set(tree(self.vault)) - set(before), set())  # no file filed

    def test_slow_server_stops_at_the_time_budget(self):
        clock = Clock()
        self.browser.clock = clock
        self.browser.slow = {"/mod/": 10}
        self.config["browser"]["budget_s"] = 25
        with self.assertRaisesRegex(TimeoutError, "time budget 25s"):
            self.run_pull(clock=clock)
        self.assertEqual(self.browser.downloaded, [])
        self.assertEqual(json.loads(self.manifest.read_text())["last_sync"], "2000-01-01")
        self.assertIsInstance(self.recorder.call_args.args[6], TimeoutError)
        self.assertEqual(self.state()["state"], "failed")
        self.assertIn("time budget", self.log_text())

    def test_request_timeout_is_a_failed_run_not_a_hang(self):
        self.browser.hang = "folder/view.php"
        with self.assertRaisesRegex(TimeoutError, "synthetic request timeout"):
            self.run_pull()
        self.assertEqual(self.browser.downloaded, [])
        self.assertEqual(self.state()["state"], "failed")

    def test_budget_caps_each_browser_request(self):
        clock, inner = Clock(), Mock(spec=["fetch", "download"])
        self.config["browser"]["budget_s"] = 30
        deadline = pull.Deadline(self.config, clock, clock())
        budget = pull.Budget(inner, deadline)
        self.assertIs(inner.deadline, deadline)  # a browser made without it still gets it
        self.assertEqual(deadline.end, clock() + 30)
        clock.now += 31
        with self.assertRaises(TimeoutError):
            budget.fetch("https://moodle.invalid/x")
        inner.fetch.assert_not_called()

    def test_the_session_starts_under_the_pulls_own_deadline(self):
        # The session gets the pull's Deadline, counted from the pull's start, so time spent
        # starting counts (25 Nov 2026: Chrome's start and the sign-in check came before the budget).
        clock, seen = Clock(), {}
        self.config["browser"]["budget_s"] = 25

        @contextmanager
        def slow_start(config, **kwargs):
            seen.update(kwargs)
            clock.now += 30  # Chrome and the sign-in check took longer than the whole budget
            yield self.browser
        with self.assertRaisesRegex(TimeoutError, "time budget 25s"):
            pull.run(self.config, self.vault, browser_factory=slow_start, recorder=self.recorder,
                     notifier=self.notifier, ingester=self.ingester, checker=self.checker,
                     say=lambda text: None, clock=clock)
        self.assertEqual(seen["deadline"].end, 1000.0 + 25)
        self.assertEqual(self.browser.fetched, [])
        self.assertEqual(self.state()["state"], "failed")

    def test_a_stalled_transfer_keeps_what_was_filed_before_it(self):
        stalled = []

        def download(url, destination):
            if self.browser.downloaded:  # the second file starts, stalls, and is cancelled
                Path(destination).write_bytes(b"%PD")
                stalled.append(Path(destination))
                raise TimeoutError(self.config["output"]["budget"].format(seconds=240, budget=240))
            self.browser.downloaded.append(url)
            Path(destination).write_bytes(self.browser.body)
        self.browser.download = download
        with self.assertRaisesRegex(TimeoutError, "time budget 240s"):
            self.run_pull()
        data = json.loads(self.manifest.read_text())
        self.assertEqual(len(data["captured"]), 1)  # the first file is filed and captured
        self.assertEqual(data["last_sync"], "2000-01-01")
        self.assertFalse(stalled[0].exists())  # the partial file went with the staging folder
        filed = [p for p in tree(self.vault) if not p.endswith((".json", ".md"))]
        self.assertEqual(len(filed), 1)
        self.assertIsInstance(self.recorder.call_args.args[6], TimeoutError)

    def test_week_offset_from_manifest_and_config(self):
        self.data["week_offsets"] = {"101": [{"from": 2, "add": 1}]}
        self.save_manifest()
        self.run_pull()
        self.assertTrue((self.week(1) / "Lecture - Notes.pdf").is_file())
        self.assertFalse(self.week(2).exists())
        self.assertTrue((self.week(3) / "Lecture - Slides.pptx").is_file())
        note = (self.week(3) / "Example Module Week 3.md").read_text(encoding="utf-8")
        self.assertIn("KEATS calls this Week 2; the vault numbers it Week 3", note)
        self.assertNotIn("KEATS calls", (self.week(1) / "Example Module Week 1.md").read_text(encoding="utf-8"))
        from keats.scan import vault_week, week_rules
        self.config["weeks"]["offsets"] = {"101": [{"from": 6, "add": 1}]}
        self.assertEqual(vault_week(8, week_rules("101", {}, self.config)), 9)  # CAB: KEATS 8 is Week 9
        self.assertEqual(vault_week(5, week_rules("101", {}, self.config)), 5)
        self.assertEqual(week_rules("101", self.data, self.config), [{"from": 2, "add": 1}])  # manifest wins
        with self.assertRaises(ValueError):
            week_rules("101", {"week_offsets": {"101": [{"from": "6"}]}}, self.config)

    def test_week_option_files_only_that_week_and_keeps_last_sync(self):
        result = self.run_pull(week=2)
        self.assertEqual(result["count"], 1)
        self.assertTrue((self.week(2) / "Lecture - Slides.pptx").is_file())
        self.assertFalse(self.week(1).exists())
        self.assertEqual(json.loads(self.manifest.read_text())["last_sync"], "2000-01-01")

    def test_notebooks_keep_keats_names_and_nothing_is_overwritten(self):
        self.browser.pages["/mod/resource/view.php?id=2"] = Response(
            self.browser.base + "/pluginfile.php/2/mod_resource/content/1/Tutorial%203%20questions.ipynb",
            {"content-type": "application/octet-stream"})
        self.week(1).mkdir(parents=True)
        (self.week(1) / "Tutorial - Solutions (official).pdf").write_bytes(b"%PDF mine")
        self.run_pull()
        self.assertTrue((self.week(1) / "Tutorial 3 questions.ipynb").is_file())
        self.assertEqual((self.week(1) / "Tutorial - Solutions (official).pdf").read_bytes(), b"%PDF mine")
        self.assertTrue((self.week(1) / "Tutorial - Solutions (official) (2).pdf").is_file())

    def test_a_pdf_that_is_not_a_pdf_is_not_filed(self):
        self.browser.body = b"<!doctype html><title>Sign in</title>"
        with self.assertRaisesRegex(ValueError, "Not a .pdf file"):
            self.run_pull()
        self.assertFalse((self.week(1) / "Lecture - Notes.pdf").exists())
        self.assertEqual(json.loads(self.manifest.read_text())["captured"], [])

    def test_new_week_note_inherits_from_the_latest_week_note(self):
        self.data["captured"] = ["lecture source.pdf", "Questions.docx", "Answers.pdf", "solver.m"]
        self.save_manifest()
        self.week(1).mkdir(parents=True)
        (self.week(1) / "Example Module Week 1.md").write_text(
            "---\nname: x\nmodule_code: TEST101\nmodule: Example Module\nweek: 1\n---\n\n# W1\n", encoding="utf-8")
        self.run_pull()
        text = (self.week(2) / "Example Module Week 2.md").read_text(encoding="utf-8")
        fm = pull.front_matter(text)
        self.assertEqual((fm["module_code"], fm["module"], fm["week"], fm["status"]),
                         ("TEST101", "Example Module", "2", "files-only"))
        self.assertIn("Week 2/Lecture - Slides.pptx|", text)

    def test_later_solutions_are_added_to_the_earlier_week_note(self):
        self.run_pull()
        note = self.week(1) / "Example Module Week 1.md"
        note.write_text(note.read_text(encoding="utf-8") + "\nMy write-up.\n", encoding="utf-8")
        self.browser.pages["/mod/folder/view.php?id=3"] = self.browser.pages["/mod/folder/view.php?id=3"].replace(
            "</main>", '<a href="/pluginfile.php/8/mod_folder/content/0/Solutions%202.pdf">Sol</a></main>')
        self.assertEqual(self.run_pull()["count"], 1)
        text = note.read_text(encoding="utf-8")
        self.assertIn("My write-up.", text)
        files = text.split("## Files", 1)[1].split("> [!todo]", 1)[0]
        self.assertIn("Tutorial - Solutions (official) (2).pdf|", files)  # in the Files list, not the end
        self.assertEqual(text.count("Lecture - Notes.pdf|"), 1)

    def test_nothing_new_reuses_resolved_resources_but_rereads_folders(self):
        self.run_pull()
        self.browser.fetched.clear()
        self.assertEqual(self.run_pull()["count"], 0)
        fetched = [u.removeprefix(self.browser.base) for u in self.browser.fetched]
        self.assertNotIn("/mod/resource/view.php?id=1", fetched)
        self.assertIn("/mod/folder/view.php?id=3", fetched)
        self.config["scan"]["cache_days"] = 0
        self.browser.fetched.clear()
        self.run_pull()
        self.assertIn(self.browser.base + "/mod/resource/view.php?id=1", self.browser.fetched)

    def test_run_log_and_state_for_the_page(self):
        self.run_pull()
        log = self.log_text()
        self.assertIn("TEST101 Example Module: scanning", log)
        self.assertIn("filed Atlas/Academic/SEM 1 Modules/TEST101 Example Module/Week 1/Lecture - Notes.pdf", log)
        self.assertIn("vault contract: 0 errors", log)
        self.assertIn("done: 5 new files", log)
        state = self.state()
        self.assertEqual((state["state"], state["count"]), ("done", 5))
        self.checker.assert_called_once()
        self.run_pull()  # a later run starts its own log
        self.assertNotIn("filed ", self.log_text())

    def test_contract_counts_errors_and_can_fail_the_pull(self):
        done = subprocess.CompletedProcess([], 1, stdout="notes    : 9\nerrors   : 2\n", stderr="")
        with patch("keats.pull.subprocess.run", return_value=done) as run:
            self.assertEqual(pull.contract(self.vault, self.config)["errors"], 2)
        self.assertEqual(run.call_args.kwargs["env"]["DENISSE_VAULT"], str(self.vault))
        self.assertEqual(run.call_args.args[0][1], "scripts/vault_contract.py")
        self.checker.return_value = {"errors": 2, "text": "vault contract: 2 errors"}
        self.run_pull()  # reported, not fatal by default
        self.config["contract"]["fail_on_errors"] = True
        self.data["captured"] = []
        self.save_manifest()
        with self.assertRaisesRegex(RuntimeError, "2 errors"):
            self.run_pull()

    def test_cli_dry_run_and_week(self):
        from keats.__main__ import main
        with patch("keats.__main__.conf.load", return_value=self.config), \
             patch("keats.__main__.conf.vault", return_value=self.vault), \
             patch("keats.__main__.run") as run:
            self.assertEqual(main(["pull", "--dry-run", "--week", "9"]), 0)
        self.assertEqual((run.call_args.kwargs["dry"], run.call_args.kwargs["week"]), (True, 9))


class PendingNoteTests(unittest.TestCase):
    """Owed links are saved with captured, and every later pull retries them without downloading
    again (25 Nov 2026: captured names were saved before the week notes, so a note that failed
    was never retried; its files were already captured)."""
    setUp, save_manifest, run_pull = PullTests.setUp, PullTests.save_manifest, PullTests.run_pull
    week = OneCommandTests.week
    log_text = OneCommandTests.log_text

    def saved(self):
        return json.loads(self.manifest.read_text(encoding="utf-8"))

    def pending(self):
        return {e["path"].rsplit("/", 1)[1] for e in self.saved().get("pending_notes", [])}

    def fail_week(self, *weeks):
        """new_note raising for those vault weeks only (the others still write)."""
        real = pull.new_note

        def flaky(note, module_dir, module, number, *args):
            if number in weeks:
                raise OSError("synthetic note failure")
            return real(note, module_dir, module, number, *args)
        return patch("keats.pull.new_note", flaky)

    def test_failed_note_is_retried_next_pull_without_another_download(self):
        with self.fail_week(1), self.assertRaisesRegex(OSError, "synthetic note failure"):
            self.run_pull()
        self.assertEqual(len(self.browser.downloaded), 5)
        self.assertFalse((self.week(1) / "Example Module Week 1.md").exists())
        self.assertTrue((self.week(2) / "Example Module Week 2.md").is_file())  # the other week written
        self.assertIn("lecture source.pdf", self.saved()["captured"])
        self.assertEqual(self.pending(), {"Lecture - Notes.pdf", "Tutorial - Questions.docx",
                                          "Tutorial - Solutions (official).pdf", "solver.m"})
        self.assertIn("its links are retried next pull", self.log_text())
        self.assertEqual(self.run_pull()["count"], 0)
        self.assertEqual(len(self.browser.downloaded), 5)  # nothing fetched again
        text = (self.week(1) / "Example Module Week 1.md").read_text(encoding="utf-8")
        for name in ["Lecture - Notes.pdf", "Tutorial - Questions.docx", "solver.m"]:
            self.assertEqual(text.count(f"Week 1/{name}|"), 1)
        self.assertNotIn("pending_notes", self.saved())
        self.assertEqual(self.saved()["unknown"], "keep")
        self.assertIn("retrying week-note links for 4 files", self.log_text())
        touched = self.recorder.call_args.args[7]
        self.assertIn(self.week(1) / "Example Module Week 1.md", touched)

    def test_retry_adds_to_a_handwritten_note_and_keeps_its_text(self):
        self.week(1).mkdir(parents=True)
        note = self.week(1) / "Example Module Week 1.md"
        note.write_text("# Mine\n\nMy write-up.\n", encoding="utf-8")
        with patch("keats.pull.add_links", side_effect=RuntimeError("Week note changed")), \
                self.assertRaisesRegex(RuntimeError, "Week note changed"):
            self.run_pull()
        self.assertEqual(note.read_text(encoding="utf-8"), "# Mine\n\nMy write-up.\n")
        self.assertEqual(len(self.pending()), 4)
        self.run_pull()
        text = note.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("# Mine\n\nMy write-up.\n"))
        self.assertIn("Week 1/Lecture - Notes.pdf|", text)
        self.assertEqual(self.pending(), set())
        self.assertEqual((self.week(1) / "Lecture - Notes.pdf").read_bytes(), self.browser.body)

    def test_retry_runs_when_keats_cannot_be_reached(self):
        with self.fail_week(1), self.assertRaises(OSError):
            self.run_pull()
        self.browser.pages["/course/view.php?id=101"] = '<input type="password">'
        with self.assertRaises(LoginRequired):
            self.run_pull()
        self.assertIn("Week 1/solver.m|", (self.week(1) / "Example Module Week 1.md").read_text(encoding="utf-8"))
        self.assertEqual(self.pending(), set())
        self.assertEqual(self.saved()["last_sync"], dt.date.today().isoformat())  # from the first pull

    def test_dry_run_with_links_owed_plans_new_files_and_writes_nothing(self):
        # pins run()'s dry path end to end: owed links are not retried, nothing downloaded or saved
        with self.fail_week(1), self.assertRaises(OSError):
            self.run_pull(week=1)  # week 1 filed with its links owed; week 2 still new in KEATS
        mocks = (self.recorder, self.checker, self.notifier, self.ingester)
        downloads, calls, before = len(self.browser.downloaded), [m.call_count for m in mocks], tree(self.vault)
        self.assertEqual(len(self.pending()), 4)
        result = self.run_pull(dry=True, ingest=True)
        self.assertEqual(result["count"], 1)
        self.assertTrue(result["dry"])
        [planned] = [Path(p) for p in result["files"]]
        self.assertEqual(planned.parent, self.week(2))
        self.assertFalse(planned.exists())
        self.assertEqual(tree(self.vault), before)
        self.assertEqual(len(self.browser.downloaded), downloads)
        self.assertEqual([m.call_count for m in mocks], calls)  # no handoff, contract, toast or ingest
        self.assertEqual(len(self.pending()), 4)
        state = OneCommandTests.state(self)
        self.assertEqual((state["state"], state["dry"], state["count"]), ("done", True, 1))

    def test_a_crash_after_capture_leaves_the_links_owed(self):
        # the process stopping between the capture write and the notes (nothing after it runs)
        with patch("keats.pull.reconcile", side_effect=RuntimeError("synthetic crash")), \
                self.assertRaisesRegex(RuntimeError, "synthetic crash"):
            self.run_pull()
        self.recorder.assert_not_called()
        self.assertFalse((self.week(1) / "Example Module Week 1.md").exists())
        self.assertEqual(len(self.pending()), 5)  # saved with captured, before any note
        self.assertEqual(self.run_pull()["count"], 0)
        self.assertEqual(len(self.browser.downloaded), 5)
        self.assertTrue((self.week(1) / "Example Module Week 1.md").is_file())
        self.assertIn("Week 2/Lecture - Slides.pptx|",
                      (self.week(2) / "Example Module Week 2.md").read_text(encoding="utf-8"))
        self.assertEqual(self.pending(), set())

    def test_lost_clear_write_adds_no_link_twice(self):
        real = pull.atomic_json
        writes = []

        def second_fails(path, data):
            writes.append(path)
            if path == self.manifest and len([p for p in writes if p == self.manifest]) == 2:
                raise OSError("synthetic manifest failure")
            return real(path, data)
        with patch("keats.pull.atomic_json", second_fails), self.assertRaisesRegex(OSError, "manifest failure"):
            self.run_pull()
        self.recorder.assert_called_once()  # the filed files are still recorded
        self.assertEqual(len(self.pending()), 5)
        note = self.week(1) / "Example Module Week 1.md"
        before = note.read_text(encoding="utf-8")
        self.run_pull()
        self.assertEqual(note.read_text(encoding="utf-8"), before)
        self.assertEqual(self.pending(), set())

    def test_moved_file_and_week_option_and_odd_entries(self):
        with self.fail_week(1, 2), self.assertRaises(OSError):
            self.run_pull()
        (self.week(1) / "solver.m").unlink()  # moved away by hand
        self.run_pull(week=2)
        self.assertIn("Week 2/Lecture - Slides.pptx|",
                      (self.week(2) / "Example Module Week 2.md").read_text(encoding="utf-8"))
        self.assertEqual(len(self.pending()), 4)  # week 1 untouched by a week 2 pull
        data = self.saved()
        data["pending_notes"].append({"path": "elsewhere/x.pdf", "module": self.module, "week": 1})
        data["pending_notes"].append("not an entry")
        self.manifest.write_text(json.dumps(data), encoding="utf-8")
        self.run_pull()
        text = (self.week(1) / "Example Module Week 1.md").read_text(encoding="utf-8")
        self.assertNotIn("solver.m", text)
        self.assertIn("Week 1/Lecture - Notes.pdf|", text)
        self.assertIn("solver.m is no longer there", self.log_text())
        self.assertIn("elsewhere/x.pdf is not in its week folder", self.log_text())
        self.assertEqual(self.saved()["pending_notes"], [
            {"path": "elsewhere/x.pdf", "module": self.module, "week": 1}, "not an entry"])

    def test_dry_run_leaves_pending_alone(self):
        with self.fail_week(1), self.assertRaises(OSError):
            self.run_pull()
        before = tree(self.vault)
        self.run_pull(dry=True)
        self.assertEqual(tree(self.vault), before)


def benchmark():
    test = PullTests()
    test.setUp()
    try:
        start = time.perf_counter()
        result = test.run_pull(dry=True)
        print(f"Synthetic dry pull: {time.perf_counter() - start:.4f}s; "
              f"{len(test.browser.fetched)} HTML/metadata requests, {result['count']} candidate files; "
              "no browser/network/real vault; mocked handoff and git")
    finally:
        test.doCleanups()


class NextWeekLinkTests(unittest.TestCase):
    """4 Dec 2026: a new week note linked to a next week not out yet (a broken link the vault contract flags)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.config = conf.load()
        self.module = "TEST101 Example Module"
        self.dir = Path(self.tmp.name) / self.module
        self.now = dt.datetime(2026, 12, 4, 2, 0)

    def note(self, week):
        folder = self.dir / self.config["paths"]["week"].format(week=week)
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{self.module} Week {week}.md"
        pull.new_note(path, self.dir, self.module, week, week, ["- [[a.pdf]]"], self.now, self.config)
        return path

    def test_the_newest_week_has_no_next_link(self):
        text = self.note(10).read_text(encoding="utf-8")
        self.assertIn("Previous week", text)
        self.assertNotIn("Next week", text)

    def test_the_previous_week_gains_its_next_link_once(self):
        nine = self.note(9)
        self.assertNotIn("Next week", nine.read_text(encoding="utf-8"))
        self.note(10)
        nav = [l for l in nine.read_text(encoding="utf-8").split("\n") if "Previous week" in l][0]
        self.assertIn(f"[[{self.module} Week 10|Next week]]", nav)
        pull.link_back(self.dir, self.module, 10, self.config)  # a second pass adds nothing
        self.assertEqual(nine.read_text(encoding="utf-8").count("Next week"), 1)

    def test_a_crlf_previous_note_keeps_its_line_endings(self):
        nine = self.note(9)
        nine.write_bytes(nine.read_bytes().replace(b"\n", b"\r\n"))
        lines = nine.read_bytes().count(b"\r\n")
        self.note(10)
        raw = nine.read_bytes()
        self.assertIn(f"[[{self.module} Week 10|Next week]]\r\n".encode(), raw)
        self.assertEqual((raw.count(b"\r\n"), raw.count(b"\n")), (lines, lines))

    def test_the_nav_line_is_found_by_the_configured_marker(self):
        nine = self.note(9)
        self.config["note"]["nav_marker"] = "|Module hub]]"
        nine.write_text("[[M notes|Module hub]]\n", encoding="utf-8")
        pull.link_back(self.dir, self.module, 10, self.config)
        self.assertIn("|Module hub]] · [[", nine.read_text(encoding="utf-8"))

    def test_a_week_written_after_its_successor_links_forward(self):
        self.note(11)
        text = self.note(10).read_text(encoding="utf-8")
        self.assertIn(f"[[{self.module} Week 11|Next week]]", text)


if __name__ == "__main__":
    if "--benchmark" in sys.argv:
        benchmark()
    else:
        unittest.main()
