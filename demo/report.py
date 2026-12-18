"""Render docs/denisse_evidence.md from the latest demo/results/*.json.

    .venv\\Scripts\\python.exe demo\\report.py [results.json]

Every number in the page is a link to the results file it came from, and
the field it was read from is named next to it. Parts that did not run are
listed as not measured, with the recorded reason. If an older results file
sits next to this one, a "Since last run" table compares the two.
"""
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "demo"))
sys.path.insert(1, str(ROOT))
import evidence  # noqa: E402
import model_config  # noqa: E402

RESULTS = ROOT / "demo" / "results"
DOC = ROOT / "docs" / "denisse_evidence.md"

AREAS = [
    ("suite", "Prompt suite (eval/cases.py)",
     "Each case is one prompt through the real brain on the local model, with an empty "
     "history. Checks are deterministic: which tools ran, required/forbidden reply text, "
     "invented file paths, leaked tool names. Tools that change the machine are vetoed; "
     "task and plan stores are scratch copies, and remembered facts are a synthetic fixture "
     "(`DEMO_FACTS` in demo/suite_rounds.py), so no personal data is needed or read."),
    ("dialogue", "Dialogue reliability (scripts/eval_dialogue_reliability.py)",
     "Short multi-turn scenarios (retry, correction, feedback, greeting) on the real model. "
     "Every tool is replaced by a fixture, so this measures the model's decisions, not the tools."),
    ("actions", "Unattended action loop (scripts/eval_standing_instructions.py)",
     "The bounded plan/observe/finish loop used by standing instructions, on synthetic task "
     "and Git observations. Pass = the loop completed, called exactly the required observation, "
     "and (where set) chose the urgent task."),
    ("learning", "Feedback learning on vs off (scripts/eval_adaptive_brain.py)",
     "Synthetic corrected episodes build a lesson in a scratch vault; the same prompts are then "
     "asked with learning off and on. The script fixes 3 trials. Failures with learning off "
     "are the control arm: they show what the lesson changes, and only learning-on is the "
     "script's own pass condition."),
    ("voice", "Local voice stack (scripts/eval_local_voice.py)",
     "Kokoro speaks fixed sentences to a WAV; Whisper and Vosk transcribe them. No microphone. "
     "Times are per sentence for synthesis and for transcription, not end-to-end reply latency."),
    ("voice_stages", "Voice turn stages (demo/voice_stages.py)",
     "The `scripts/eval_local_voice.py --breakdown` numbers: p50/p95 seconds from the end of "
     "speech to each stage of real spoken turns, read from the voice turn log, one table per "
     "path (voice_mode, wake_word, tray_chat). Runs only where the voice stack and a turn log exist."),
]

STAGE_LABELS = {"speech_last_voice": "last loud chunk", "speech_end": "end of speech detected",
                "stt_done": "transcript ready", "first_token": "reply text ready",
                "first_sentence": "first sentence", "tts_first_chunk": "first TTS audio",
                "playback_start": "playback starts"}


def previous(results_path: Path):
    """The results file just before this one in the same folder, or None."""
    here = Path(results_path)
    older = sorted(p for p in here.parent.glob("*.json") if p.name < here.name)
    return older[-1] if older else None


def latest() -> Path:
    files = sorted(RESULTS.glob("*.json"))
    if not files:
        raise SystemExit("no demo/results/*.json yet; run demo/run_demo.py first")
    return files[-1]


def _pct(x):
    return f"{100 * x:.0f}%"


def _link(path: Path, base: Path) -> str:
    """A link from base to path: relative when they share a drive, else an absolute file URI."""
    try:
        return os.path.relpath(path, base).replace(os.sep, "/")
    except ValueError:  # different drives on Windows
        return Path(path).resolve().as_uri()


def _num(rel: str, value, field: str) -> str:
    return f"[{value}]({rel}) <sub>`{field}`</sub>"


def _ln(rel: str, value) -> str:
    return f"[{value}]({rel})"


def _summary_bits(parts: dict, rel: str) -> list:
    """The recorded-number clauses of the summary paragraph."""
    ln = lambda value: _ln(rel, value)  # noqa: E731
    bits = []
    for key, label in (("suite", "prompt-suite cases"), ("dialogue", "dialogue scenarios"),
                       ("actions", "unattended-loop cases")):
        s = parts.get(key, {}).get("summary")
        if s and s.get("cases"):
            bits.append(f"{ln(s['cases_all_pass'])} of {ln(s['cases'])} {label} passed all {ln(s['k'])} "
                        f"attempts (pass@1 {ln(_pct(s['pass_at_1']))})")
    lr = parts.get("learning", {}).get("summary", {})
    if lr.get("learning_on", {}).get("attempts") and lr.get("learning_off", {}).get("attempts"):
        bits.append(f"with feedback learning on, {ln(lr['learning_on']['passes'])}/{ln(lr['learning_on']['attempts'])} "
                    f"learning-eval attempts passed against {ln(lr['learning_off']['passes'])}/"
                    f"{ln(lr['learning_off']['attempts'])} with it off")
    v = parts.get("voice", {}).get("summary")
    if v and "whisper_mean_wer" in v:
        bits.append(f"Whisper transcribed synthetic speech at {ln(_pct(v['whisper_mean_wer']))} mean word error rate")
    sa = parts.get("suite", {}).get("areas") or {}
    area_bits = [f"{label.split(' (')[0]} {ln(sa[key]['cases_all_pass'])}/{ln(sa[key]['cases'])}"
                 for key, label, _ in evidence.SUITE_AREAS if key in sa]
    if area_bits:
        bits.append("by suite area, cases passing every attempt: " + ", ".join(area_bits))
    return bits


def _summary_para(data: dict, rel: str, ran: list, not_ran: list) -> str:
    parts = data.get("parts", {})
    m, g = data.get("machine", {}), data.get("git", {})
    bits = _summary_bits(parts, rel)
    para = (f"Measured on {data.get('generated', '?')[:10]} at commit `{(g.get('commit') or '?')[:7]}` "
            f"with {m.get('model', 'unknown model')} on {m.get('gpu') or 'an unrecorded GPU'}. ")
    para += ("; ".join(bits) + ". ") if bits else "No model-backed part ran. "
    if not_ran:
        para += "Not measured in this run: " + ", ".join(
            f"{k} ({parts.get(k, {}).get('reason', 'not recorded')})" for k in not_ran) + ". "
    para += ("These are small, fixed, local test sets on one laptop. They detect regressions "
             "and show repeatability; they are not a general accuracy score.")
    return para


def _machine_rows(data: dict, rel: str) -> list:
    m, g = data.get("machine", {}), data.get("git", {})
    md = m.get("model_details") or {}
    rows = ["## Machine and build", "", "| Field | Value |", "|---|---|"]
    for label, value in (("Commit", g.get("commit")), ("Branch", g.get("branch")),
                         ("Uncommitted tracked changes", g.get("dirty_tracked_files")),
                         ("Model", m.get("model")), ("Quantization", md.get("quantization_level")),
                         ("Context tokens", m.get("num_ctx")), ("Ollama", m.get("ollama_version")),
                         ("GPU", m.get("gpu")), ("CPU", m.get("cpu")), ("RAM (GB)", m.get("ram_gb")),
                         ("OS", m.get("os")), ("Python", m.get("python")),
                         ("Started / finished", f"{data.get('generated')} / {data.get('finished')}"),
                         ("Command", f"`{data.get('command')}`")):
        shown = "_not recorded_" if value in (None, "") else (_ln(rel, value) if isinstance(value, (int, float)) and not isinstance(value, bool) else value)
        rows.append(f"| {label} | {shown} |")
    rows.append("")
    return rows


def _voice_rows(s: dict, f: str, rel: str) -> list:
    rows = ["| Measure | Value |", "|---|---|"]
    for k, label in (("sentences", "Sentences"), ("whisper_model", "Whisper model"),
                     ("whisper_device", "Whisper device"), ("tts_mean_s", "Kokoro synthesis, mean s/sentence"),
                     ("whisper_mean_s", "Whisper transcription, mean s/sentence"),
                     ("whisper_mean_wer", "Whisper word error rate, mean"),
                     ("vosk_mean_s", "Vosk transcription, mean s/sentence"),
                     ("vosk_mean_wer", "Vosk word error rate, mean"),
                     ("kokoro_load_s", "Kokoro load s"), ("whisper_load_s", "Whisper load s"),
                     ("vosk_load_s", "Vosk load s")):
        if k in s:
            rows.append(f"| {label} | {_num(rel, s[k], f + '.' + k)} |")
    if s.get("vosk_error"):
        rows.append(f"| Vosk | not measured: {s['vosk_error']} |")
    rows.append("")
    return rows


def _voice_stage_rows(p: dict, s: dict, key: str, f: str, rel: str) -> list:
    rows = [f"Timed turns: {_num(rel, s.get('turns'), f + '.turns')}.", ""]
    for source, stages in (p.get("sources") or {}).items():
        rows += [f"`{source}`:", "", "| Stage | Turns | p50 s | p95 s |", "|---|---|---|---|"]
        for st, v in stages.items():
            sf = f"parts.{key}.sources.{source}.{st}"
            rows.append(f"| {STAGE_LABELS.get(st, st)} (`{st}`) | {_num(rel, v.get('n'), sf + '.n')} | "
                        f"{_num(rel, v.get('p50'), sf + '.p50')} | {_num(rel, v.get('p95'), sf + '.p95')} |")
        rows.append("")
    return rows


def _score_rows(p: dict, s: dict, key: str, f: str, rel: str) -> list:
    num = lambda value, field: _num(rel, value, field)  # noqa: E731
    rows = ["| Measure | Value |", "|---|---|",
            f"| Cases | {num(s['cases'], f + '.cases')} |",
            f"| Attempts per case (k) | {num(s['k'], f + '.k')} |",
            f"| Passed attempts | {num(s['passes'], f + '.passes')} of {num(s['attempts'], f + '.attempts')} |",
            f"| pass@1 (mean share of attempts passed) | {num(s['pass_at_1'], f + '.pass_at_1')} |",
            f"| pass^k (mean chance all k attempts pass) | {num(s['pass_hat_k'], f + '.pass_hat_k')} |",
            f"| Cases passing all k | {num(s['cases_all_pass'], f + '.cases_all_pass')} |"]
    if "median_seconds" in s:
        rows += [f"| Median seconds per turn | {num(s['median_seconds'], f + '.median_seconds')} |",
                 f"| p90 seconds per turn | {num(s['p90_seconds'], f + '.p90_seconds')} |",
                 f"| Replies flagged robotic (counted, not failed) | {num(s['robotic_replies'], f + '.robotic_replies')} |"]
    if key == "learning":
        for side in ("learning_off", "learning_on"):
            if s.get(side, {}).get("attempts"):
                q = s[side]
                rows.append(f"| {side.replace('_', ' ')}: passed | {num(q['passes'], f + '.' + side + '.passes')} "
                            f"of {num(q['attempts'], f + '.' + side + '.attempts')} |")
    rows += [f"| Wall time, s | {num(p.get('seconds'), f'parts.{key}.seconds')} |", ""]
    return rows


def _area_rows(p: dict, key: str, rel: str) -> list:
    rows = ["By area (cases added since the first pack, scored on their own):", "",
            "| Area | Cases | Passed attempts | pass^k | Cases passing all k |", "|---|---|---|---|---|"]
    for akey, alabel, _ in evidence.SUITE_AREAS:
        a = p["areas"].get(akey)
        if not a:
            continue
        af = f"parts.{key}.areas.{akey}"
        rows.append(f"| {alabel} | {_num(rel, a['cases'], af + '.cases')} | "
                    f"{_num(rel, a['passes'], af + '.passes')} of {_num(rel, a['attempts'], af + '.attempts')} | "
                    f"{_num(rel, a['pass_hat_k'], af + '.pass_hat_k')} | "
                    f"{_num(rel, a['cases_all_pass'], af + '.cases_all_pass')} |")
    rows.append("")
    return rows


def _case_rows(p: dict, bad: list, key: str, rel: str) -> list:
    show = p["cases"] if len(p["cases"]) <= 25 else bad
    rows = []
    if show:
        if show is bad and len(p["cases"]) > 25:
            rows += [f"Cases below k/k ({len(bad)}; the other {len(p['cases']) - len(bad)} passed every attempt):", ""]
        rows += ["| Case | Passed | pass^k |", "|---|---|---|"]
        for c in show:
            idx = p["cases"].index(c)
            score = f"{c['passes']}/{c['attempts']}"
            rows.append(f"| `{c['id']}` | {_num(rel, score, f'parts.{key}.cases[{idx}]')} | {_ln(rel, c['pass_hat_k'])} |")
        rows.append("")
    return rows


def _area_section(key: str, title: str, what: str, parts: dict, rel: str):
    """(lines, failing cases) for one AREAS entry."""
    p = parts.get(key, {"status": "skipped", "reason": "not in results file"})
    rows = [f"## {title}", "", what, ""]
    if p.get("status") != "ran":
        return rows + [f"**Not measured: {p.get('status')}** — {p.get('reason', 'no reason recorded')}", ""], []
    s = p["summary"]
    f = f"parts.{key}.summary"
    if key == "voice":
        return rows + _voice_rows(s, f, rel), []
    if key == "voice_stages":
        return rows + _voice_stage_rows(p, s, key, f, rel), []
    rows += _score_rows(p, s, key, f, rel)
    if p.get("areas"):
        rows += _area_rows(p, key, rel)
    bad = [c for c in p["cases"] if c["passes"] < c["attempts"]]
    return rows + _case_rows(p, bad, key, rel), [(title, c) for c in bad]


def _failure_rows(failures: list) -> list:
    rows = ["## Known failures", ""]
    if failures:
        rows += ["Every case that failed at least one attempt in this run, with the recorded reasons:", ""]
        for title, c in failures:
            rows.append(f"- **{title.split(' (')[0]}** `{c['id']}` — {c['passes']}/{c['attempts']}: "
                        + "; ".join(c["failures"]))
    else:
        rows.append("None recorded in the parts that ran.")
    rows.append("")
    return rows


def _diff_side(summary, link, keys):
    if summary is None:
        return "\u2014"
    return " / ".join(f"[{summary.get(k)}]({link})" for k in keys)


def _diff_table(prev: dict, data: dict, prel: str, rel: str) -> list:
    rows = []
    for label, o, n in evidence.diff_rows(prev, data):
        cells = [f"{_diff_side(o, prel, keys)} \u2192 {_diff_side(n, rel, keys)}"
                 for keys in (("cases",), ("passes", "attempts"), ("cases_all_pass",), ("pass_hat_k",))]
        change = ""
        if o and n and isinstance(o.get("pass_hat_k"), (int, float)) and isinstance(n.get("pass_hat_k"), (int, float)):
            d = round(n["pass_hat_k"] - o["pass_hat_k"], 3)
            change = "same" if d == 0 else f"{d:+g}"
        rows.append(f"| `{label}` | " + " | ".join(cells) + f" | {change} |")
    return rows


def _since_last_rows(data: dict, results_path: Path, doc_path: Path, rel: str) -> list:
    rows = ["## Since last run", ""]
    prev_path = previous(results_path)
    if prev_path is None:
        return rows + ["No earlier results file to compare with.", ""]
    prev = json.loads(prev_path.read_text(encoding="utf-8"))
    prel = _link(prev_path, doc_path.parent)
    pg = (prev.get("git") or {}).get("commit") or "?"
    rows += [f"Against [`demo/results/{prev_path.name}`]({prel}) (commit `{pg[:7]}`). "
             "Each cell is then \u2192 now; a dash means that run did not measure it. The "
             "prompt suite grew between the runs, so `suite` totals cover different case sets; "
             "`suite.same_cases` scores only the cases both runs have.", "",
             "| Eval | Cases | Passed attempts | Cases passing all k | pass^k | Change in pass^k |",
             "|---|---|---|---|---|---|"]
    return rows + _diff_table(prev, data, prel, rel) + [""]


def _claims_rows(voice_ran: bool) -> list:
    return ["## Measured vs claimed", "",
            "Measured here (numbers above):", "",
            "- Tool choice and reply checks on fixed prompts, repeated k times, on this laptop's local model.",
            "- Whether the unattended loop completes on synthetic observations and stays in scope.",
            "- Whether a learned routing lesson changes behaviour against the same prompts with learning off.",
            "- By suite area: multi-step requests through the planner, `look_at_this` called when "
            "pointed at text and left alone otherwise, fixture-vault search and study mode.",
            "- Speech synthesis and transcription time and word error rate on synthetic speech." if voice_ran
            else "- (Voice was not measured in this run.)",
            "",
            "Not measured here, so not claimed:", "",
            "- Accuracy on open-ended real use. The suites are small and hand-written; a pass means "
            "these checks held, not that every reply is good.",
            "- Real-room speech recognition. Synthetic speech is cleaner than a microphone.",
            "- End-to-end voice latency (wake word to spoken reply), except as far as the voice "
            "turn stages section above has numbers from real logged turns.",
            "- The `live` eval condition (replayed real history) is excluded because it uses private "
            "conversation data; it runs nightly outside this pack.",
            "- Reply quality beyond the deterministic checks: no LLM judge is used.",
            "- Desktop UI behaviour; that is `scripts/smoke_pet_chat.py`, which needs an interactive desktop.",
            "",
            "Reply text is deliberately not stored: the results file is public, and some suite "
            "cases answer from personal facts. Failure reasons are kept with file paths redacted.", ""]


def _reproduce_rows(model_name) -> list:
    return ["## Reproduce", "",
            "Windows, Python 3.12, [Ollama](https://ollama.com) running with the model pulled:", "",
            "```powershell",
            f"ollama pull {model_name or model_config.model('chat')}",  # what the run reported
            ".venv\\Scripts\\python.exe demo\\run_demo.py --rounds 3",
            "# fewer rounds, or without parts:  --rounds 1 --skip voice learning",
            "# voice models elsewhere:          --models-dir C:\\path\\to\\models",
            ".venv\\Scripts\\python.exe demo\\report.py            # re-render this page from the latest results",
            ".venv\\Scripts\\python.exe scripts\\run_checks.py     # offline regression gate, no model needed",
            "```", "",
            "Each part can also be run alone: `demo/suite_rounds.py`, "
            "`scripts/eval_dialogue_reliability.py`, `scripts/eval_standing_instructions.py`, "
            "`scripts/eval_adaptive_brain.py`, `scripts/eval_local_voice.py`, `demo/voice_stages.py`.", ""]


def render(data: dict, results_path: Path, doc_path: Path = DOC) -> str:
    rel = _link(results_path, doc_path.parent)
    parts = data.get("parts", {})
    ran = [k for k, _, _ in AREAS if parts.get(k, {}).get("status") == "ran"]
    not_ran = [k for k, _, _ in AREAS if k not in ran]
    L = ["# Denisse: measured evidence", "",
         f"_Generated by `demo/report.py` from [`demo/results/{results_path.name}`]({rel}). "
         "Do not edit by hand; re-run the commands at the end._", "",
         "## Summary", "", _summary_para(data, rel, ran, not_ran), ""]
    L += _machine_rows(data, rel)
    failures = []
    for key, title, what in AREAS:
        rows, bad = _area_section(key, title, what, parts, rel)
        L += rows
        failures += bad
    L += _failure_rows(failures)
    L += _since_last_rows(data, results_path, doc_path, rel)
    L += _claims_rows("voice" in ran)
    L += _reproduce_rows(data.get("machine", {}).get("model"))
    return "\n".join(L)


def write(results_path: Path, doc_path: Path = DOC) -> Path:
    data = json.loads(Path(results_path).read_text(encoding="utf-8"))
    doc_path.parent.mkdir(parents=True, exist_ok=True)
    doc_path.write_text(render(data, Path(results_path), doc_path), encoding="utf-8")
    return doc_path


if __name__ == "__main__":
    print(write(Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else latest()))
