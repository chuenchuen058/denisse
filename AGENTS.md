# AGENTS.md — Denisse

Instructions for any AI assistant working in this repo. Vendor-neutral;
`CLAUDE.md` alongside is a pointer to this file.

## Rule 0 — softcode everything (Chuen, 3 Nov 2026; overrides every other rule here)

Never hardcode. No fixed phrases, keyword lists or regexes for what Chuen
"might say", no literal paths, names, model names, times, thresholds or
limits buried in code. Values live in config/data files (or are found at
runtime); understanding what he means is the model's job, given good tool
descriptions and context — not a pattern match. When you touch code that
already hardcodes something, move it to config/data or make it general as
part of the change. Tests and eval fixtures may use literal examples; the
code they test may not depend on those exact words.

Denisse is Chuen's local Jarvis-style assistant: a Python system-tray app on
a local Ollama model (`llama3.1:8b`), no cloud LLM calls. `tray.py` is the
real UI — headless under `pythonw.exe`, no persistent window.

## Read first

Durable context lives in Chuen's Obsidian vault, not in this repo:

`C:\Users\Xichu\OneDrive - King's College London\Denisse\`

- `hot.md` there — current state; read first, every session
- `AI-RULES.md` there — Atlas-format filing rules for every agent (Claude,
  Codex, Copilot, Gemini, Denisse); read before your first vault write
- `AGENTS.md` there — the vault contract
- `Dev\Memory\MEMORY.md` — who Chuen is, how he works, this machine
- `Denisse\Denisse.md` — this project's index
- `Denisse\roadmap.md` — where the project is going, and what is
  deliberately *not* being done (fine-tuning, cloud APIs) with reasons

Read `Denisse\denisse_conversation_memory.md` before touching conversation
history, `replay()`, or the noise gate. It records a bug that took three
hypotheses to pin down, and the two that were disproved.

## Shared memory and other agents

The vault is the one memory for every agent. Codex, Copilot and Gemini don't
write to it directly: they end answers with `FOR MEMORY:` lines and
`orchestra/agent_hub` files them into `Calendar/Handoff-<date>.md`. Orchestra
(`orchestra/`) runs queued tasks; its limits live in `orchestra/config.json`.
How to operate it (schedule, commands, results, safety layers, troubleshooting):
`docs/operator_guide.md`.

## Ground rules

- **Re-read before editing.** Chuen runs his own terminal AI sessions
  against this repo in parallel with remote ones. Files change under you.
  Never `git add -A`; stage named paths only. By default commit only what you
  changed. Exception (Chuen, 11 Nov 2026): you may also commit someone else's
  uncommitted work after checking it thoroughly (read the whole diff, run the
  relevant tests and they pass) when it is good work; say in the commit message
  that it was found uncommitted, when, and by whom if known. If in doubt, back it
  up as a patch in `.review/` instead of committing.
- **Orchestra sessions** (a task from `.review/queue/`, in a `denisse-wt`
  worktree): commit, but never push or merge. The runner checks the gate and
  merges; pushing stays with Chuen or the main chat.
- **Orchestra task gates include `.venv\Scripts\python.exe scripts\run_checks.py --fast`** (every
  test module, in parallel, real vault/memory/Ollama/network refused); drop `--fast` when touching `orchestra/`.
- **Commit and push as work is completed.** Chuen requested this on
  2026-10-27. Make a focused commit after each meaningful, coherent change
  and its relevant checks, then push it; don't batch an entire session
  into one large commit. Keep code with the tests needed to verify it.
  Preserve other sessions' staged work and keep private vault/memory data
  out of this public repository. Never make empty commits just for counts.
- **`conversation.py` owns the history**, not `memory_store` directly.
  `replay()` = what the model sees (recent, prose only). `record()` = what
  goes on disk (everything, appended). `get_brain()` = one Brain per process.
- **Context is 8192 tokens** (`DENISSE_NUM_CTX`), raised from 4096 on
  2026-09-05 after measuring. Headroom on the 8GB GPU is ~2GB — don't raise
  it further without re-running `eval/run_eval.py`; a spill to CPU makes
  every reply dramatically slower.
- **Every local model call goes through `local_llm.py`** (`local_llm.chat` /
  `embed` / `http`): the GPU lease, one `num_ctx` per model, a `num_predict`
  cap, a timeout, and the wedged-server check. Policy is `local_llm.json`.
  A direct `ollama.chat` or `/api/*` POST with its own options is what left
  Ollama "Stopping..." on 10 Nov 2026: a reload under a runaway reply.
- **Test before claiming a fix.** `scripts/ask.py` runs one prompt through
  the real brain; `scripts/healthcheck.py --ask` checks every moving part;
  `eval/run_eval.py` scores the prompt suite; `scripts/test_conversation.py`
  guards the history layer.
- **Comments say why, not what you did** (Chuen, 19 Dec 2026). A later agent
  reads every comment as "how things are done here", so a wrong one spreads.
  Keep short notes on *why* code is the way it is (a measured number, a bug it
  prevents, a rule it follows). Never leave fix narration ("quick fix for…",
  "hotfix", "temporary", "workaround until…") or a justification for a hack:
  fix it properly or put it on the HUMAN line. When you change code, update or
  delete the comments it makes wrong; a stale comment is a bug. Tests, not
  comments, carry behaviour.
- **Don't re-enable `read_claude_memory()`** in `brain.py` (feeding the
  vault back into Denisse's own prompt). Measured 0/4 clean replies with it,
  4/4 without. Needs new evidence, not a good argument.

## Environment

- venv python: `.venv\Scripts\python.exe`
- Every PowerShell call prints a red execution-policy error about
  `Microsoft.PowerShell_profile.ps1` first. **Noise, not failure.** The same
  policy means `.ps1` files need `-ExecutionPolicy Bypass`.
- The tray appears as two `pythonw.exe` processes and that is *one* tray —
  the venv launcher stub spawns the base interpreter.
- Multi-line commit messages: write to a temp file, `git commit -F` it.
- Remote is `github.com/chuenchuen058/denisse` (public). Push your work.
