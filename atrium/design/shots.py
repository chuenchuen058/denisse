"""Screenshots of the live Atrium page, one pair per theme, for a before/after look.

    .venv/Scripts/python.exe atrium/design/shots.py http://127.0.0.1:8791/ after

Writes <prefix>-<theme>.png (the whole page) and <prefix>-<theme>-top.png (the first screen) next
to this file, for every theme the page itself lists (/data: board.theme_cycle), chosen the way the
Theme button does it (the page's own storage key). The page is opened with ?once: one fetch, no
stream, nothing animating, so a shot is the settled page. Also prints what the browser's console
said, so a script error shows. Needs Playwright and a browser channel on this laptop (Edge by
default); read-only, it clicks nothing.
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("url")
    ap.add_argument("prefix")
    ap.add_argument("--channel", default="msedge")
    ap.add_argument("--width", type=int, default=1600)
    ap.add_argument("--height", type=int, default=1000)
    ap.add_argument("--wait-ms", type=int, default=15000, help="how long to wait for the first card")
    ap.add_argument("--y", type=int, default=0, help="scroll this far down before the first-screen shot")
    ap.add_argument("--themes", nargs="*", help="only these (default: every theme the page lists)")
    a = ap.parse_args(argv)
    from playwright.sync_api import sync_playwright

    base = a.url.rstrip("/") + "/"
    with urllib.request.urlopen(base + "data", timeout=60) as r:
        board = json.loads(r.read())["board"]
    themes = a.themes or board["theme_cycle"]
    said = []
    with sync_playwright() as p:
        browser = p.chromium.launch(channel=a.channel)
        for theme in themes:
            page = browser.new_page(viewport={"width": a.width, "height": a.height})
            page.on("console", lambda m: said.append(f"{m.type}: {m.text}") if m.type in ("error", "warning") else None)
            page.on("pageerror", lambda e: said.append(f"pageerror: {e}"))
            page.add_init_script(f"try {{ localStorage.setItem({json.dumps(board['theme_storage_key'])}, {json.dumps(theme)}); }} catch (e) {{}}")
            page.goto(base + "?once", wait_until="networkidle")
            try:
                page.wait_for_selector("#grid > .w", timeout=a.wait_ms)
            except Exception:  # noqa: BLE001 -- no card drawn: what the console said is the answer
                said.append(f"pageerror: no card was drawn in the {theme} theme")
                page.close()
                break
            if a.y:  # the "top" shot from further down the page, to look at a lower card closely
                page.evaluate("y => scrollTo(0, y)", a.y)
            page.screenshot(path=str(HERE / f"{a.prefix}-{theme}-top.png"))
            page.screenshot(path=str(HERE / f"{a.prefix}-{theme}.png"), full_page=True)
            page.close()
            print(f"{a.prefix}-{theme}.png", flush=True)
        browser.close()
    for line in dict.fromkeys(said):
        print(line)
    return 1 if any(s.startswith("pageerror") for s in said) else 0


if __name__ == "__main__":
    sys.exit(main())
