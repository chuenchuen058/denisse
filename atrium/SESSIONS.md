# Atrium roadmap sessions

One entry per Claude Code session working through atrium/ROADMAP.md, newest last.

## 2026-11-18 16:50 - Fix what's broken, part 1 - text and encoding (commit c9ad071)
- Finding: the page in a browser was already right (checked the running app with Playwright and screenshots: "Limits & resets", "Live · who's editing what", "Filter…", the ⚠ on Needs a look). Nothing escapes twice: the "&amp;" / "&#x27;" in /data are the one HTML escape inside each card's html string, and the "�" / "??" were /data's UTF-8 bytes decoded as another charset by whatever read it outside the browser.
- Changed: live.py sends /data, /events, the drawer and POST answers as ASCII-only JSON (`wire()`), so no reader can garble them; app.js keeps a card's shown HTML on the element instead of a `data-html` attribute (the DOM held every card twice, the copy escaped again); subprocess text reads in board.py, snapshot.py and chatlog.py now name utf-8 instead of the machine's codepage.
- New test atrium/test_text_encoding.py (10 tests): board rendered with awkward text has no entity shown as text, no U+FFFD, no "??"; served bytes are ASCII and decode the same as utf-8 / cp1252 / latin-1; config and page files are strict UTF-8; every read names its encoding. Whole atrium suite: 244 pass.
- Chuen to check: restart the Atrium app (the running server on port 8777 still has the old code) and reload the page so the new app.js is used. If a heading still looks wrong on screen after that, it is a font or browser matter, not the data: say which card.
- For later sessions: screenshots were taken with the installed Edge, since Playwright's own Chromium is not downloaded on this laptop (part 6's before/after screenshots will need `channel="msedge"` or `playwright install chromium`).
