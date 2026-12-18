"""Pins brain._built: its output must equal the original single-function
build, key for key, and each section helper must stay within the size limit.

The reference below is the original 106-line _built, kept verbatim as the
characterization oracle (compiled patterns compared by pattern and flags).

    python tests/test_brain_built.py
"""
import ast
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import brain

MAX_HELPER_LINES = 60


def reference_built(c: dict) -> dict:
    """The module values built from brain.json: every compiled pattern, word
    set and fixed reply the functions above use. Patterns are
    case-insensitive except those run on lower-cased text, the path
    patterns and news.strip_prefix_pattern, which match as written."""
    cs = 0  # case-sensitive
    nets, paths, ev, hon, cues, q, fq, lk = (c["reply_nets"], c["paths"], c["evidence"], c["honesty"],
                                             c["cues"], c["quick_replies"], c["file_query"], c["lookup"])
    name = brain._first_name()
    defs = brain._tool_definitions(c)
    return {
        "NUM_CTX": brain._env_int("DENISSE_NUM_CTX", c["limits"]["num_ctx"]),
        "MAX_TOOL_ROUNDS": brain._env_int("DENISSE_MAX_TOOL_ROUNDS", c["limits"]["max_tool_rounds"]),
        "_NAME": name,
        "_SECOND_PERSON": brain._second_person_rules(name, c["second_person"]),
        # the prompt and the tools
        "SYSTEM_PROMPT": brain._system_prompt(c["prompt"]),
        "TOOL_DEFINITIONS": defs,
        "_TOOL_NAMES": {d["function"]["name"] for d in defs if "_" in d["function"]["name"]},
        # reply nets
        "_TOOL_NARRATION": brain._rx(nets["tool_narration_pattern"]),
        "_TOOL_TALK": brain._rx(r"\b(?:" + "|".join(nets["tool_talk_patterns"]) + r")\b" if nets["tool_talk_patterns"] else ""),
        "_TOOL_LEAD_IN": brain._rx(nets["tool_lead_in_pattern"]),
        "_DIDNT_CATCH": brain._rx(nets["didnt_catch_patterns"]),
        "_WORD": brain._rx(nets["word_pattern"], cs),
        "_ROLE_PREFIX": brain._rx(nets["role_prefix_pattern"], cs),
        # weather and clock
        "_PLACE_FOLLOW_UP": brain._rx(c["weather"]["follow_up_place_pattern"]),
        "_NOT_A_PLACE": brain._rx(r"^(?:" + "|".join(c["weather"]["not_a_place"]) + ")$" if c["weather"]["not_a_place"] else ""),
        "_WEATHER_DATA": brain._rx(c["weather"]["data_patterns"]),
        "_WEATHER_LINE": brain._rx(c["weather"]["line_patterns"]),
        "_CLOCK_CLAIM": brain._clock_claim(c["clock"]),
        # paths
        "_WIN_PATH": brain._rx(paths["windows_path_pattern"], cs),
        "_PATH_ASK": paths["ask"],
        "_WANTS_PATH": brain._rx(paths["wants_path_patterns"]),
        "_PATH_YES": brain._rx(paths["yes_pattern"]),
        "_SEARCH_MISS": brain._rx(paths["search_miss_pattern"], cs),
        "_ANY_PATH": brain._rx(paths["any_path_pattern"], cs),
        # notes and dates
        "_NOTES_HEADER": brain._rx(c["notes"]["header_pattern"], re.MULTILINE),
        "_ASKS_DUE": brain._rx(c["notes"]["asks_due_pattern"]),
        "_DUE_YEAR": brain._rx(c["notes"]["due_year_pattern"]),
        "_YEAR": brain._rx(c["notes"]["year_pattern"], cs),
        "_DUE_WORDS": brain._rx(r"\d+|\b(?:" + "|".join(c["dates"]["due_words"]) + ")" if c["dates"]["due_words"] else r"\d+"),
        "_DUE_ALIAS": {a["said"]: a["means"] for a in c["dates"]["due_aliases"]},
        "_DUE_ALWAYS": set(c["dates"]["always_allowed"]),
        # tasks
        "_DEADLINE_ONLY": brain._rx(c["tasks"]["deadline_only_pattern"]),
        "_TASK_WORD": brain._rx(c["tasks"]["content_word_pattern"], cs),
        "_TASK_STOP": set(c["tasks"]["content_stop_words"]),
        # news
        "_NEWS_HEAD": brain._rx(c["news"]["head_pattern"]),
        "_NEWS_STRIP": brain._rx(c["news"]["strip_prefix_pattern"], cs),
        "_NEWS_WORD": brain._rx(c["news"]["word_pattern"], cs),
        # honesty
        "UNCONFIRMED_REPLY": hon["unconfirmed_reply"],
        "FAILED_REPLY": hon["failed_reply"],
        "_CLAIM_NEEDS": [(brain._rx(n["pattern"]), set(n["tools"])) for n in hon["claim_needs"]],
        "_SET_FOR": brain._rx(hon["set_for_pattern"]),
        "_DELETE_CLAIM": brain._rx(hon["delete_claim_pattern"]),
        "_NEGATED_BEFORE": brain._rx(hon["negated_before_pattern"], cs),
        "_DELETE_TOOLS": set(hon["delete_tools"]),
        "_STATE_TOOLS": tuple(hon["state_tools"]),
        # evidence and lookups
        "_NO_EVIDENCE": brain._rx(ev["no_evidence_pattern"], cs),
        "_FOUND_NOTHING": brain._rx(r"^(?:" + "|".join(ev["found_nothing_patterns"]) + ")" if ev["found_nothing_patterns"] else ""),
        "_RECOVERY_SOURCES": {s["tool"]: tuple(s["then"]) for s in ev["recovery_sources"]},
        "_LOOKUP_FILLER": set(ev["lookup_filler"]),
        "_LOOKUP_WORD": brain._rx(ev["word_pattern"], cs),
        "_SAYS_NOTHING": brain._rx(ev["says_nothing_patterns"]),
        "_LOOKUP_WHERE": {w["tool"]: (w, brain._rx(w["unreachable_pattern"]) if w["unreachable_pattern"] else None)
                          for w in lk["where"]},
        "_VAULT_ACCESS_DENIAL": brain._rx(c["vault_denial_patterns"]),
        "_FILE_ABSENCE": brain._rx(c["file_absence_patterns"]),
        # requests answered before the model
        "_NEWS_OFF": brain._rx(cues["news_off_pattern"]),
        "_SELF_MODEL": brain._rx(cues["self_model_patterns"]),
        "_BRIEFING": brain._rx(cues["briefing_patterns"]),
        "_PLAN_STUDY": brain._rx(cues["plan_study_patterns"]),
        "_WATCHLIST_BRIEF": brain._rx(cues["watchlist_brief_pattern"]),
        "_WATCHLIST_SHOW": brain._rx(cues["watchlist_show_pattern"]),
        "_STUDY_BRIEF": brain._study_brief_cue(cues),
        "_FOLLOW_ON": brain._rx(cues["follow_on_pattern"]),
        "_PLAN_YES": brain._rx(cues["plan_yes_pattern"]),
        "_ACK": brain._rx(cues["ack_pattern"]),
        "_DONE_WORD": brain._rx(cues["done_word_pattern"]),
        "_STYLE_NOTE_EXCLUDES": brain._rx(cues["style_note_excludes_pattern"]),
        "_VAULT_QUERIES": [([brain._rx(p, cs) for p in v["all_of_patterns"]], v["query"]) for v in cues["vault_queries"]],
        "_FEEDBACK_COMMANDS": {f["command"].lower(): f["reply"] for f in c["text"]["feedback_commands"]},
        # quick replies
        "_GREETING": brain._rx(q["greeting_pattern"]),
        "_THANKS": brain._rx(q["thanks_pattern"]),
        "_PLAIN_ACK": brain._rx(q["ack_pattern"]),
        "_NEVER_MIND": brain._rx(q["never_mind_pattern"]),
        "_DAY_PART": brain._rx(q["day_part_pattern"]),
        "_VERIFY_CLAIM": brain._rx(cues["verify_claim_pattern"]),
        "_PROMISE": brain._rx(cues["promise_pattern"]),
        # file query and skills
        "_FILE_PATH_GIVEN": brain._rx(fq["path_pattern"], cs),
        "_FILE_NAMED": [brain._rx(p, cs) for p in fq["named_patterns"]],
        "_FILE_WORD": brain._rx(fq["word_pattern"], cs),
        "_FILE_QUERY_STOP": set(fq["stop_words"]),
        "_GENERIC_SKILL_WORDS": set(c["skills"]["generic_words"]),
        "_SKILL_STRIP": brain._rx(c["skills"]["strip_prefix_pattern"]),
    }


def _norm(v):
    if isinstance(v, re.Pattern):
        return ("rx", v.pattern, v.flags)
    if callable(v):
        return ("fn", v.__qualname__)
    if isinstance(v, dict):
        return {k: _norm(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_norm(x) for x in v]
    if isinstance(v, (set, frozenset)):
        return sorted(repr(_norm(x)) for x in v)
    return v


class BuiltMatchesReference(unittest.TestCase):
    def test_same_keys(self):
        self.assertEqual(set(brain._built(brain.CONFIG)), set(reference_built(brain.CONFIG)))

    def test_every_value_is_identical(self):
        new, old = brain._built(brain.CONFIG), reference_built(brain.CONFIG)
        for key in old:
            with self.subTest(key=key):
                self.assertEqual(_norm(new[key]), _norm(old[key]))

    def test_key_order_is_unchanged(self):
        self.assertEqual(list(brain._built(brain.CONFIG)), list(reference_built(brain.CONFIG)))

    def test_module_values_are_the_built_ones(self):
        for key, value in brain._built(brain.CONFIG).items():
            self.assertEqual(_norm(getattr(brain, key)), _norm(value), key)


class BuiltIsSplit(unittest.TestCase):
    def test_built_and_its_helpers_are_within_the_limit(self):
        tree = ast.parse((ROOT / "brain.py").read_text(encoding="utf-8"))
        sizes = {n.name: n.end_lineno - n.lineno + 1 for n in ast.walk(tree)
                 if isinstance(n, ast.FunctionDef) and n.name.startswith("_built")}
        self.assertIn("_built", sizes)
        self.assertGreater(len(sizes), 1, "_built has no named helpers")
        for name, n in sizes.items():
            self.assertLessEqual(n, MAX_HELPER_LINES, name)


if __name__ == "__main__":
    unittest.main()
