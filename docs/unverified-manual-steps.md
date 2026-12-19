# Unverified manual steps

Orchestra tasks that ended PARTIAL because the last step needs Chuen, a real
service, or the main checkout (a run is confined to its own worktree). This
page keeps them in one place so none is lost. Reports are in
`.review/archive/` (slug = the report's file name without `.report.md`).

When a step is done, strike its row through and say when. Nothing here is
run by a task; do these by hand.

| Report slug | What to do | Check it is done |
|---|---|---|
| `2026-11-05T0401-tutor-anki` | First real run of the tutor against the real vault, Ollama and Anki (Anki open with the AnkiConnect add-on): `.venv\Scripts\python.exe -m tutor ingest`, then `-m tutor cards <module>`, then `-m tutor anki-sync <module>`. This does the real migration into the Don folder (`Atlas/Academic/Don/`) and the first vault commit. Also add a link to `Don.md` in `Atlas/Academic/Academic-Index.md` (left out because it is his note). | `Don.md` and the `Don - <module> cards.md` notes exist in the vault; the vault git log shows the tutor's commit; the `<name>::<module>` deck in Anki holds the cards with no duplicates; `Academic-Index.md` links `Don`. |
| `2026-11-09T1230-trial-graphify` | Confirm the repo and star count the trial could not reach (web access was refused): open https://github.com/Graphify-Labs/graphify, check it is the project from the reel, and note the stars and last-commit date. Optional, his call: remove the user-level install (`graphify uninstall`, delete the `# graphify` block from `~/.claude/CLAUDE.md`, `pip uninstall graphifyy`). | Stars and last-commit date written into `docs/graphify_trial.md`; the removal decision recorded either way. |
| `2026-12-13T2154-remove-53-unnecessary-worktrees` | Run `git worktree remove <path>` from the main checkout for each `OK` line of `.review/removal-candidates.txt` (55 at the time). Skip every `UNM` line (8 with commits not in master) and `denisse-wt-d2` (an untracked `.git-msg-tmp.txt`). Re-check each is still merged and clean first; the list is from 13 Dec. Undo: `git worktree add <path> <branch>`. | `git worktree list` no longer shows the `OK` paths; the `UNM` ones are still there. |
| `2026-12-12T0238-migrate-pre-atlas-folders-into-atlas-efforts-calen` | In the vault, merge the root `Links.md` into `Atlas/Links.md`: add its 4 entries (all dated 2026-12-05: doi 10.1089/ten.TEB.2010.0572; Tensile Testing spreadsheet; tensile edit-share link; Flashy Science tensile-lite simulator) as rows above the 2026-12-04 rows, then move the root `Links.md` to `Archive/`. Then tick off the stale TODO in `hot.md` and update the status in `Dev/Vault-Migration.md`. | No `Links.md` at the vault root; the 4 entries are in `Atlas/Links.md`; the `[[Links]]` ambiguity warnings in `Denisse/Vault Health.md` are gone. |
| `2026-12-12T0036-merge-atrium-on-off-switch-changes` | In the main checkout, review the uncommitted `atrium/context.py`, `config.json` and `atrium/test_context.py` (read the whole diff), run the tests, and commit them if good (AGENTS.md allows this), naming the files with `git add`, never `-A`. Separately, if Game mode is OFF and Orchestra is still paused: `campaign.py resume --after-deadline`. | `git status` in the main checkout shows those three files clean; the fast gate passes there. |
