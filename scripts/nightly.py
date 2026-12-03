"""The nightly vault job: check, flag, commit. One entry point.

Seven stages, in this order:

  1. contract   -- runs vault_contract.py, which rewrites Denisse/Vault Health.md
  2. naming     -- names inside every Week N/ folder, against the convention
                   recorded in Atlas/Academic/SEM 1 Modules/.keats-manifest.json
  3. flag       -- one open task per week note still at 'status: files-only',
                   so a missing write-up turns up on the reminder card
  4. propose    -- runs scripts/propose_cases.py, which turns yesterday's live
                   failures into DRAFT eval cases awaiting a human assertion,
                   then instincts.py, which turns corrections that worked
                   into tool-routing instincts (Denisse/Brain/instincts.json)
  4b. chats     -- nightly_chat_import.py: new Claude Code / Codex sessions (and
                   a claude.ai export left in ~/Downloads) become Calendar/Chats
                   notes, committed on their own as "Nightly chat import"
                   then topic_hubs.py rebuilds the Calendar/Topics hubs that
                   link every log by topic (only changed hubs, vault lock)
                   and link_related_logs.py refreshes each log's Related block
  4d. distil    -- vault_distil.py: the local model reads the Calendar logs new
                   since its last good run and adds short, sourced, dated lines
                   to the existing Atlas notes they are about (protection
                   respected, never a new note; report line in the handoff)
  4c. prep      -- next_lecture.py: a Denisse/Drafts prep note per module for
                   the next lecture still at files-only (silent if none)
  5. commit     -- commits ONLY the files this job writes
  6. backup     -- opt-in push to a GitHub repository verified private

What it deliberately does NOT do:

  * fetch from KEATS. Denisse does not sign in to KEATS at all -- the weekly
    pull is a scheduled Claude session driving Chuen's own browser session
    (Dev/Memory/decisions.md, 2026-10-19). Nothing here needs a Moodle token, and
    keats_login.py is not authorised; see the 2026-10-08 entry.
  * move or rename anything. Guessing which week a PDF belongs to, and what
    kind of file it is, is what produced the week-3 mess; this job reports
    names that break the convention and leaves them where they are.
  * write eval/cases.py. Stage 4 proposes; the assertion is a judgement and
    a wrong case is worse than no case.
  * git add -A. Chuen runs parallel sessions against these repos, so the
    commit stages an explicit list and nothing else.

Run it by hand with --dry to skip committing and pushing.
"""
import io
import os
import re
import subprocess
import sys
from datetime import datetime
from vault_git import BackupError, commit_owned, push_private
import nightly_chat_import

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, REPO)
import settings  # noqa: E402
import no_window  # noqa: E402  the night job opens no console window for anything it starts

no_window.install()
from orchestra import gamemode  # noqa: E402

if gamemode.is_on() and "--dry" not in sys.argv:  # Chuen is playing: the vault job waits for tomorrow
    print(f"nightly: skipped ({gamemode.CFG['tick_result']})")
    sys.exit(0)

VAULT = settings.vault()
MODULES = os.path.join(VAULT, "Atlas", "Academic", "SEM 1 Modules")
LOG = os.path.join(REPO, "logs", "nightly.log")
DRY = "--dry" in sys.argv

# Inside a Week N/ folder the path already says the module and the week, so
# the filename only says what the file IS. See 'naming_convention' in the
# manifest; the leading-number variant was tried and rejected on 2026-10-12.
KINDS = ("Lecture", "Exercises", "Tutorial", "Notes", "Walkthrough", "Assignment")
NAME_OK = re.compile(r"^(?:%s)(?: \d+)? - .+" % "|".join(KINDS))
WEEK_DIR = re.compile(r"^Week (\d+)$")

report = []
git_error = False


def say(line):
    print(line)
    report.append(line)


# -- 1. the contract --------------------------------------------------------
say("== contract ==")
contract = subprocess.run(
    [sys.executable, os.path.join(HERE, "vault_contract.py")],
    capture_output=True, text=True, encoding="utf-8", errors="replace",
)
summary = [l for l in contract.stdout.splitlines()
           if l.startswith(("errors", "warnings", "files-only", "unlinked", "95", "report"))
           or re.match(r"^\d+ notes", l)]
for l in summary:
    say("  " + l)
if contract.returncode:
    say("  -> errors above; see Denisse/Vault Health.md")

# -- 2. names inside the week folders --------------------------------------
say("== naming ==")
odd = 0
for module in sorted(os.listdir(MODULES)):
    mpath = os.path.join(MODULES, module)
    if not os.path.isdir(mpath):
        continue
    for sub in sorted(os.listdir(mpath)):
        m = WEEK_DIR.match(sub)
        if not m:
            continue
        week, wpath = m.group(1), os.path.join(mpath, sub)
        # '5CCYB070 Computational Methods (26~27 SY)' -> 'Computational Methods':
        # the code and KEATS's year suffix are both folder-only.
        title = re.sub(r"\s*\([^)]*\)\s*$", "", module.split(" ", 1)[1]).strip()
        expect_note = f"{title} Week {week}.md"
        for fn in sorted(os.listdir(wpath)):
            # .m and .mat come down from KEATS as an exercise's own assets --
            # a script and the data it loads. Their names belong to the
            # exercise (ex1_data.mat is loaded by name), so the convention
            # does not apply and renaming them would break the exercise.
            if (fn == expect_note or fn.startswith(".")
                    or fn.endswith((".m", ".mat"))):
                continue
            if not NAME_OK.match(fn):
                say(f"  off-convention  {module}/{sub}/{fn}")
                odd += 1
        if not os.path.exists(os.path.join(wpath, expect_note)):
            say(f"  no week note    {module}/{sub}/ (expected '{expect_note}')")
            odd += 1
if not odd:
    say("  every week folder matches the convention")

# -- 3. flag the write-ups that haven't happened ----------------------------
say("== flag ==")
sys.path.insert(0, REPO)
import tasks  # noqa: E402  (after sys.path is set)

pending = []
for dirpath, dirnames, filenames in os.walk(MODULES):
    dirnames[:] = [d for d in dirnames if not d.startswith(".")]
    for fn in filenames:
        if not fn.endswith(".md"):
            continue
        with open(os.path.join(dirpath, fn), encoding="utf-8-sig") as f:
            head = f.read(1200)
        # 'scaffolded' (2026-10-22) means the headings and slide numbers are
        # there but the understanding is not, so it still wants a write-up --
        # the flag stays until the status line goes entirely.
        if re.search(r"^status: (files-only|scaffolded)\s*$", head, re.M):
            pending.append(fn[:-3])

open_text = {t["text"].lower() for t in tasks.list_tasks()}
for note in sorted(pending):
    want = f"Write up {note}"
    if want.lower() in open_text:
        say(f"  already flagged  {note}")
    elif DRY:
        say(f"  would flag       {note}")
    else:
        tasks.add_task(want, "", "low")
        say(f"  flagged          {note}")
if not pending:
    say("  no week note is waiting on a write-up")

# -- 4. promote live failures into draft cases ------------------------------
# This closes the loop the roadmap asked for ("every bug found becomes a
# case"): learning.py labels live turns, and until now a human had to read the
# eval report and remember. Drafts only -- the assertion is a judgement, so
# nothing lands in eval/cases.py without being looked at. The output quotes
# his real conversation, so eval/proposed_cases.py is gitignored; the repo is
# public.
say("== propose ==")
# Refresh learned.json first, or the drafts are yesterday's. learning.py only
# reads the stored history; the write goes to gitignored memory/learned.json.
learner = subprocess.run(
    [sys.executable, os.path.join(REPO, "learning.py")], cwd=REPO,
    capture_output=True, text=True, encoding="utf-8", errors="replace",
)
if learner.returncode:
    say("  learning.py exited %d -- drafts may be stale" % learner.returncode)
    say("  " + (learner.stderr.strip().splitlines() or ["no stderr"])[-1])
else:
    for l in learner.stdout.splitlines():
        if "live turns" in l or "distinct failing" in l:
            say("  " + l.lstrip("- ").strip())

proposer = os.path.join(HERE, "propose_cases.py")
if not os.path.exists(proposer):
    say("  propose_cases.py is missing -- skipped")
    drafts = -1
else:
    # --write even on --dry: the file is a gitignored scratch draft, not a
    # change to the vault or to the suite, and seeing it is the point.
    pc = subprocess.run(
        [sys.executable, proposer, "--write"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    m = re.search(r"(\d+) draft case\(s\) need a human decision", pc.stdout)
    drafts = int(m.group(1)) if m else 0
    for l in pc.stdout.splitlines():
        if re.search(r"learned\.json:|already covers|already covered|"
                     r"need a human decision|caught up|wrote |no memory/", l):
            say("  " + l.strip())
    if pc.returncode:
        say(f"  propose_cases.py exited {pc.returncode}")
        say("  " + (pc.stderr.strip().splitlines() or ["no stderr"])[-1])
    elif drafts:
        say("  -> decide each assertion, then move it into eval/cases.py by hand")

# Instincts (instincts.py, 2026-10-20): a correction that worked becomes a
# tool-routing instinct in Denisse/Brain/instincts.json. Unlike the drafts
# above these act on their own -- but only on which tools she is offered,
# never on her prompt -- and they live in the vault, where git can undo one.
inst = subprocess.run(
    [sys.executable, os.path.join(REPO, "instincts.py")] + (["--dry"] if DRY else []), cwd=REPO,
    capture_output=True, text=True, encoding="utf-8", errors="replace",
)
if inst.returncode:
    say("  instincts.py exited %d" % inst.returncode)
    say("  " + (inst.stderr.strip().splitlines() or ["no stderr"])[-1])
else:
    for l in inst.stdout.splitlines()[:6]:
        if "instinct" in l or "->" in l:
            say("  " + l.strip())

# -- 4b. remember every conversation ----------------------------------------
# Claude Code and Codex sessions (skipping any touched in the last 30 minutes,
# capped at 200 notes a night) plus any claude.ai export in ~/Downloads. It
# commits only the notes it wrote and the import state. run() never raises:
# a failure here is logged and the rest of the nightly carries on.
say("== chats ==")
chats = nightly_chat_import.run(VAULT, apply=not DRY, commit=not DRY, say=say)
if chats["commit"] == "failed":
    git_error = True

# -- 4b'. topic hubs ----------------------------------------------------------
# scripts/topic_hubs.py: Calendar/Topics links every chat and session log by
# topic (topics and patterns in topic_hubs.json), so tonight's new logs are
# no orphans in graph view. Under the vault lock; only hubs whose content
# changed are rewritten and committed. Never fatal.
import topic_hubs  # noqa: E402
hubs = topic_hubs.nightly_step(VAULT, say, apply=not DRY, commit=not DRY)
if hubs["commit"] == "failed":
    git_error = True

# -- 4b''. related links ------------------------------------------------------
# scripts/link_related_logs.py: every log under the log folders in
# related_links.json gets its marked "Related" block (the notes it talks
# about, similar logs, and topic:: <name> for the graph colours). Re-running
# only replaces its own block; each write is replace-if-unchanged under the
# vault lock, the old text is backed up first (newest keep_backups kept) and
# only the logs it changed are committed. Never fatal.
import link_related_logs  # noqa: E402
related = link_related_logs.nightly_step(VAULT, say, apply=not DRY, commit=not DRY)
if related["commit"] == "failed":
    git_error = True

# -- 4d. distil the logs into Atlas -----------------------------------------
# scripts/vault_distil.py (Chuen, 3 Dec 2026: the knowledge should grow, not
# the log pile). Settings in vault_distil.json; its own state file, caps per
# night, and commits only the Atlas notes it changed plus the handoff line.
# Never fatal.
import vault_distil  # noqa: E402
distil = vault_distil.nightly_step(VAULT, say, apply=not DRY, commit=not DRY)
if distil["commit"] == "failed":
    git_error = True

# -- 4c. prep for the next lecture ------------------------------------------
# scripts/next_lecture.py: one Denisse/Drafts prep note per module for the
# newest week still at files-only (or dated in the next 3 days), from file
# names and existing notes only. Silent when nothing qualifies; it never
# overwrites a prep note, and a failure here is logged, never fatal.
try:
    import next_lecture
    prep = next_lecture.nightly_step(VAULT, say, apply=not DRY)
except Exception as exc:  # noqa: BLE001 -- the import itself, at worst
    say("== prep ==")
    say(f"  next_lecture unavailable: {type(exc).__name__}: {exc}")
    prep = "failed"

# -- the stage that isn't running -------------------------------------------
say("== keats ==")
say("  not this job's work: the weekly pull is a scheduled Claude session")
say("  driving Chuen's own browser (Dev/Memory/decisions.md, 2026-10-19).")
say("  Nothing here fetches, and no Moodle token is involved.")

# -- 5. commit, narrowly ----------------------------------------------------
say("== commit ==")
MINE = ["Denisse/Vault Health.md", "Denisse/Tasks.md"]
# Learning stores remain local/OneDrive data, not new Git checkpoints.


def git(*args, cwd=VAULT):
    return subprocess.run(("git",) + args, cwd=cwd, capture_output=True,
                          text=True, encoding="utf-8", errors="replace")


staged = [p for p in MINE if os.path.exists(os.path.join(VAULT, p.replace("/", os.sep)))]
dirty = [p for p in staged if git("status", "--short", "--", p).stdout.strip()]
if not dirty:
    say("  nothing of this job's own changed")
elif DRY:
    say(f"  would commit {', '.join(dirty)}")
else:
    msg = ("nightly: vault health" + (" and write-up flags" if pending else "")
           + f"\n\nAutomated by Denisse on {datetime.now():%Y-%m-%d %H:%M}."
             "\nOnly this job's files are committed; parallel staged work is preserved.")
    try:
        sha = commit_owned(VAULT, dirty, msg)
        say("  committed " + sha[:7] if sha else "  no checkpoint needed")
    except BackupError as exc:
        git_error = True
        say(f"  checkpoint failed: {exc}")

# -- 6. back up existing committed history, including earlier failed pushes --
say("== backup ==")
backup = "dry"
if DRY:
    say("  dry run: no network push")
else:
    try:
        backup = push_private(VAULT)
        say("  private GitHub backup pushed" if backup == "pushed" else
            "  disabled: opt in with git config denisse.privateBackup true")
    except BackupError as exc:
        git_error = True
        backup = "failed"
        say(f"  backup failed; local commits retained: {exc}")

# -- a trail ----------------------------------------------------------------
line = (f"{datetime.now():%Y-%m-%d %H:%M}  contract_rc={contract.returncode} "
        f"off_convention={odd} pending_writeups={len(pending)} "
        f"draft_cases={drafts} chats={chats['imported']} "
        f"chat_failures={chats['failed']} topic_hubs={len(hubs['changed'])} related={len(related['changed'])} distil={distil.get('written', 0)} prep={prep} backup={backup}{' DRY' if DRY else ''}")
os.makedirs(os.path.dirname(LOG), exist_ok=True)
with open(LOG, "a", encoding="utf-8") as f:
    f.write(line + "\n")
print("\n" + line)
sys.exit(1 if git_error else 0)
