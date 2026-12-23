"""Browser protocol fakes: never starts Chrome or contacts a server."""
from contextlib import nullcontext
import asyncio
import copy
import datetime as dt
import io
from pathlib import Path
import sys
import tempfile
import time
import types
import unittest
from unittest.mock import Mock, patch
import xml.etree.ElementTree as ET

from keats import conf
from keats.browser import Chrome, Deadline, save_within, session
from keats.install import main as install, task_xml
from keats.scan import LoginRequired
from keats.__main__ import main


class Clock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now


class FakeDownload:
    """Playwright's sync Download as far as save_within reads it: _impl_obj's coroutines, run by
    _sync on a real event loop, as Playwright's sync API does. stall: the transfer starts (a
    partial file appears) and then never finishes; hang_cancel: cancelling never answers either."""

    def __init__(self, body=b"%PDF-1.4 synthetic", stall=False, hang_cancel=False):
        self.loop = asyncio.new_event_loop()
        self.saved, self.cancelled = [], 0
        outer = self

        class Impl:
            async def save_as(self, path):
                if stall:
                    Path(path).write_bytes(body[:4])  # started: the first bytes are in
                    await asyncio.Event().wait()  # and then nothing more arrives
                Path(path).write_bytes(body)
                outer.saved.append(path)

            async def cancel(self):
                outer.cancelled += 1
                if hang_cancel:
                    await asyncio.Event().wait()

        self._impl_obj = Impl()

    def _sync(self, coro):
        return self.loop.run_until_complete(coro)

    def close(self):
        self.loop.close()


class BrowserTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.config = conf.load()
        self.config["paths"]["profile"] = self.tmp.name
        self.config["browser"]["base_url"] = "https://moodle.invalid/"
        self.page = Mock()
        self.page.url = "https://moodle.invalid/my/"
        self.page.content.return_value = '<a href="/login/logout.php">Log out</a>'
        self.context = Mock(pages=[self.page])
        self.playwright = Mock()
        self.playwright.chromium.launch_persistent_context.return_value = self.context
        api = types.ModuleType("playwright.sync_api")
        api.sync_playwright = lambda: nullcontext(self.playwright)
        self.modules = patch.dict(sys.modules, {"playwright": types.ModuleType("playwright"), "playwright.sync_api": api})
        self.modules.start()
        self.addCleanup(self.modules.stop)

    def test_pull_never_opens_a_window_only_login_does(self):
        # A pull with no saved session stops before Chrome starts; only `keats login` is visible
        # (23 Nov 2026: a first pull opened a sign-in window and waited login_timeout_s, "hung").
        with self.assertRaisesRegex(LoginRequired, "python -m keats login"), session(self.config):
            self.fail("must not yield")
        self.playwright.chromium.launch_persistent_context.assert_not_called()
        for login, headless in [(True, False), (False, True)]:
            with session(self.config, login=login, say=lambda s: None):
                pass
            kwargs = self.playwright.chromium.launch_persistent_context.call_args.kwargs
            self.assertEqual(kwargs["channel"], "chrome")
            self.assertEqual(kwargs["headless"], headless)
        self.assertEqual(self.context.close.call_count, 2)

    PDF = "https://moodle.invalid/pluginfile.php/1/mod_resource/content/1/n.pdf"

    def deadline(self, left):
        """A Deadline with left seconds to go, on a fake clock."""
        clock = Clock()
        self.config["browser"]["budget_s"] = 240
        return Deadline(self.config, clock, clock() - 240 + left)

    def offer(self, download):
        self.addCleanup(download.close)
        self.page.expect_download.return_value = nullcontext(types.SimpleNamespace(value=download))
        return download

    def test_each_request_waits_at_most_what_is_left_of_the_budget(self):
        browser = Chrome(self.context, self.config, self.deadline(1.5))
        self.page.evaluate.return_value = {"url": "https://moodle.invalid/course/view.php?id=1",
                                           "headers": {"content-type": "text/html"}, "html": "x"}
        browser.fetch("https://moodle.invalid/course/view.php?id=1")
        self.assertEqual(self.page.evaluate.call_args.args[1]["timeout"], 1500)
        self.offer(FakeDownload())
        browser.download(self.PDF, Path(self.tmp.name) / "n.pdf")
        self.assertEqual(self.page.expect_download.call_args.kwargs["timeout"], 1500)
        self.assertTrue((Path(self.tmp.name) / "n.pdf").is_file())

    def test_a_transfer_that_starts_then_stalls_stops_at_the_deadline(self):
        # 25 Nov 2026: the download timeout covered only its start; save_as()
        # then waited for the last byte with no limit, so a stalled transfer hung the pull.
        browser = Chrome(self.context, self.config, self.deadline(0.3))
        download = self.offer(FakeDownload(stall=True))
        started = time.monotonic()
        with self.assertRaisesRegex(TimeoutError, "time budget 240s"):
            browser.download(self.PDF, Path(self.tmp.name) / "n.pdf")
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual(download.cancelled, 1)  # the transfer is cancelled, not left running
        self.assertEqual(download.saved, [])
        self.page.content.assert_not_called()  # no login-page read after a stall

    def test_one_downloads_own_limit_covers_its_finish(self):
        self.config["browser"]["download_timeout_ms"] = 300
        browser = Chrome(self.context, self.config, self.deadline(200))
        download = self.offer(FakeDownload(stall=True))
        with self.assertRaisesRegex(TimeoutError, r"did not finish within 0.3s and was cancelled: .*n\.pdf"):
            browser.download(self.PDF, Path(self.tmp.name) / "n.pdf")
        self.assertEqual(download.cancelled, 1)
        # without a pull's deadline (a browser on its own) the download's limit still holds
        browser = Chrome(self.context, self.config)
        download = self.offer(FakeDownload(stall=True))
        with self.assertRaisesRegex(TimeoutError, "was cancelled"):
            browser.download(self.PDF, Path(self.tmp.name) / "m.pdf")
        self.assertEqual(download.cancelled, 1)

    def test_cancelling_is_under_its_own_limit(self):
        self.config["browser"]["cancel_timeout_ms"] = 200
        browser = Chrome(self.context, self.config, self.deadline(0.2))
        download = self.offer(FakeDownload(stall=True, hang_cancel=True))
        started = time.monotonic()
        with self.assertRaisesRegex(TimeoutError, "time budget"):
            browser.download(self.PDF, Path(self.tmp.name) / "n.pdf")
        self.assertEqual(download.cancelled, 1)
        self.assertLess(time.monotonic() - started, 5)

    def test_a_download_past_the_deadline_is_not_started(self):
        browser = Chrome(self.context, self.config, self.deadline(0))
        with self.assertRaisesRegex(TimeoutError, "time budget"):
            browser.download(self.PDF, Path(self.tmp.name) / "n.pdf")
        self.page.expect_download.assert_not_called()

    def test_a_playwright_that_cannot_be_bounded_is_said_not_waited_on(self):
        download = types.SimpleNamespace(save_as=Mock())
        with self.assertRaisesRegex(RuntimeError, "cannot put a time limit"):
            save_within(download, Path(self.tmp.name) / "n.pdf", 5, 1, TimeoutError,
                        self.config["output"]["download_unbounded"])
        download.save_as.assert_not_called()

    def test_chrome_start_and_sign_in_are_under_the_deadline(self):
        # 25 Nov 2026: Chrome's start and the sign-in check came before the budget was enforced.
        (Path(self.tmp.name) / self.config["paths"]["ready"]).touch()
        deadline = self.deadline(1.5)
        with session(self.config, deadline=deadline) as browser:
            self.assertIs(browser.deadline, deadline)
        launch = self.playwright.chromium.launch_persistent_context.call_args.kwargs
        self.assertEqual(launch["timeout"], 1500)
        self.context.set_default_timeout.assert_called_once_with(1500)
        self.assertEqual(self.page.goto.call_args.kwargs["timeout"], 1500)
        # already past it: Chrome is not started at all
        self.playwright.chromium.launch_persistent_context.reset_mock()
        with self.assertRaisesRegex(TimeoutError, "time budget"), session(self.config, deadline=self.deadline(0)):
            self.fail("must not yield")
        self.playwright.chromium.launch_persistent_context.assert_not_called()

    def test_a_redirect_that_never_settles_stops_at_the_deadline(self):
        (Path(self.tmp.name) / self.config["paths"]["ready"]).touch()
        self.config["browser"]["settle_s"] = 10_000
        deadline = self.deadline(2)
        self.page.content.return_value = '<main>redirecting</main>'
        self.page.wait_for_timeout.side_effect = lambda ms: setattr(deadline.clock, "now", deadline.clock.now + ms / 1000)
        with self.assertRaisesRegex(TimeoutError, "time budget"), session(self.config, deadline=deadline):
            self.fail("must not yield")
        self.assertLessEqual(self.page.wait_for_timeout.call_count, 2000 // self.config["browser"]["login_poll_ms"] + 1)
        self.context.close.assert_called_once()

    def test_login_is_not_under_a_pulls_deadline(self):
        with session(self.config, login=True, say=lambda s: None, deadline=self.deadline(0)) as browser:
            self.assertIsNone(browser.deadline)

    def test_unattended_never_opens_login_window(self):
        with self.assertRaises(LoginRequired), session(self.config, unattended=True):
            self.fail("must not yield")
        self.playwright.chromium.launch_persistent_context.assert_not_called()

    def test_expired_session_gives_action_and_closes_context(self):
        (Path(self.tmp.name) / self.config["paths"]["ready"]).touch()
        self.page.url = "https://moodle.invalid/login/index.php"
        self.page.content.return_value = '<input type="password">'
        with self.assertRaisesRegex(LoginRequired, "python -m keats login"), session(self.config):
            self.fail("must not yield")
        self.context.close.assert_called_once()

    def test_login_waits_for_positive_authenticated_marker(self):
        self.page.content.side_effect = ['<main>SSO</main>', '<a href="/login/logout.php">Log out</a>']
        with session(self.config, login=True, say=lambda s: None):
            pass
        self.page.wait_for_timeout.assert_called_once_with(self.config["browser"]["login_poll_ms"])

    def test_snapshot_waits_out_sso_navigation(self):
        (Path(self.tmp.name) / self.config["paths"]["ready"]).touch()
        self.page.is_closed.return_value = False
        self.page.content.side_effect = [RuntimeError("Unable to retrieve content because the page is navigating"),
                                         '<a href="/login/logout.php">Log out</a>']
        with session(self.config):
            pass
        self.page.wait_for_load_state.assert_called_once()

    def test_unattended_redirect_settles_into_signed_in_page(self):
        (Path(self.tmp.name) / self.config["paths"]["ready"]).touch()
        self.page.content.side_effect = ['<main>redirecting</main>', '<main>redirecting</main>',
                                         '<a href="/login/logout.php">Log out</a>']
        with session(self.config):
            pass
        self.assertEqual(self.page.wait_for_timeout.call_count, 2)

    def test_login_follows_sign_in_to_another_tab(self):
        from unittest.mock import Mock as M
        second = M()
        second.is_closed.return_value = False
        second.url = "https://moodle.invalid/my/"
        second.content.return_value = '<a href="/login/logout.php">Log out</a>'
        self.page.content.return_value = '<main>SSO</main>'
        self.page.is_closed.return_value = True
        self.page.wait_for_timeout.side_effect = RuntimeError("Target page, context or browser has been closed")
        self.context.pages = [self.page, second]
        with session(self.config, login=True, say=lambda s: None):
            pass
        second.wait_for_timeout.assert_called()

    def test_fetch_and_download_fake_page(self):
        browser = Chrome(self.context, self.config)
        self.page.evaluate.return_value = {"url": "https://moodle.invalid/course/view.php?id=1",
                                           "headers": {"content-type": "text/html"}, "html": "test"}
        self.assertEqual(browser.fetch("https://moodle.invalid/course/view.php?id=1").html, "test")
        download = self.offer(FakeDownload())
        target = Path(self.tmp.name) / "notes.pdf"
        browser.download("https://moodle.invalid/pluginfile.php/1/mod_resource/content/1/notes.pdf?a=b", target)
        self.assertIn("forcedownload=1", self.page.evaluate.call_args.args[1])
        self.assertEqual(download.saved, [target])

    def test_fetch_cors_expiry_becomes_login_message(self):
        browser = Chrome(self.context, self.config)
        self.page.evaluate.side_effect = RuntimeError("Failed to fetch")
        self.page.url = "https://login.microsoftonline.com/tenant"
        self.page.content.return_value = '<input type="password">'
        with self.assertRaises(LoginRequired):
            browser.fetch("https://moodle.invalid/course/view.php?id=1")

    def test_cli_returns_nonzero_with_one_login_line(self):
        output = io.StringIO()
        with patch("keats.__main__.conf.load", return_value=self.config), \
             patch("keats.__main__.conf.vault", return_value=Path(self.tmp.name)), \
             patch("keats.__main__.run", side_effect=LoginRequired(self.config["output"]["login_required"])), \
             patch("sys.stderr", output):
            self.assertEqual(main(["pull"]), 1)
        self.assertEqual(len(output.getvalue().splitlines()), 1)
        self.assertIn("python -m keats login", output.getvalue())

    def test_schedule_xml_ac_online_daily_and_paths(self):
        self.config["schedule"]["time"] = "04:23"
        repo = Path(self.tmp.name) / "repo with spaces & symbols"
        xml = task_xml(self.config, repo, dt.datetime(2026, 1, 2, 10), "TEST\\user")
        root = ET.fromstring(xml)
        ns = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
        def value(path):
            return root.find(path, ns).text
        self.assertEqual(value("t:Triggers/t:CalendarTrigger/t:StartBoundary"), "2026-01-03T04:23:00")
        self.assertEqual(value("t:Triggers/t:CalendarTrigger/t:ScheduleByDay/t:DaysInterval"), "1")
        for name in ["DisallowStartIfOnBatteries", "StopIfGoingOnBatteries", "RunOnlyIfNetworkAvailable"]:
            self.assertEqual(value("t:Settings/t:" + name), "true")
        self.assertEqual(value("t:Principals/t:Principal/t:LogonType"), "InteractiveToken")
        self.assertEqual(value("t:Actions/t:Exec/t:WorkingDirectory"), str(repo.resolve()))
        self.assertIn("repo with spaces & symbols", value("t:Actions/t:Exec/t:Arguments"))

    def test_task_settings_come_from_config(self):
        self.config["schedule"]["settings"]["DisallowStartIfOnBatteries"] = "false"
        root = ET.fromstring(task_xml(self.config, Path(self.tmp.name), dt.datetime(2026, 1, 2, 10), "TEST\\user"))
        ns = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
        self.assertEqual(root.find("t:Settings/t:DisallowStartIfOnBatteries", ns).text, "false")
        self.assertEqual(root.find("t:Settings/t:ExecutionTimeLimit", ns).text,
                         self.config["schedule"]["execution_limit"])

    def test_installer_preview_does_not_register(self):
        with patch("keats.install.subprocess.run") as run, patch("sys.stdout", io.StringIO()):
            self.assertEqual(install([]), 0)
        run.assert_not_called()

    def test_registration_requires_flag_and_uses_xml_argument(self):
        def register(command, **kwargs):
            self.assertEqual(command[:2], ["schtasks", "/Create"])
            xml = Path(command[command.index("/XML") + 1]).read_text(encoding="utf-16")
            ET.fromstring(xml)
            return types.SimpleNamespace(returncode=0)
        with patch("keats.install.subprocess.run", side_effect=register) as run, patch("sys.stdout", io.StringIO()):
            self.assertEqual(install(["--register"]), 0)
        run.assert_called_once()


if __name__ == "__main__":
    unittest.main()
