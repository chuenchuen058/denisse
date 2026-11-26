"""Chrome session adapter. All authentication is performed by the human in Chrome."""
import asyncio
from contextlib import contextmanager
from pathlib import Path
import time
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from . import conf
from .scan import LoginRequired, Response, allowed_url, authenticated, login_page


# Fetch only HTML bodies. A force-download response is cancelled immediately after
# headers, so discovery/dry runs do not stream every already-captured PDF or video.
FETCH = """async ({url, timeout, htmlTypes}) => {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeout);
  try {
    const r = await fetch(url, {credentials: 'include', signal: controller.signal});
    const headers = Object.fromEntries(r.headers.entries());
    if (!r.ok) { if (r.body) await r.body.cancel(); throw new Error(`HTTP ${r.status}`); }
    const type = (headers['content-type'] || '').split(';')[0].toLowerCase();
    let html = '';
    if (htmlTypes.includes(type)) html = await r.text();
    else if (r.body) await r.body.cancel();
    return {url: r.url, headers, html};
  } finally { clearTimeout(timer); }
}"""


class Deadline:
    """A pull's one time limit: browser.budget_s from its start. Chrome's startup, the sign-in check,
    every request, each download's start and finish and its cancelling all wait at most what is
    left; past it, output.budget (25 Nov 2026: save_as() waited for a transfer with no limit)."""

    def __init__(self, config, clock=time.monotonic, started=None):
        self.config, self.clock = config, clock
        self.started = clock() if started is None else started
        self.budget = float(config["browser"]["budget_s"])
        self.end = self.started + self.budget

    def left(self, until=None):
        """Seconds to the deadline, or to until when that comes first."""
        end = self.end if until is None else min(self.end, until)
        return end - self.clock()

    def error(self):
        return TimeoutError(self.config["output"]["budget"].format(
            seconds=self.clock() - self.started, budget=int(self.budget)))

    def check(self):
        if self.left() <= 0:
            raise self.error()

    def ms(self, base):
        """base milliseconds, or what is left when less; past the deadline, output.budget."""
        self.check()
        return max(1, int(min(base, self.left() * 1000)))


def save_within(download, destination, seconds, cancel_s, stalled, unbounded):
    """download.save_as(destination), given at most seconds to finish. Playwright's save_as waits
    for the transfer with no timeout (artifact saveAs, NO_TIMEOUT), so the wait runs on Playwright's
    own event loop under asyncio.wait_for; past it the transfer is cancelled (cancel_s at most) and
    stalled() is raised. A Playwright without that loop cannot be bounded: RuntimeError(unbounded),
    rather than a wait with no end."""
    impl, sync = getattr(download, "_impl_obj", None), getattr(download, "_sync", None)
    if impl is None or not callable(sync):
        raise RuntimeError(unbounded)
    try:
        sync(asyncio.wait_for(impl.save_as(destination), max(seconds, 0.001)))
    except asyncio.TimeoutError:
        try:
            sync(asyncio.wait_for(impl.cancel(), cancel_s))
        except Exception:
            pass  # the browser closes with the session either way
        raise stalled() from None


class Chrome:
    def __init__(self, context, config, deadline=None):
        self.context, self.config = context, config
        self.page = context.pages[0] if context.pages else context.new_page()
        # The pull's Deadline (None: `keats login`, which waits for a person instead).
        self.deadline = deadline

    def _ms(self, base):
        return base if self.deadline is None else self.deadline.ms(base)

    def snapshot(self):
        """The page as it is now. Reading during an SSO redirect fails ('page is navigating');
        wait for the load and read again (browser.snapshot_retries times)."""
        c = self.config["browser"]
        tries = max(1, int(c.get("snapshot_retries", 1)))
        for attempt in range(tries):
            try:
                return Response(self.page.url, {}, self.page.content())
            except Exception:
                if attempt == tries - 1 or self.page.is_closed():
                    raise
                wait = self._ms(c["timeout_ms"])  # past the deadline: output.budget, not swallowed
                try:
                    self.page.wait_for_load_state(c["wait_until"], timeout=wait)
                except Exception:
                    pass
                self.page.wait_for_timeout(self._ms(c["login_poll_ms"]))

    def ensure_login(self, interactive, say=print):
        c = self.config["browser"]
        self.page.goto(urljoin(c["base_url"], c["landing"]), wait_until=c["wait_until"],
                       timeout=self._ms(c["timeout_ms"]))
        page = self.snapshot()
        if authenticated(page, self.config):
            return
        if not interactive:
            # Mid-redirect (neither signed in nor a login form): let a silent SSO land.
            polls = int(c.get("settle_s", 0) * 1000 // max(1, c["login_poll_ms"]))
            while polls > 0 and not login_page(page, self.config):
                self.page.wait_for_timeout(self._ms(c["login_poll_ms"]))
                page = self.snapshot()
                if authenticated(page, self.config):
                    return
                polls -= 1
            raise LoginRequired(self.config["output"]["login_required"])
        say(self.config["output"]["login_wait"])
        deadline = time.monotonic() + c["login_timeout_s"]
        while time.monotonic() < deadline:
            try:
                self.page.wait_for_timeout(c["login_poll_ms"])
                if authenticated(self.snapshot(), self.config):
                    return
            except Exception:
                # Navigation during an SSO redirect can destroy the execution context, and
                # sign-in can close the tab it started in (16 Nov 2026: 'Target page ... has
                # been closed'). Follow the sign-in to whichever tab is still open.
                if self.page.is_closed():
                    if not self._follow_open_tab():
                        break
        raise LoginRequired(self.config["output"]["login_required"])

    def _follow_open_tab(self):
        """Switch to the newest open tab in this browser; False if none is left."""
        try:
            pages = [p for p in self.context.pages if not p.is_closed()]
        except Exception:
            return False
        if not pages:
            return False
        self.page = pages[-1]
        return True

    def fetch(self, url):
        allowed_url(url, self.config)
        try:
            value = self.page.evaluate(FETCH, {"url": url,
                "timeout": self._ms(self.config["browser"]["timeout_ms"]),
                "htmlTypes": self.config["scan"]["html_content_types"]})
        except Exception:
            # A redirect to an SSO host can be blocked by fetch's CORS rules.
            # Navigate to the landing page to distinguish expiry from a network error.
            self.ensure_login(False)
            raise
        response = Response(**value)
        if login_page(response, self.config):
            raise LoginRequired(self.config["output"]["login_required"])
        return response

    def download(self, url, destination):
        c = self.config["browser"]
        parts = urlsplit(allowed_url(url, self.config))
        query = dict(parse_qsl(parts.query, keep_blank_values=True))
        query.update(c["force_download"])
        target = urlunsplit(parts._replace(query=urlencode(query)))
        # download_timeout_ms is one download's limit, from asking for it to its last byte; the
        # pull's Deadline caps it. A transfer that starts and then stalls is cancelled at whichever
        # comes first, not waited on.
        o = self.config["output"]
        clock = self.deadline.clock if self.deadline else time.monotonic
        limit_s = c["download_timeout_ms"] / 1000
        until = clock() + limit_s
        try:
            with self.page.expect_download(timeout=self._ms(c["download_timeout_ms"])) as event:
                self.page.evaluate("url => { window.location.assign(url); }", target)
            download = event.value
        except Exception:
            self._login_or_raise()
            raise
        if self.deadline is not None and self.deadline.end <= until:
            stalled, left = self.deadline.error, self.deadline.left(until)
        else:
            stalled = lambda: TimeoutError(o["download_stalled"].format(seconds=limit_s, url=url))
            left = until - clock()
        try:
            save_within(download, destination, left, c["cancel_timeout_ms"] / 1000, stalled,
                        o["download_unbounded"])
        except TimeoutError:
            raise  # stalled and cancelled: no page to read for a login form
        except Exception:
            self._login_or_raise()
            raise

    def _login_or_raise(self):
        """Inside an except: a download that ended on the sign-in page is an expired session."""
        if login_page(self.snapshot(), self.config):
            raise LoginRequired(self.config["output"]["login_required"])


@contextmanager
def session(config, *, login=False, unattended=False, say=print, deadline=None):
    """Chrome on the KEATS profile, signed in. deadline (a pull's Deadline): Chrome's start and
    the sign-in check are under it too, not only the requests after them."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise RuntimeError(config["output"]["missing_playwright"]) from exc
    profile = conf.profile(config)
    ready = profile / config["paths"]["ready"]
    # Only `keats login` shows Chrome. A pull never opens a window or waits for a person: with no
    # saved session it stops here, before Chrome starts (23 Nov 2026: a pull with no session.ready
    # opened a sign-in window nobody saw and waited login_timeout_s, so the command "hung").
    interactive = bool(login)
    if not interactive and not ready.exists():
        raise LoginRequired(config["output"]["login_required"])
    profile.mkdir(parents=True, exist_ok=True)
    if interactive:
        deadline = None  # `keats login` waits for a person (login_timeout_s), not a pull's budget

    def ms():
        base = config["browser"]["timeout_ms"]
        return base if deadline is None else deadline.ms(base)

    with sync_playwright() as playwright:
        context = playwright.chromium.launch_persistent_context(
            str(profile), channel=config["browser"]["channel"], headless=not interactive,
            accept_downloads=True, timeout=ms())
        try:
            context.set_default_timeout(ms())
            browser = Chrome(context, config, deadline)
            browser.ensure_login(interactive, say)
            ready.touch()
            yield browser
        finally:
            context.close()
