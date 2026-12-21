# orchestra — the task runner

Day-to-day operation (schedule, results, safety layers, troubleshooting) is in
`docs/operator_guide.md`; the queue folders in `.review/README.md`; limits in
`config.json`, each with its reason. This file is the reference for every
command and mechanism.

| Command | What it does |
|---|---|
| `python orchestra\runner.py [--dry-run]` | One tick: run the top runnable task (Task Scheduler runs this every 2 min) |
| `python orchestra\new_task.py "title"` | New task file in `.review/queue/` from the template |
| `python orchestra\status.py [--json]` | One screen: running tasks per lane slot, the queue with why each task isn't runnable, parked tasks with their reason, today's results and spend, the last 5 log lines. Reads only |
| `python orchestra\requeue.py <slug> [--note "why"]` | Put a parked task back in the queue |
| `python orchestra\state_now.py` | Regenerate `.review/STATE_NOW.md` (the runner does this after every tick) |
| `python -m orchestra.exams canary [--agent codex]` | Daily health check: one 30-second exam per agent; updates the scores and `<vault>/Dev/Agent-Scores.md` |
| `python -m orchestra.exams run [--agent X] [--category Y] [--include-claude]` | The full exam bank on every available agent (codex, copilot, gemini, `local:<model>`; claude only with `--include-claude`) |
| `python -m orchestra.exams best <category>` | The best working agent for `code-edit`, `debug`, `writing`, `study` or `extract` |
| `python -m orchestra.exams canary --agent don` | The study tutor's own canary (`bank/study-don-1.json`, answered from the fixture vault the exam ships, never the real one). Add `don` to `exams_agents` in `config.json` to put him in the daily run |
| `python orchestra\campaign.py status\|pause\|resume\|stop\|emergency-stop\|disable-schedule` | Campaign deadline and Chuen's dispatch controls; see below |

| `python -m orchestra.local_team produce` | One producer pass on the local model: librarian, scout, planner, admission (Task Scheduler every 30 min with `install_task.ps1 -Producer`) |
| `python -m orchestra.soak --minutes 5 --seed 1` | Soak test: the whole runner against a temp repo with fake lanes, concurrent ticks, kills and power flips; invariants checked at the end (`docs/orchestra_soak.md`) |
| `python -m orchestra.local_team scout\|planner\|librarian\|status` | One role on its own (see "Local team and producer" below) |

Use the venv python (`.venv\Scripts\python.exe`) for all of them.


## Test-suite speed (measured 20 Dec 2026)

The 3-minute goal from the 9 Nov 2026 task (best run then: 255 s, 322 s before it) was **not reached for the full orchestra suite**, and is not a gate. Measured here, 8 modules at a time, via `scripts/run_checks.py`:

| Run | Wall time |
|---|---|
| `run_checks.py --fast` (what every gate runs; skips the 12 slow-marked modules) | 146 s |
| `run_checks.py orchestra/` (52 modules, includes the slow ones) | 167 s |
| `orchestra/test_runner.py` alone (118 tests, real git repos and fake lanes) | 133 s in that run (marker says ~29 s; it grows with load) |

Why: the wall time is set by `test_runner.py`, which builds real git repos and spawns git many times per test; the other slow-marked modules (`test_master_health` ~40 s, `test_conflicts`, `test_crash_recovery`, `test_integration` ~20 s each) run beside it. Getting under 180 s needs fewer git calls per tick in the runner, which is separate work. Slowest `--fast` modules: `tutor/test_don.py` 17 s, `tutor/test_progress.py` 15 s, `scripts/test_safe_json.py` 10 s. One run on one laptop, so treat figures as +/- 20%. Per-test figures (pytest `--durations`) were not taken: pytest is not installed in `.venv`, and the modules are plain scripts.

**Guard.** `run_checks.py` prints the slowest 10 modules each run. `--fast` fails if any module takes longer than `module_ceiling_seconds` (300 s, `scripts/run_checks.json`, override `RUN_CHECKS_MODULE_CEILING_S`); full runs only warn. The guard is per module, not per test.

## Local team and producer

Until now new tasks came only from a Claude chat. The producer keeps the queue
supplied on its own, on the laptop's Ollama model (`local_team_model`, `llama3.1:8b`),
and a deterministic admission layer decides what actually enters the queue.

| Role | Reads | Writes (data only, `.review/local_team/`) | Can't |
|---|---|---|---|
| **scout** (`roles/scout.md`) | the delta since its last *successful* scan: signal lines of `.review/runner.log` (PARKED, FAIL, PARTIAL, broken gate, …), new `parked/*.why.txt`, NOT DONE / ODD bullets of new `archive/*/*.report.md`, failing suites in `.review/checks.json` (`scripts/run_checks.py --report .review/checks.json`). At most 25 items of 300 chars | `candidates/<stamp>.json`: problems, each tied to evidence ids it was given | read files, cite evidence it wasn't given (dropped), call the model when nothing is new |
| **planner** (`roles/planner.md`) | one candidate + its evidence, the gate registry, the test files that exist | `plans/<stamp>.json`: a task packet (title, objective, scope paths, acceptance, gate id + argument, weight); evidence is copied by code, not by the model | write a shell command, pick a gate outside `gates.json`, write the queue |
| **librarian** (`roles/librarian.md`) | one archived report (6000 chars) | `memory/<slug>.json`: ≤3 `FOR MEMORY:` lines with the report path and RESULT | write the vault or file the lines anywhere; credential- or address-looking lines are dropped |

Each role file has a version, its inputs, what it may and may not do, its budget
(one call) and its schema (`roles/<role>.schema.json`, also sent to Ollama as the
output `format`). Every answer is validated; a bad answer is logged and exits 1.

`produce` = librarian on ≤2 unread reports, then — only while the queue holds fewer
than `producer_target_ready` (6) tasks — one scout scan and planner + admission for
the ≤2 best non-low candidates. Nothing new → no model call; it waits for evidence.

**Admission** (`orchestra/admission.py`, no model) owns the queue write. It refuses:
a packet outside the schema or whose text could pass for a header, heading or code
fence; scope paths that aren't plain repo-relative paths, leave the repo, reach the
vault, or touch `.review/`, `.git/`, `.venv/`, `.claude/`, hooks, role prompts or the
policy files (`admission.py`, `gates.json`, `config.json`, `install_task.ps1`); a scope
spanning two areas; a gate not in `orchestra/gates.json` for that area, or whose
argument doesn't match its pattern or name an existing test; evidence whose quote is
no longer in its file (premise); duplicates of queued (incl. running), parked or
archived tasks or of earlier admissions/refusals (same evidence fingerprint, same
normalised goal, or a similar title with overlapping files — rewording doesn't get a
refused task back in); a queue at `producer_queue_cap` (20); more than
`producer_admit_per_hour` (4) in an hour. Every decision is a line in
`.review/local_team/admission.jsonl`; the full packet goes in `packets/<slug>.json`.

Admitted tasks are written as **`Queue: draft`**, with `Source:`, `Area:` and
`Evidence-Fp:` header lines. A Claude chat or check-in promotes one by reading it and
changing the line to `Queue: auto`. **To auto-admit an area** (skip the draft step),
add it to `auto_admit_areas` in `config.json`, e.g. `"auto_admit_areas": ["orchestra"]`
(area names and their gates are in `gates.json`). It starts empty; see
`orchestra/local_team/BASELINE.md` for what the local model's proposals measured.

**Premise re-check before dispatch.** The sidecar `packets/<slug>.json` records a
fingerprint of each evidence file at admission (`evidence_files`: size + sha1 of those
bytes). The runner's `why_not_runnable` refuses a task with a sidecar if any of those
files is gone or its first `size` bytes changed: `premise moved, re-check`. Appending to
a log is not a move. After re-checking the task by hand, delete its sidecar to release it.
Tasks without a sidecar are not affected.

**GPU.** One local inference at a time: each model call takes `.review/gpu.lease` in the
main checkout (worktrees share it) and *skips* if it is held. `eval/run_eval.py` takes the
same lease, waiting up to 5 minutes. A call is also skipped if Ollama is down, the model
isn't installed (it is never pulled), another model is loaded (ours would evict it),
or `nvidia-smi` shows the GPU ≥ `local_team_gpu_busy_pct` busy. `num_ctx` matches
Denisse's 8192 so the loaded model is reused. Skips go to
`.review/local_team/producer.log`; a skipped scan keeps its cursor.

Schedule (not registered automatically):
`powershell -ExecutionPolicy Bypass -File orchestra\install_task.ps1 -Producer`; not on
battery. Tests: `python -m unittest discover -s orchestra/local_team -p "test_*.py"` and
`python -m unittest orchestra.test_admission` (fake Ollama, temp repo).

## Agent exams and the score-based router

`orchestra/exams/` sends small auto-graded exams (`bank/*.json`, graded by
code, never by another model) to each agent and keeps the last 20 results
per agent x category in `.review/exams/scores.json`. An agent whose last 3
results failed, or that hasn't answered in 24 h, is "Not working" and is
never chosen. `claude` is chosen only if no other agent passes.

The scores steer two things, and both fall back to the old fixed rules when
there are no scores or nobody working has passed: the agent hub's
`route_task` / `split_tasks` (`agent_hub/server.mjs`), and the lane
`new_task.py` writes when no `--lane` is given (`exams/lane_for.py`; pass
`--work code-edit` etc. or let it guess from the title).

Run the canary daily so the scores stay fresh (24 h without an answer marks
an agent Not working):
`powershell -ExecutionPolicy Bypass -File orchestra\install_task.ps1 -Canary`
registers it at 07:10 alongside the runner. Tests:
`python -m unittest discover -s orchestra/exams -p "test_*.py"`.

## The study tutor consulted before a lane (`consult.py`, `consult.json`)

Chuen, 5 Nov 2026: "treat Don like a professional opinion on task"; 9 Nov:
every agent goes through Don. Which tasks is the config rule
`consult_applies` (`config.json` and `config_defaults.json`): `all` (the
default) = every task, any lane; `named` = only a task whose header says
`Consult: don` or whose text names `study_brief`, `study_mode`, `tutor` or
`learner` as a file or folder (`consult.json` path_patterns); `off` = none.
`consult_narrow_to` caps that rule without editing it and is shipped as
`named`: `all` then means `named`, so only study tasks reach the tutor (12 Nov
2026, `docs/orchestra_vs_thomas.md`: no model council); `""` = no cap, every
task again.
A consulted task has `python -m tutor consult --json` run on its prompt in the
main checkout before the lane starts (a task about nothing study-related gets
the general question, `question_general`).

Quick, and never silently lost: a busy GPU (`.review/gpu.lease` held by
another job, or nvidia-smi at least `consult_gpu_busy_pct` busy) is waited
for, up to `consult_busy_wait_s`; the full consult then holds the lease and is
capped at `consult_timeout_s` (180 s; it was 420 s, and on 8 Nov two consults
timed out while the local model was busy). The tutor's local call is
schema-constrained JSON (tutor.json `model.structured_output`). Still busy, or
the full consult failed: `python -m tutor consult --notes-only --json`, no
model at all, the matching lines of his notes (`consult_notes_fallback`,
`consult_notes_timeout_s`). The `CONSULT <slug>:` line in `runner.log` says
`path=model`, `path=notes` (and why) or, when neither answered, `could not
answer (...)`; a checkout with no tutor is one `skipped` line.

The opinion (answer, confidence, sources, caveats, who answered, which path)
goes into the worktree as `.review/don.md`; the lane prompt gets a paragraph
naming it ("weigh it as a subject expert's view: advisory, never an override;
say under ODD where you go against it"); the reviewer prompt shows it
(`{{DON}}`, marked advisory, never a reason to block). The switch (`enabled`),
the header, the path patterns, the commands and every line of wording are in
`consult.json`. `ORCHESTRA_CONSULT_FILE` points tests at another copy. Tests:
`python -m unittest orchestra.test_consult` and the `consult` tests in
`orchestra.test_runner`.

## Seeing it run (`visible.py`, `toast.ps1`)

Chuen, 9 Nov 2026: "I want to see Claude Code running". When a lane starts,
the runner opens one console window titled "Orchestra live" running
`watch.py`, unless the one it opened is still running (`.review/live_window.json`
holds its pid and creation time); it is shown without taking the focus, and
never twice. A Windows toast says "Orchestra: <lane> started <title>" and
"Orchestra: <lane> finished: PASS|PARTIAL|... <title>". Switches and wording:
`live_window`, `live_window_title`, `live_window_argv`, `toasts`,
`toast_started`, `toast_finished`, `toast_argv`, `toast_timeout_s` in
`config.json`. One window per run: a lane that gets its own tab (`lane_tabs`,
below) does not also open the live window unless `live_window_with_lane_tab`
is true (12 Nov 2026, `docs/orchestra_vs_thomas.md`); `python
orchestra\watch.py` opens it by hand. A window or toast that fails is one log line, never a stopped
lane. If Task Scheduler runs the runner "whether the user is logged on or not",
it has no desktop and neither can be seen: run it as the logged-on user.

**A tab per lane run** (`lane_tab.py`, `visible.lane_tab`). Each claude, codex
or copilot run also gets its own Windows Terminal tab, "Claude: <task title>",
in one wt window named `orchestra`. The lane itself is unchanged: still
headless `claude -p --output-format stream-json`, so the report file, the
timeout and kill-on-close job, the cost read from the result event, the
worktree, the guard hook and the Don consult work exactly as before. The tab
is only a reader of `<slug>.lane.log` that shows it the way Claude Code does
(assistant text, each tool call with its file or command, Edit/Write diffs,
tool errors, the final result). When the lane exits the runner writes
`<slug>.lane.done`; the tab prints DONE with the lane's RESULT and closes after
`lane_tab_linger_s`. With no DONE (a killed runner) it gives up after the
timeout plus `lane_tab_extra_s`. No `wt.exe`: the same view in a plain console
(`lane_tab_fallback_console`). Interactive `claude` driven through the Stop hook
was the other option; it was not taken because the runner would lose the
exit code, the timeout kill, the result event's cost and the refused-tool
list, and a session can sit waiting for input. Off: `lane_tabs: false`.

## Autopilot: the queue refills itself (`atrium/autopilot.py`)

When the queue has had no runnable `Queue: auto` task (and nothing running) for
`autopilot_empty_ticks` ticks in a row, the laptop is on AC and a lane has
allowance, the runner asks the planner for the next tasks (one tick at a time,
`.review/autopilot.lock`). A queued auto task that can't run (stale, limited
lane, retry limit) no longer keeps the planner off. It reads, in this order,
the vault's live lists (`autopilot_vault_lists`: hot.md "Active right now",
then `Atlas/Projects/Projects overview.md` "Needs you this week" and
"Orchestra tidy"), the `Atlas/Task Ideas.md` Inbox,
NOT DONE / ODD lines of recent reports, parked tasks (not those waiting on
Chuen) and hot.md's "Waiting on Chuen" (not Orchestra's own block), less the
sources in `autopilot_sources_off`. Shipped, that takes out `not_done`, `odd`
and `parked`: no task is written from Orchestra's own reports or park reasons
("tasks generated from log errors" were not copied from Atrium;
`docs/orchestra_vs_thomas.md`), only from Chuen's own notes. The local
model judges each one (actionable? repo-only? a bug fix? title, files). If it
can't answer, the fallback rule applies and the task is a draft. `Queue: auto` only
for repo-only work whose gate (`autopilot_gate`) can run; everything else is
`Queue: draft` and is listed in hot.md. Caps: `autopilot_max_per_hour`,
`_per_day`, `_per_refill`; never two tasks predicted to edit the same files;
never anything queued, running, parked or done in the last 14 days (same title
or file slug); never a struck-through line. Anything the model says would act
outside the repo as Chuen (`outside_action` in its answer: send, post, pay, sign
in, delete outside a repo, a meeting or bench work; the rule is in the classify
prompts, no keyword list) is a draft. The lane is the one
with allowance (not LIMITED, spend cap not reached) and the fewest runs in
`autopilot_balance_hours`. Every task's body starts with a `Source:` line
naming the note and line it came from. Every decision is one `AUTOPILOT ...`
line in runner.log, and a refill that wrote tasks one `REFILL <n> task(s) from
<notes>` line; the ledger (and the idle-tick count) is
`.review/autopilot.json`. Off: `autopilot: false`.

**Never idle while allowance is left** (task 2026-12-16T0001, Chuen 16 Dec 2026).
hot.md "Active right now" is status, not tasks (`hot_active` is in
`autopilot_sources_off`). More sources: `followups` (one task per PARTIAL /
TIMEOUT report with a NOT DONE list, carrying the report's facts and what to do
differently, `autopilot_followups`), `repo_plans` (unticked items of plans and
roadmaps in the repos) and `next_steps` ("Next steps" bullets in repo docs), both
`autopilot_repo_docs`. Every planner task carries a `Source-Key:` header; ideas
already in the queue, parked or any archive folder are never written again. A
tick counts as idle when nothing queued can run and a lane with allowance has a
free slot (`autopilot_idle_when_slot_free`); once that has lasted
`autopilot_idle_minutes` the refill must give runnable work: if the sources give
none, the improvement review (`atrium/autopilot_review.py`, `autopilot_review*`)
reviews the project most owed one (by `weight`, MMIA highest) from its longest
functions, untested modules, vault "Faults" / "Next steps" sections and recent
failed reports, through the Claude planner (`autopilot_claude_argv`) or, with no
Claude answer, the templates; if even that gives nothing, one `AUTOPILOT source
<name>: <why>` line per source. With the GPU busy or Ollama down the classify
question goes to the same Claude planner (`autopilot_claude_fallback`) while the
Claude lane has allowance, and so does that task's spec (`autopilot_claude_spec_model`,
the same `autopilot_claude_max_per_refill` budget). Landed by hand on 16 Dec
(task 2026-12-16T1919) on top of the ideas home and spec grilling: `followups`
is planned directly, not collected into the Inbox, because its body carries the
report's facts.

**Project plans are a source too** (`plans`, 13 Dec 2026). Each note in
`autopilot_plans` names the repo its work is done in (first:
`Atlas/Projects/Codex Hackathon/MMIA plan.md` -> `mmia`). Its stages are the headings
matching `autopilot_plans_stage_patterns`, in the note's order; every unticked
`- [ ]` line under one is a candidate, the first open item of every stage first, then
the second of every stage, and so on. Ticked `- [x]` and struck lines are skipped. A
dated progress note after the item ("11 Dec: numbers done ...; not yet on the page",
`autopilot_plans_context_patterns`) is context for the task, not part of the item. The
model reads it with `autopilot_classify_prompt_by_source.plans`; no answer holds it
(`autopilot_fallback_hold`). `Queue: auto` only for a repo-only change whose repo gate
(`repos.<name>.gate`) is runnable here; anything that sends, spends, deletes, signs in or
touches the vault stays a draft, and a meeting or a lab test is not actionable. The task
gets `Repo: <name>` and `Plan-Item: <note> line <n>: <item>`, and its body the usual
`Source: autopilot (<note> line <n>)`. When it PASSes and merges, the runner does **not**
tick the box: the day's Orchestra vault note gets `plan_item_vault_line` naming the
item, for the next tidy to tick, and the 14-day dedupe stops it being made again.

**Bug fixes lean to Claude.** `Kind: bugfix` (config `bugfix_kinds`), or the
planner's own reading (a PARTIAL/FAIL report's follow-up, a parked failure, the
model saying so), scores `bugfix_lane_bonus` more on `bugfix_lane` (claude), so it
runs there while Claude can run and isn't held at its reserve (`lane_pacing`);
otherwise another lane takes it. `Lane-Fixed: yes` never moves. The START line
says `(claude: bug fix; header lane ...)`. Off: `bugfix_lane: ""`.

**The runner picks the lane** (`orchestra/lane_pick.py`, 11 Nov 2026). `Lane: auto`
(new_task.py's default) is scored at dispatch over every lane: fit for the work kind
(`lane_strengths`; a `Work:` header, else the task's Kind, else the title), pacing to
each lane's reset (`lane_pacing`: spend in proportion to the time left, use it or lose
it in the last `spend_window_h` hours, hold at `reserve`; allowance used from
`.review/limits.json` when present, else unknown), spend against
`daily_spend_cap_usd` for priced lanes, and free slots. Limited lanes and lanes over
the cap can't win. An explicit `Lane: X` is a strong preference: it leaves only for
the bug-fix lane or, while X can't run, its `lane_fallback`. The reviewer of a risky
diff is picked the same way from `reviewer_lanes` (claude, codex, copilot; each with a
read-only command), never the lane that wrote it. When no other reviewer lane can run,
the author's own lane reviews with a model it did not write with
(`reviewer_model_fallback`, `reviewer_model_argv`; off with `reviewer_model_fallback_on`),
and the log says so (`reviewer: claude --model ... (author claude/...; codex limited ...)`).
A `.review/lanes.json` reviewer entry still wins over both.
`runner.py --dry-run` and `python -m orchestra.lane_pick explain <slug>` show the scores.

**Qwen Code and DeepSeek Harness lanes** (15 Nov 2026): `qwen` (`@qwen-code/qwen-code`)
and `deepseek` (`@deepseek-ai/dsh`, `dsh headless`) are in `lane_argv` and
`lane_strengths` (one slot each, the `lane_slots` default), seeded below claude, codex and copilot, so they take `Lane: auto` work
mostly when those are limited or full. A lane whose CLI isn't installed is left out. Not
signed in, the run dies in a second with a message in `auth_patterns`; the lane then
waits `auth_retry_min` like a limit, and its `auth_fix_hints` entry says what to do:

| Lane | Sign in once, in a terminal |
|---|---|
| qwen | run `qwen` and choose a sign-in method |
| deepseek | run `dsh web` and set the DeepSeek API key on its Models page (the key stays in dsh's own credential store) |

Both are priced lanes (not in `unpriced_lanes`), so the daily spend cap applies to them.

## Which Claude model a task runs on (`claude_model.py`)

Every claude-lane task runs `claude --model <alias>` picked per task, to stretch
the Max plan (Chuen, 9-10 Nov 2026). A `Model:` header naming a model
(`new_task.py --model`) pins it. Otherwise the first table in
`claude_model_by_order` with a model for the task wins:

| Table | Shipped |
|---|---|
| `claude_model_by_kind` (`Kind:`) | bugfix -> opus, maintenance -> haiku |
| `claude_model_by_work` (`Work:`, `new_task.py --work`; an explicit header only) | plan / audit / security / review -> fable, debug -> opus, writing / extract / study -> haiku |
| `claude_model_by_weight` (`Weight:`) | heavy -> opus, light -> sonnet |

- The `START` line says `model=<m> (<why>)`; the history entry gets
  `model_chosen` / `model_why`. The model is fixed at dispatch (`model_run` in
  the task's state), so a run reconcile collects is credited correctly.
- Escalation: the retry after a TIMEOUT or NO_REPORT, or after a PARTIAL whose
  report matches `claude_model_escalate_partial_patterns` (that PARTIAL is then
  retried once instead of parked), runs one tier up (`claude_model_tiers`), at
  most `claude_model_escalate_max`. `ESCALATE` in `runner.log`. Never for a
  pinned model.
- A limit line naming one tier (`claude_model_low_patterns`, e.g.
  `seven_day_opus`) marks that tier low in `state.json` `claude_models`, not the
  whole lane. Non-urgent unpinned tasks then run one tier down; urgent or
  pinned ones wait.

## Handing work to the queue (`new_task.py`)

Every agent that has real work for a repo hands it to the queue rather than
running a side job, so it shows in `runner.log`, STATE NOW and the hub
snapshot: `from orchestra.new_task import create` (`create(title, body=...,
gate=[...], lane=..., auto=True, source="<agent>")`, a `From:` header naming
the agent), or the agent hub's `queue_task` tool (default gate and source:
`hub_queue_default_gate`, `hub_queue_source`). The local team's planner
already goes through `admission.py`, which alone writes its tasks into the
queue. Not through the queue, on purpose: the hub's `ask_*` (a question
answered in the chat within a minute, not work to merge), the local team's
librarian and scout passes (read-only analysis whose output is admission's
input), and the daily exams (a measurement of the agents: as queue tasks they
would take lane slots and worktrees and be scored as work; they log
`EXAMS started` in `runner.log` and keep their scores in `.review/exams/`).

The agent hub does the same for chat work: `ask_don`, and `route_task` /
`split_tasks` put study-category work (the exams' `rules.json` title routes
and kinds) to the tutor first, with the opinion in front of the agent's prompt.

## Reconcile after a killed tick

Each slot lock (`.review/runner*.lock`) records the runner's and its lane child's pid and process creation time; before picking, every tick checks them: a dead (or pid-reused) owner frees the slot at once, a still-running orphaned lane keeps its slot and its task isn't re-dispatched, and a finished orphan is collected through the normal `finish()` path (its report → gate re-run, merge, push; no report → NO_REPORT, one counted attempt), with `recovered: true` in the history and the worktree kept.
Log lines: `RECONCILE dead owner <pid> for <slug>`, `RECONCILE orphan lane <pid> still running <slug>`, `RECONCILE collecting <slug>: lane gone, report found|missing`; an unreadable lock is never deleted for that alone and falls back to the old age rule.
With the job object below, an orphan only arises if the job couldn't be made (`lane_job: null` in the lock) or off Windows. Otherwise the lane dies with its runner, and reconcile finds a dead lock to collect.

## Process supervision (Windows Job Object)

Every lane and reviewer process starts through `runner.spawn_lane()`. It is created **suspended**, put in a fresh Job Object with `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` (ctypes, no dependency), and only then resumed (`NtResumeProcess`), so there is no window in which it can start a child outside the job. Only the runner holds the job handle (it is not inheritable). Closing it kills everything the lane started, including grandchildren whose parent already exited. `taskkill /T` walks parent pids and misses those.

The job closes:
- on **timeout** (`kill_tree` → `TerminateJobObject`),
- when the lane **exits normally**: any background children it left are killed too,
- when the **watchdog** fires (`close_all_jobs()` before `os._exit`),
- when the **runner dies** for any reason (crash, Task Scheduler ending it, its 2 h execution limit). Windows closes the handle and the job kills the tree.

The slot lock records `lane_pid`, `lane_created` and `lane_job` (the job's name, `orchestra-lane-<runner pid>-<n>`). If Windows refuses the job (create, set-limit or assign fails), the run goes ahead without one. The log says `job object …: … taskkill fallback`, `lane_job` is `null`, and a timeout falls back to `taskkill /T /F`. Lanes never ask for `CREATE_BREAKAWAY_FROM_JOB` (node/libuv deliberately doesn't), and breakaway isn't allowed. Tests: `python -m unittest orchestra.test_supervision -v` (Windows only). It covers a grandchild on timeout, an orphaned grandchild, a crashed runner, the watchdog, and the lock fields.

## When it runs: Task Scheduler, lock, sleep, logoff

Orchestra is **not a 24/7 service**. Checked on 2 Nov 2026 with `Get-ScheduledTask "Denisse Orchestra"`: principal `Xichu`, **LogonType Interactive**, RunLevel Limited, every 2 min, `StartWhenAvailable`, `DisallowStartIfOnBatteries`, `WakeToRun` off, `ExecutionTimeLimit` 2 h. No password is stored, so:

| Situation | What happens |
|---|---|
| Logged on, screen **locked** | Runs normally: the session still exists, and Interactive tasks run while it is locked. |
| **Logged off** | No ticks. Logoff ends the session's processes, so the runner dies, its job closes and the lane tree goes with it. The next tick after logon reconciles the dead lock (report → collected, none → NO_REPORT, one infra attempt). |
| **Sleep / hibernate** | No ticks (no wake-to-run). Processes are frozen, not killed, and resume where they were. Not measured: whether the lane's timeout and the watchdog count time spent asleep. A lane can be killed early after a long sleep. |
| **Resume / logon** | `StartWhenAvailable` runs one missed tick soon after. Reconcile runs before any dispatch. |
| **Restart / shut down** | The lanes die with Windows. The first tick after boot records the gap since the last tick as downtime (over `tick_gap_counts_as_downtime_s`, in `.review/uptime.json`), then reconciles. A lane that started before the last boot (now minus `GetTickCount64`) and left no report is `LOST-TO-RESTART` (`lost_to_restart_status`): not an attempt, re-run at once, once (`lost_to_restart_retries`). Any lane's estimated charge leaves out downtime, stops at the boot and never exceeds its timeout (11 Nov 2026: ~$650 was charged for 4 h with the laptop off). |
| **On battery** | As installed on 2 Nov: no new ticks start (DisallowStartIfOnBatteries; re-run `install_task.ps1` to lift it, see On battery below). The installed task has `StopIfGoingOnBatteries` = False, so a running tick continues. If Task Scheduler does end a tick, the job takes its lane down with it. Before the job object, the lane survived that (the 2 Nov orphans). |
| **Offline** | Ticks run. Cloud lanes fail or time out and count under the infra retry rule. |

`install_task.ps1` now registers `-MultipleInstances Parallel` (needed for `parallel_lanes`) with `-DontStopIfGoingOnBatteries -AllowStartIfOnBatteries`. The live task still had `DisallowStartIfOnBatteries` on 11 Nov 2026 (18:47-21:45 on battery, nothing ran) until it is re-registered.

## On battery

The runner decides about battery, not Task Scheduler (`power.py`, `GetSystemPowerStatus` via ctypes; unknown, e.g. a desktop, counts as AC). With `dispatch_on_battery: false` (default) a tick on battery still reconciles, so a finished lane is gated, merged and pushed, but starts no new lane; it logs `ON BATTERY: no new dispatch (n%)` at most once per 30 min and `POWER: AC; dispatching again` when plugged back in. With `dispatch_on_battery: true` it dispatches until `battery_floor_percent` (default 30), but only tasks whose Weight is in `battery_weights` (`light`), at most `battery_lane_slots` (default 1) lanes running at once (every running lane counts); a heavy task and master's background baseline check wait for AC (12 Nov 2026). Running lanes are never killed for power. `status.py` and STATE NOW show `power: AC` or `power: battery 87% (dispatch paused)`. `ORCHESTRA_POWER=ac|battery|battery:42` fakes the reading (tests).

**Just one on battery:** `.venv\Scripts\python.exe orchestra\power.py allow-once [--task <slug>] [--lane <lane>] [--why "..."]` (Chuen, or the hub chat on his say-so) writes a grant under `.review/` (`power_override_file`). The next tick on battery starts exactly one new lane (that task/lane, else the top runnable task), deletes the grant under the dispatch lock and logs `POWER: one-task override used for <slug> (n%)`; every other lane keeps waiting and config.json is never edited. With `dispatch_on_battery: true` the grant is for what the battery rules hold back: one heavy task, or one lane over `battery_lane_slots`; a light task that fits the rules runs without using it up. Refused at or under `battery_floor_percent`, a no-op when nothing is blocked (on AC a grant is never used up), void after `power_override_minutes` unused. `power.py status`, STATE NOW and `watch.py` show a pending or just-used grant.

`install_task.ps1` now registers the task with `-DontStopIfGoingOnBatteries -AllowStartIfOnBatteries`, so Windows no longer kills a tick on unplug. An already-registered task keeps its old settings until re-registered; to apply (re-registers "Denisse Orchestra" in place, `-Force`):
`powershell -ExecutionPolicy Bypass -File orchestra\install_task.ps1`
(add `-Canary` if the daily canary task is registered too, so it is kept current).

## Review and combined-tree integration

After the runner's own gate re-run passes, two more steps stand between a PASS and master:

1. **Reviewer** (`review_risky` in `config.json`): a diff touching `orchestra/`, `atrium/hook.py`, `.git/hooks`, any `install_*.ps1`, or over `review_max_lines` changed lines goes to a fresh read-only `claude -p` (Read/Glob/Grep, `git diff`/`git log` only, same guard hook) with the task, report and diff, using the versioned prompt `review_diff_prompt.md`. `VERDICT: block` — or no verdict, a timeout, a missing lane — parks the task with `<slug>.review.md` beside it. Its cost and time count like any lane. Override the reviewer's argv with a `"reviewer"` entry in `.review/lanes.json`.
   **Automatic fix round** (`auto_fix_round_max`, default 1; 0 = off): a `VERDICT: block` with findings doesn't park at first. The runner rewrites the queued task as the next round, the automatic form of `requeue.py <slug> --note "<the reviewer's points>"`: headers `Fix-Round: <n>`, `Fix-Not-Lane: <the reviewer lane(s) that blocked it>` and `Fix-Base: <the branch tip>` (names in `auto_fix_*_header`), and the findings quoted before `## Gate` (`auto_fix_paragraph`). The review and the session's report are kept as `.review/reports/<slug>.round<n>.review.md` / `.report.md`, and runner.log gets one line, `AUTO-FIX <slug> round <n>: <first finding>`. The round's worktree is `review/<slug>` reset to `Fix-Base`, so it builds on the blocked work; a retry starts there again, and any newer commits are kept under `refs/keep/`. `lane_pick` treats the `Fix-Not-Lane` lanes as unavailable, after any fallback as well, so a limited lane can't hand the round to the reviewer that blocked it. If no other lane can run, the task waits (`fix round: waiting for a lane other than ...`). The round's review is again by a lane other than the one that wrote the fix, and it always happens: a fix round whose diff no longer matches the risky patterns or line count is still reviewed (`auto_fix_review_why`). The task parks as before (listed in hot.md, with `No automatic fix round: <why>` in the reason) when the rounds are used up, when the block has no findings (timeout, no VERDICT line, reviewer missing), on a merge-only run, or when the **review's** findings (never the worker's report) name `auto_fix_forbidden_words` (the guard, hooks, push, sends, the vault, credentials) or `auto_fix_premise_words`. The whole review is read, not the `review_findings_max_chars` cut kept in state and the park reason; the parked review and the round's note are whole too. A word doesn't count if a word from `auto_fix_negation_words` comes at most `auto_fix_negation_window` words before it in the same clause ("no push or vault edits", "doesn't touch hooks"), unless a safeguard word (`auto_fix_safeguard_words`) stands between them or is the word itself: "does not prevent uploads of vault contents" and "no guard" warn of a missing safeguard and park. A parked fix round loses its `Fix-Base`, so a manual `requeue.py` starts fresh as before. Its `Fix-Round` stays, so the manual round gets no further automatic one. LIMITED and NO_REPORT runs don't use a round: only a real block does.
2. **Combined tree**: the branch is merged (`--no-ff`) onto *current* master in a detached worktree `<slug>--integration`, the task's gate plus `scripts/run_checks.py --fast` (only if the script has that option) re-run there, and master is fast-forwarded to that exact tested commit under the merge lock. A red combined tree parks the task (master untouched, branch kept); if master moved while testing it redoes once, then parks as "master moved twice, retry". The dirty-checkout clash check and the aftercare push are unchanged.

**Another repo** (`Repo: <name>`, config `repos`, `orchestra/repos.py`; 13 Dec 2026). A
task with a `Repo:` header works in that repo: its worktree is
`<parent>/<repo folder>-wt/<slug>`, branched from the repo's `land_on` branch (MMIA:
`chuen/accurate-physics`, not main), with its `venv_dir` linked in; the lane prompt names
the repo, its landing branch, its python and what it must never commit. The runner's gate,
the reviewer and the combined tree all run there; the combined tree runs the task's gate
plus the repo's own `gate` (not this repo's `run_checks --fast`). A merge that would add or
change a `never_commit` path (MMIA: `samples/`, `out-study/`, `dist/demo/`, `*.nii.gz`,
`*.vtu`, `*.stl`: CC BY-NC-ND scan data) parks with nothing landed. The tested commit lands
on `land_on`: a fast-forward in the main checkout when it is on that branch, else the branch
ref is moved only if it still points where the test started; checked out in another
worktree, it is left to merge by hand. `push: false` (MMIA): the runner never pushes it and
the run's push note says so (`repo_push_off`); pushing it needs Chuen's yes every time. A
`Repo:` name not in config is parked with the reason (`repo_unknown_why`). This repo's
master health, merge follow-ups and default-branch check don't apply to another repo's task.
No header: this repo, exactly as before. STATE NOW, `status.py` and the hub (its cursors
read the worktree named in the slot lock) show the repo.

**Merge-only runs swap the order** (`requeue.py <slug> --merge-only`, 12 Nov 2026). There the branch is merged onto current master and the combined-tree gate runs *first*; only a clean merge whose checks pass goes to the reviewer, which then sees exactly the tested merge commit against that master (`<base>..<merge>`, also what `review_risky` judges), not the branch against its old merge-base. Its `ok` lets that same commit fast-forward master; `block` or `unavailable` parks it with nothing landed. A conflict or a red combined tree parks exactly as before, with no review spent (11 Nov 18:17: a $1.64 review passed and the merge conflicted two seconds later; stacked branches made each such review read thousands of lines already on master). If master moves during the review the merge is rebuilt and re-tested once; it is reviewed again (risk check and reviewer) unless the rebuilt merge changes master in exactly the same way as the approved one (same `git diff <base> <merge>`), because an approval covers a diff, not a branch: a stacked change already on master can be reverted there meanwhile, and the rebuilt merge would otherwise restore it unreviewed (review of 12 Nov 2026). A second-round `block` parks it with nothing landed. Lane runs keep review-then-integrate: a lane PASS that conflicts is archived with "merge by hand" (or gets a `-merge` follow-up), so reviewing after the merge there would let unreviewed work leave the queue, and their branches are fresh off master, so the diff is the same either way.

State keeps per task `review` (verdict, reasons, why, seconds, spent) and `integration` (base, commit, checks, tries). A merge-only run that never reached the reviewer has no `review`.

## Master's own health (`master_health.py`)

Every gate includes `run_checks.py --fast`, so one test red on master used to make every session PARTIAL whatever it worked on (4 Nov 2026: 6 tasks; 5 Nov: 7; audit 10 Nov, H1). The runner now keeps `.review/master_health.json`: per master commit, whether the baseline (`master_health_baseline`, default `hub_queue_default_gate`) is green, red (with the modules that did not pass, read from run_checks' own `--- <module> (FAIL, exit 1) ---` lines) or broken (timed out, or failed without naming a module: the tail is kept, nothing is held, and it is re-checked after `master_health_broken_retry_min`; `master_health_unparsed_holds: true` makes that red instead).

- **When it runs.** A tick that finds master at a commit with no record starts the baseline in a detached worktree `master-health-<commit>` (venv linked, removed after) as a hidden background process, like the exams: lock `.review/master_health.lock`, one at a time, never on battery or while paused, no lane slot, the tick never waits. Not checked yet counts as green. After a fast-forward, the commit the combined tree just tested is recorded green without a second run (its checks included `run_checks --fast: pass`). Log: `MASTER CHECK started ...` / `MASTER CHECK <commit>: red after 70s: <modules>`.
- **While master is red.** Every task whose `Kind:` is not in `bugfix_kinds` waits with "master is red: <modules>"; one `MASTER RED` line per 30 min; STATE NOW says so. If no `Queue: auto` bug fix is queued, one urgent bug-fix task naming the commit and modules is written through `new_task.create()` (From: `master-health`), once per red commit.
- **Park reasons.** A task parked from a branch whose base commit was red says so; if the runner's own gate failed only on those modules, it adds that the branch is not at fault.
- Run by hand: `.venv\Scripts\python.exe orchestra\master_health.py --commit <sha>`. `master_health: false` turns it all off.

## Conflict-aware dispatch and merge follow-ups

On 2 Nov 2026, with 3 Claude slots and Codex running at once, six PASSes could not be merged (merge conflicts, or a red combined tree because both sides had changed `eval/cases.py`, `orchestra/README.md`, `orchestra/config.json` ...) and each needed a person to queue a merge-only task. `orchestra/conflicts.py` now does three things, through small hooks in `runner.py`. Every value is a `conflict_*` key in `config.json`.

- **Predict.** A task's likely files are the paths named in its body (backticked or bare `orchestra/x.py`; a bare `runner.py` is resolved against `git ls-files`; paths under `conflict_ignore_prefixes`, URLs, globs and directories are ignored) plus a learned map in `.review/conflicts.json` (`conflict_map_file`): title/slug words -> the files that task's merged branch changed. The map is seeded from master's own `orchestra: merge review/<slug>` commits on first use (`conflict_bootstrap_merges`) and grows with every merge (`conflicts.py --bootstrap` rebuilds it; `--predict <task.md>` shows a prediction). A *running* task's files are what its worktree has changed so far (`git diff --name-only`, one per running task per tick) plus its prediction.
- **Dispatch.** `pick()` goes down the priority-sorted runnable list and takes the first candidate whose predicted files don't overlap a running task's files on a **hot** file (`conflict_hot_files`; shipped: `orchestra/runner.py`, `orchestra/config.json`, `eval/cases.py`, any `README.md`). A held candidate gets one log line, `held <slug>: overlaps <other> on orchestra/runner.py (hold 1/2)`, and a `conflict_holds` count in state. After `conflict_max_holds` holds it runs anyway; if every candidate overlaps, the first runs. Nothing running -> `runnable[0]`, no git calls, behaviour unchanged. A predictor error is logged and dispatch falls back to plain order. `--dry-run` shows the same choice and records nothing.
- **Recover.** When a PASS ends in `merge conflict; merge by hand`, or its combined tree fails while both sides changed the same files, the runner queues **one** follow-up `.review/queue/<slug>-merge.md` from `merge_followup_prompt.md` (Lane `conflict_followup_lane`, Priority `conflict_followup_priority`, the original Weight, header `Merge-Of: <slug>`): merge `review/<slug>` onto current master keeping both sides, re-run the original gate verbatim. The original keeps its old disposition (archived with its merge note, or parked) with `; follow-up <slug>-merge queued` added; state records `merge_followup`. When the follow-up merges, the original's merge note becomes `merged by <slug>-merge` and a parked original moves to the archive. A follow-up never gets a follow-up of its own, a second conflict of the same original never makes a second one, and a red tree with no shared files is left to a person as before. `conflict_followup: false` turns it off. This is the automatic form of `requeue.py <slug> --merge-only`, which stays for anything else.

Tests: `python -m unittest orchestra.test_conflicts -v` (temp repos, fake worker/merger lanes: prediction, hold and anti-starvation, one follow-up per original, the follow-up merging, values from config, no change when nothing overlaps).

## Re-queuing a parked task

Don't edit `state.json` by hand. `requeue.py <slug>`:

- moves `.review/parked/<slug>.md` back to `.review/queue/` and appends
  `Re-queued <when>: <note>`, so the content (and hash) is new and the runner
  treats it as a fresh task;
- moves the parked report to `.review/reports/<slug>.attempt-parked.md`
  (`-2`, `-3`… if an earlier one is there) and deletes `<slug>.why.txt`;
- resets the task's `attempts` and `last_end` through the runner's own
  `load_state`/`save_state`, which merges with a lane runner saving at the
  same time;
- refuses if a runner lock (`.review/runner*.lock`) names the task as running,
  or if the queue already has a file of that name.

It prints whether the task is now runnable. It won't be if the reason it
parked still holds in its header, e.g. a `Written:` date past `stale_days`:
re-date the task in the queue.

Tests: `python -m unittest orchestra.test_tools orchestra.test_runner`.

### Reviewer-unavailable PASSes re-queue themselves

A PASS that parks only because no independent reviewer could run (`REVIEW-UNAVAILABLE`: the
park reason carries `review_unavailable_mark`, "The PASS stands") used to wait for someone to
run `requeue.py <slug> --merge-only` (11-12 Nov 2026: several sat in `.review/parked/` overnight).
At the start of each tick (`auto_requeue_review_step` in `runner.py`) the runner now does it
itself, through `requeue.py`'s own `requeue_merge_only`:

- only when a reviewer lane for that task can run now (`pick_reviewer`: not limited, has
  allowance, never the author's lane) and that lane has a free slot;
- oldest park first, at most `auto_requeue_review_max_per_tick` per tick (`0` turns it off);
- never a task a reviewer blocked, or one parked for a gate, integration or merge failure
  (their reasons carry no mark, and the state's last review verdict must be `unavailable` if
  one is recorded), and never one parked more than `auto_requeue_review_max_age_days` ago;
- each re-queue bumps the task's `Auto-Requeued:` header (`auto_requeue_review_header`); after
  `auto_requeue_review_max_attempts` the task stays parked, `auto_requeue_review_gave_up` is
  added to its reason, and hot.md "Waiting on Chuen" lists it with that reason. The header is
  read and written by one scan of the whole header block (`_find_header`), not parse_task's
  first-19-lines window, so a task whose window is already full still has its count seen;
- the whole step (state and slot-lock reads, the count, the move) runs under the same
  `dispatch.lock` a tick picks under, so two overlapping ticks can't both re-queue off one count;
- one runner.log line per re-queue: `AUTO-REQUEUE <slug>: reviewer <lane> free`
  (`auto_requeue_review_log`), after `requeue.py`'s own `REQUEUED ... merge-only` line.

Tests: `python -m unittest orchestra.test_auto_requeue -v`.

### Merge-only runs keep their author lane

A merge-only task runs no lane, so it is never re-picked (12 Nov 2026: a re-pick moved six
merge-only re-runs off a capped Claude onto Codex, the reviewer then treated Codex as the
author and excluded it, and every one parked again as reviewer-unavailable for a morning):

- **Author lane** (`author_lane`): the lane of the task's last PASS in the state, else its last
  run on a configured lane, else its `Lane-Picked:` header, else `Lane:`. `route()` sets it as
  the task's lane and drops the picked header from the fields, so there is no `PICK` line and
  no header rewrite; `merge_only_author_why` is its Pick-Why. The reviewer's independence rule
  excludes that lane, and the auto-requeue above checks the reviewer against it too.
- **Not gated by any lane:** `why_not_runnable` skips the lane limit, the pick-none check and the
  daily spend cap for it (the maintenance cap still applies). Only the reviewer's own
  availability and cap apply, through `pick_reviewer`.
- **Its own slot:** with parallel lanes it dispatches through `runner.<merge_only_slot>[.<n>].lock`,
  at most `merge_only_slots` at once, not its author lane's `lane_slots`; the lock carries
  `merge_only: true`, so `lane_busy` doesn't count it as that lane busy.

Tests: `python -m unittest orchestra.test_runner -k merge_only -k normal_task_is_still`.

## Campaigns and the dispatch controls (`campaign.py`)

A campaign is a time-boxed change to the limits — e.g. the Max-plan sprint,
Claude ×3 and a $400/day notional cap until Wed 4 Nov 18:00 London. The
deadline lives in code, not in a chat that has to remember to edit
`config.json`. `config.json` always holds the **normal** values.

**`.review/campaign.json`** (private, git-ignored), schema 1:

```json
{"schema": 1, "id": "max-plan-sprint-2026-11", "purpose": "...", "enabled": true,
 "started_at": "2026-11-02T20:00:00Z", "stop_at": "2026-11-04T18:00:00Z",
 "stop_at_source": "Chuen in chat, 2 Nov", "timezone": "Europe/London",
 "overrides": {"lane_slots": {"claude": 3, "codex": 1}, "daily_spend_cap_usd": 400},
 "restart_after_stop": false}
```

- Times are UTC with an explicit offset (`Z`); a naive time is refused.
  `timezone` is for display only. Keys starting `_` are comments.
- While `enabled` and `started_at <= now < stop_at`, `overrides` win over
  `config.json` (`lane_slots` merges per lane). Only `lane_slots` and
  `daily_spend_cap_usd` can be overridden. After `stop_at`, or when disabled
  or stopped, `config.json` applies again — the runner re-reads its limits
  every tick, so nothing needs editing. `ORCHESTRA_<KEY>` env vars still win
  for a single run.
- Validated on every load. Anything wrong (bad JSON, unknown or missing
  field, naive time, slots outside 1–8…) → the **whole file is ignored** and
  the reason goes to `.review/runner.log`. Never half applied, never a crash.
- `orchestra/campaign_seed.json` is the tracked copy of the sprint Chuen set
  in chat. The runner installs it as `.review/campaign.json` once — only if
  that file is missing and the seed's id was never installed — so deleting
  `.review/campaign.json` sticks. To change the campaign, edit
  `.review/campaign.json`.

**Standing rules** (`config.json` `standing_campaigns`, 15 Nov 2026) are the
ordinary night without a hand-written `campaign.json`. Shipped: every night
20:00–09:00 Europe/London, `{"daily_spend_cap_usd": 60, "lane_slots":
{"claude": 2}}`. Each rule is `{name, days, from, until, timezone,
overrides}`: `days` are the weekdays a window *starts* on, `from`/`until` are
local wall-clock times (an `until` not after `from` ends the next day, so a
DST change moves the UTC length, not 20:00 or 09:00), and `overrides` obey the
same limits as a campaign's. The first rule whose window contains now
applies, only while no `campaign.json` is in force — a hand-written campaign
wins. Pause / stop / schedule-off still block dispatch; `stop` also ends the
current window (`control.json` `ended`, keyed `standing:<name>:<start date>`),
and the rule is back the next window. A bad rule is ignored whole and logged.
Real repo only: with `ORCHESTRA_REPO` set (a test's temp repo) the runner
ignores them, so tests never follow the clock. `status` prints each rule and
an `In force:` line saying which source is in force and why; STATE NOW shows
a `**Standing:**` line while one is.

**Controls**, which write `.review/control.json`:

| Command | Effect |
|---|---|
| `status` | Campaign, deadline and time left (London), the limits in force, each lane slot and its running task, whether dispatch is blocked |
| `pause` | No new task starts; running tasks finish. Reason in the queue: `paused by Chuen` |
| `resume` | Clears pause / stop / schedule-off. **Refused after the campaign's `stop_at`** (exit 2); `resume --after-deadline` is the explicit way to dispatch again on `config.json`'s normal values |
| `stop` | Pause, and end the campaign: its overrides stop at once. Reason: `campaign ended`. A later `resume` restarts dispatch but the campaign stays ended unless `restart_after_stop` is true |
| `emergency-stop` | `stop`, then kill the process trees named in the runner's own lock files (`.review/runner*.lock`: the lane PID and the tick waiting on it) and park those tasks as "cancelled by Chuen" with branch and worktree kept. Never touches a process it only finds running. A lane PID is only killed while its runner PID is alive (afterwards the number may be anyone's) |
| `disable-schedule` | Every tick (Task Scheduler, logon, by hand) starts nothing until `resume`. The scheduled task still fires and exits at once |

A pause, stop or schedule-off persists in `control.json`: no tick, watchdog,
reload or logon trigger clears it — only `resume`. The runner checks it in
`why_not_runnable` before every dispatch, and once more just before the lane
starts (a pause landing while the worktree was being made un-counts the
attempt). STATE NOW shows a `**Sprint:**` line (`ends Wed 18:00, 1 d 22 h
left, Claude ×3, Codex ×1, $400/day`, plus any block).

Workers can't change any of this: `hooks/guard.py` denies writes to
`campaign.json`, `control.json` and `campaign_seed.json`, Bash commands that
look like they write them, and `campaign.py` with any command but `status`.
That is a guard rail, not a sandbox (`python -c` with an obfuscated path
would get past it); the runner's gate re-run and PASS-only merge still apply.

Tests: `python -m unittest orchestra.test_campaign -v` (fake clock, fake lane,
mocked process kill).
