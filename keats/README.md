# KEATS pull

From the checkout that will remain on the laptop, install the Python dependency
and sign in once:

```powershell
.venv\Scripts\python.exe -m pip install playwright
.venv\Scripts\python.exe -m keats login
.venv\Scripts\python.exe -m keats pull --dry
.venv\Scripts\python.exe -m keats pull
```

Use the visible Chrome window to sign in yourself. No password is typed by the
program, read, or stored by it. Chrome persists its own session in the separate
`%LOCALAPPDATA%/Denisse/keats/chrome` profile. It does not reuse or interfere with
your everyday Chrome profile. No `playwright install` or browser download is
needed: the configured channel uses installed Chrome. Only `login` shows a window.
`pull` always runs headless and never waits for a person: with no saved session,
or an expired one, it exits nonzero at once with `run python -m keats login`
(23 Nov 2026: a pull with no saved session opened a sign-in window nobody saw and
waited ten minutes, so the command looked hung).

One command, bounded: `browser.budget_s` caps the whole pull from its start —
Chrome's launch, the sign-in check, each request, each download from asking for it
to its last byte (`download_timeout_ms` for one), and cancelling a stalled transfer
(`cancel_timeout_ms`). Each wait is at most its own timeout or what is left of the
budget. Each run rewrites `pull.log`
(a line per course, file and note) and `pull-state.json` (running / done / failed /
login) in the profile folder; the Atrium hub's Loop card shows both and has a
Pull KEATS button when `live.board.keats.on` is true in `atrium/config.json`.
Resource pages already resolved are remembered in `resolved.json` for
`scan.cache_days` (folders are always re-read), so a run with nothing new does not
fetch every resource page again.

```powershell
.venv\Scripts\python.exe -m keats pull --dry-run     # what would be filed; writes nothing in the vault
.venv\Scripts\python.exe -m keats pull --week 9      # only vault Week 9 (last_sync unchanged)
```

Week numbers: KEATS section numbers map to the vault's per course id with
`weeks.offsets` (or, to keep course ids private, the manifest's `week_offsets`):
`{"<course id>": [{"from": 6, "add": 1}]}` files KEATS Week 8 as the vault's Week 9.
A shifted week's new note says so in a callout. A new week note copies
`note.inherit` front matter (module_code, module) from the module's latest week
note; files new to a week that already has a note are added as links under its
`## Files` list (nothing else in the note changes). A `.pdf` that does not start
with `%PDF` is not filed. After filing, `scripts/vault_contract.py` runs on the
vault and its error count goes in the log (`contract.fail_on_errors` to fail on it).

The manifest supplies course IDs, module folders and original captured filenames.
Every visible Week section is scanned, including older weeks with late additions
and linked single-section pages. HTML is parsed under the main content region;
theme/setcheck links are excluded. Resource redirects are resolved without
reading binary bodies. Folder resources and direct pluginfile links are supported.
Downloads go through Chrome directly into private staging, then into the vault
using exclusive file creation. Existing files and week notes are never replaced.
Duplicate target names receive a suffix. MATLAB filenames are preserved.

`--dry` (`--dry-run`) resolves names and reports the candidate files and elapsed
time, but writes nothing in the vault: no download, manifest change, week note,
handoff line or commit, and no notification or ingest. Normal pulls append one
handoff line and commit their explicit file list using the existing vault checkpoint
helper; unrelated staged files are preserved. Nothing is pushed. A failed scan
does not advance `last_sync`; successfully downloaded files before a later
download failure are recorded and checkpointed. A concurrent pull using the same
profile is refused by an OS lock. There is no cloud model or Moodle API/token.

Configuration is in `keats/config.json`; `KEATS_CONFIG` selects a complete local
replacement. Vault discovery uses the existing settings helper (`DENISSE_VAULT`
wins). Selectors, week matching, naming rules, note template, excluded file types,
profile location, messages and schedule time are data. Videos are excluded by
default, consistent with the manifest policy. Non-file activities and video links
are not added to existing notes. A deliberately withheld filename can be placed
in `scan.skip_original_names` in the local config. Course details stay in the
private manifest, not in this public repository.

To request background tutor ingestion after a successful pull:

```powershell
.venv\Scripts\python.exe -m keats pull --ingest
```

The worker runs `python -m tutor ingest` in this checkout and writes `ingest.log`
under the profile. `ingest.enabled` enables it for scheduled pulls. `ingest.cards`
and `ingest.anki_sync` are separate opt-ins, both false by default; without them
ingestion never invokes card generation or Anki sync. Background failures appear
in that log; the pull reports launch, not completion, of ingestion.

Preview the daily Windows task; register only when ready:

```powershell
.venv\Scripts\python.exe -m keats.install
.venv\Scripts\python.exe -m keats.install --register
```

It uses the configured time (shipped: 18:00), runs as the logged-in user without
admin rights or a stored password, requires AC power and a network connection,
and suppresses overlapping runs. Run registration from the permanent checkout
after merge, not a disposable worktree. If using `KEATS_CONFIG`, set it persistently
for that user so scheduled processes inherit it. `scheduled.log` under the profile
contains output when `pythonw` has no console. Windows network availability does
not prove KEATS is reachable; HTTP failures are logged and exit nonzero.

Offline verification (no network, real browser, or real vault):

```powershell
.venv\Scripts\python.exe -m unittest discover -s keats -p "test_*.py" -v
.venv\Scripts\python.exe scripts\run_checks.py --fast
.venv\Scripts\python.exe -m keats.test_pull --benchmark
```

The benchmark times a synthetic dry pull only. Real timing depends on Chrome
startup, number of resources, and KEATS latency; each real run prints its own
elapsed time. Live SSO, live Moodle markup, delivery of Windows toasts, and the
registered schedule need a laptop smoke test after the human signs in.

Toasts use the installed PowerShell host's notification identity, discovered at
runtime, with Denisse/KEATS in the displayed text. Delivery failures are reported
in the handoff and exit nonzero; they do not undo files already saved.

Playwright APIs: [persistent Chrome context](https://playwright.dev/python/docs/api/class-browsertype#browser-type-launch-persistent-context),
[download events](https://playwright.dev/python/docs/downloads).
Windows requirement: [registered notification identity](https://learn.microsoft.com/en-us/windows/win32/shell/enable-desktop-toast-with-appusermodelid).
