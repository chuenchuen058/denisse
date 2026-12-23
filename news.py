"""
Denisse -- CNA (Channel NewsAsia) news headlines, on demand and once a day.

Uses CNA's own public RSS feed -- no API key, no scraping. Verified live
before wiring in: https://www.channelnewsasia.com/api/v1/rss-outbound-feed?_format=xml

Two things live here:
- fetch_headlines(): the on-demand side, used by tools.get_news().
- is_daily_briefing_due() / mark_daily_briefing_done(): a tiny persisted
  once-per-day gate tray.py uses to decide when to proactively summarize
  the day's news, rather than only ever answering when asked.

Run standalone:
    python news.py
"""

import datetime
import os
import urllib.request
import xml.etree.ElementTree as ET

import json_config
import safe_json

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
BRIEFING_STATE_FILE = ""  # set by configure(): news.json briefing_state_file
CONFIG_FILE = os.path.join(BASE_DIR, "news.json")
DEFAULTS_FILE = os.path.join(BASE_DIR, "news.defaults.json")
CONFIG_ENV_VAR = "DENISSE_NEWS_CONFIG"
CONFIG: dict = {}


def configure(path=None) -> dict:
    """The feed, its timeout, the briefing's earliest hour and where its state
    is kept (news.json; Rule 0)."""
    global CONFIG, BRIEFING_STATE_FILE
    CONFIG = json_config.load("news", path or os.environ.get(CONFIG_ENV_VAR) or CONFIG_FILE, DEFAULTS_FILE)
    BRIEFING_STATE_FILE = os.path.normpath(os.path.join(BASE_DIR, CONFIG["briefing_state_file"]))
    return CONFIG


configure()


def fetch_headlines(topic: str = "", count: int = 5) -> list:
    """Fetch the latest CNA headlines, optionally filtered to a topic/
    category (e.g. 'business', 'singapore', 'world') matched against the
    article's title or CNA's own category tag. Returns a list of
    '<title> [<category>]' strings, or raises on a real fetch/parse
    failure -- caller (tools.get_news) turns that into an error string."""
    with urllib.request.urlopen(CONFIG["rss_url"], timeout=CONFIG["fetch_timeout_s"]) as resp:
        xml_data = resp.read()
    root = ET.fromstring(xml_data)

    headlines = []
    for item in root.findall("./channel/item"):
        title = (item.findtext("title") or "").strip()
        category = (item.findtext("category") or "").strip()
        if not title:
            continue
        if topic and topic.lower() not in title.lower() and topic.lower() not in category.lower():
            continue
        if len(headlines) >= count:  # checked before adding: count 0 means none, not one
            break
        headlines.append(f"{title} [{category}]" if category else title)
    return headlines


def _load_briefing_state() -> dict:
    state = safe_json.read_json(BRIEFING_STATE_FILE, {})
    return state if isinstance(state, dict) else {}


def is_daily_briefing_due() -> bool:
    """True once per calendar day, and only from news.json briefing_earliest_hour
    onward -- so tray.py's background loop can poll this cheaply and only
    actually trigger a briefing once, whenever it first becomes true."""
    now = datetime.datetime.now()
    if now.hour < CONFIG["briefing_earliest_hour"]:
        return False
    state = _load_briefing_state()
    return state.get("last_briefing_date") != now.strftime("%Y-%m-%d")


def _save_briefing_state(**changes) -> None:
    # Merge, never overwrite: this file holds the on/off switch as well
    # as the last date, and rewriting it with only the date would silently
    # turn a briefing he switched off back on the next day.
    with safe_json.locked(BRIEFING_STATE_FILE):
        state = _load_briefing_state()
        state.update(changes)
        safe_json.write_json_atomic(BRIEFING_STATE_FILE, state, indent=2)


def mark_daily_briefing_done() -> None:
    _save_briefing_state(last_briefing_date=datetime.datetime.now().strftime("%Y-%m-%d"))


# The unprompted daily briefing can be switched off, and stays off across
# restarts. Turned off 2026-10-28 at Chuen's request ("stop telling me the
# CNA news, I don't need them anymore") -- which he had to say to Denisse
# three times, because she had no way to act on it and the word "news"
# routed her straight to get_news each time. The tray menu's "Daily CNA
# news briefing" item flips this. Asking her for the news still works;
# only the daily unasked one is affected.
def briefing_enabled() -> bool:
    return bool(_load_briefing_state().get("enabled", True))


def set_briefing_enabled(on: bool) -> None:
    _save_briefing_state(enabled=bool(on))


def main() -> None:
    for h in fetch_headlines(count=8):
        print(f"- {h}")


if __name__ == "__main__":
    main()
