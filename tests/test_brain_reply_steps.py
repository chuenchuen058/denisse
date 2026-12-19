"""Branch tests for the helpers split out of Brain._check_final_reply and
Brain._plain_reply_step, and a size guard on the two parents.

No model calls: the model-retry helper is only exercised on paths that never
reach local_llm, and the regexes the code consults are patched so the tests
do not depend on the wording in the config files.

    python tests/test_brain_reply_steps.py
"""
import ast
import re
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import brain

MAX_LINES = 80


def turn(**kw):
    base = dict(messages=[], latest_user="", file_request=False, tool_outputs={},
                successful_tools=set(), blocked_after=set(), intent_text="",
                full_messages=[{"role": "system", "content": "s"}], last_round=False,
                offered_names=set(), file_lookup_request=False, request_text="",
                request_groups=(), turn_results=[], last_tool_result="",
                completion_attempted=False, search_forced=False, vault_forced=False,
                catch_retried=False, honesty_nudged=False, news_result="")
    base.update(kw)
    return SimpleNamespace(**base)


def new_brain():
    b = brain.Brain.__new__(brain.Brain)
    b._last_paths = None
    return b


def retry_plain_reply(b, t, fake_call, text):
    """The three retry steps _plain_reply_step runs, in its order."""
    text = b._retry_didnt_catch(t, text, fake_call)
    text = b._retry_tool_talk(t, text, fake_call)
    return b._retry_looked_text(t, text, fake_call)


class Sizes(unittest.TestCase):
    def test_the_two_parents_and_their_helpers_are_small(self):
        tree = ast.parse((ROOT / "brain.py").read_text(encoding="utf8"))
        names = {"_check_final_reply", "_plain_reply_step", "_check_file_claims",
                 "_check_state_claims", "_check_must_mention", "_check_task_claims",
                 "_check_vault_claims", "_forced_lookup_call", "_retry_didnt_catch",
                 "_retry_tool_talk", "_retry_looked_text", "_check_done_claims"}
        found = {n.name: n.end_lineno - n.lineno + 1 for n in ast.walk(tree)
                 if isinstance(n, ast.FunctionDef) and n.name in names}
        self.assertEqual(set(found), names)
        for name, size in found.items():
            self.assertLessEqual(size, MAX_LINES, name)


class CheckFileClaims(unittest.TestCase):
    def test_not_a_file_request_is_untouched(self):
        t = turn()
        self.assertEqual(new_brain()._check_file_claims(t, "hello"), "hello")

    def test_absence_claim_is_replaced_by_the_lookup_when_found(self):
        t = turn(file_request=True, tool_outputs={"find_files": "Found 1 match: C:\\a.pdf"})
        with mock.patch.object(brain, "_FILE_ABSENCE", re.compile("nothing")):
            out = new_brain()._check_file_claims(t, "I found nothing")
        self.assertEqual(out, "Found 1 match: C:\\a.pdf")

    def test_absence_claim_over_no_matches_adds_the_searched_folders_note(self):
        t = turn(file_request=True, tool_outputs={"find_files": "No files matching x"})
        with mock.patch.object(brain, "_FILE_ABSENCE", re.compile("nothing")):
            out = new_brain()._check_file_claims(t, "I found nothing")
        self.assertEqual(out, "No files matching x" + brain.CONFIG["text"]["only_searched_folders"])

    def test_absence_claim_with_no_lookup_says_the_lookup_was_incomplete(self):
        t = turn(file_request=True)
        with mock.patch.object(brain, "_FILE_ABSENCE", re.compile("nothing")):
            out = new_brain()._check_file_claims(t, "I found nothing")
        self.assertEqual(out, brain.CONFIG["text"]["lookup_incomplete"])

    def test_reply_missing_the_found_paths_gets_them_appended(self):
        t = turn(file_request=True, tool_outputs={"find_files": "Found 1 match: C:\\docs\\a.pdf"})
        out = new_brain()._check_file_claims(t, "Here you go")
        self.assertIn("C:\\docs\\a.pdf", out)
        self.assertTrue(out.startswith("Here you go"))

    def test_an_invented_path_is_replaced_by_the_lookup(self):
        t = turn(file_request=True, tool_outputs={"find_files": "Found 1 match: C:\\docs\\a.pdf"})
        with mock.patch.object(brain, "_known_document_path", return_value=False):
            out = new_brain()._check_file_claims(t, "Open C:\\fake\\b.pdf")
        self.assertEqual(out, "Found 1 match: C:\\docs\\a.pdf")

    def test_an_invented_path_with_a_launched_app_uses_the_app_result(self):
        t = turn(file_request=True, successful_tools={"open_application"},
                 tool_outputs={"open_application": "Opened it."})
        with mock.patch.object(brain, "_known_document_path", return_value=False):
            out = new_brain()._check_file_claims(t, "Open C:\\fake\\b.pdf")
        self.assertEqual(out, "Opened it.")


class CheckVaultClaims(unittest.TestCase):
    def test_no_vault_result_is_untouched(self):
        self.assertEqual(new_brain()._check_vault_claims(turn(), "hi"), "hi")

    def test_dated_context_result_replaces_the_reply(self):
        res = "From your notes (dated context):\n\nstuff"
        t = turn(tool_outputs={"search_vault": res})
        self.assertEqual(new_brain()._check_vault_claims(t, "my summary"), res)

    def test_access_denial_is_replaced_by_the_excerpt(self):
        res = "From your notes:\n\nthe excerpt"
        t = turn(tool_outputs={"search_vault": res})
        with mock.patch.object(brain, "_VAULT_ACCESS_DENIAL", re.compile("cannot")):
            out = new_brain()._check_vault_claims(t, "I cannot see them")
        self.assertEqual(out, brain.CONFIG["notes"]["found"] + "the excerpt")

    def test_a_single_due_year_is_added_when_the_reply_omits_it(self):
        res = "From your notes:\n\ndue 2027"
        t = turn(tool_outputs={"search_vault": res}, latest_user="when is it due")
        with mock.patch.object(brain, "_ASKS_DUE", re.compile("due")), \
             mock.patch.object(brain, "_DUE_YEAR", re.compile(r"\b(2027)\b")), \
             mock.patch.object(brain, "_YEAR", re.compile(r"\b(20\d\d)\b")):
            out = new_brain()._check_vault_claims(t, "Soon.")
        self.assertIn("2027", out)

    def test_a_year_already_in_the_reply_is_not_added_again(self):
        res = "From your notes:\n\ndue 2027"
        t = turn(tool_outputs={"search_vault": res}, latest_user="when is it due")
        with mock.patch.object(brain, "_ASKS_DUE", re.compile("due")), \
             mock.patch.object(brain, "_DUE_YEAR", re.compile(r"\b(2027)\b")), \
             mock.patch.object(brain, "_YEAR", re.compile(r"\b(20\d\d)\b")):
            self.assertEqual(new_brain()._check_vault_claims(t, "In 2027."), "In 2027.")


class CheckStateAndTaskClaims(unittest.TestCase):
    def test_nothing_ran_leaves_the_reply_alone(self):
        b = new_brain()
        self.assertEqual(b._check_state_claims(turn(), "hi"), "hi")
        self.assertEqual(b._check_task_claims(turn(), "hi"), "hi")
        self.assertEqual(b._check_must_mention(turn(), "hi"), "hi")

    def test_a_task_list_the_reply_ignores_is_put_back(self):
        t = turn(tool_outputs={"list_tasks": "- buy milk"}, successful_tools={"list_tasks"})
        with mock.patch.object(brain, "_has_task_content", return_value=False):
            self.assertEqual(new_brain()._check_state_claims(t, "x"), "x")
            self.assertEqual(new_brain()._check_task_claims(t, "x"), "- buy milk")

    def test_a_confirmed_add_is_restated_when_the_reply_drops_it(self):
        t = turn(tool_outputs={"add_task": "Added: buy milk"}, successful_tools={"add_task"})
        with mock.patch.object(brain, "_has_task_content", return_value=False), \
             mock.patch.object(brain, "_task_sentence", return_value="SENTENCE"):
            self.assertEqual(new_brain()._check_task_claims(t, "ok"), "SENTENCE")

    def test_a_state_result_that_confirms_nothing_overrides_a_done_claim(self):
        name = next(iter(brain._STATE_TOOLS))
        t = turn(tool_outputs={name: "Error: nothing"}, successful_tools=set())
        with mock.patch.object(brain, "_confirms_nothing", return_value=True), \
             mock.patch.object(brain, "_CLAIMS_DONE", re.compile("done")), \
             mock.patch.object(brain, "_own_words", return_value="OWN"):
            self.assertEqual(new_brain()._check_state_claims(t, "all done"), "OWN")

    def test_must_mention_missing_prepends_the_tool_sentence_for_a_read(self):
        t = turn(tool_outputs={"tool_x": "result"}, successful_tools={"tool_x"})
        meta = {"reply_must_mention": "MENTION", "fallback_reply": "OWN"}
        with mock.patch.object(brain.tool_policy, "tool", return_value=meta), \
             mock.patch.object(brain.tool_policy, "side_effect", return_value="read"):
            out = new_brain()._check_must_mention(t, "something else")
        self.assertEqual(out, "OWN something else")

    def test_must_mention_missing_replaces_the_reply_for_a_change(self):
        t = turn(tool_outputs={"tool_x": "result"}, successful_tools={"tool_x"})
        meta = {"reply_must_mention": "MENTION", "fallback_reply": "OWN"}
        with mock.patch.object(brain.tool_policy, "tool", return_value=meta), \
             mock.patch.object(brain.tool_policy, "side_effect", return_value="write"):
            self.assertEqual(new_brain()._check_must_mention(t, "other"), "OWN")

    def test_must_mention_present_leaves_the_reply(self):
        t = turn(tool_outputs={"tool_x": "result"}, successful_tools={"tool_x"})
        meta = {"reply_must_mention": "MENTION", "fallback_reply": "OWN"}
        with mock.patch.object(brain.tool_policy, "tool", return_value=meta):
            self.assertEqual(new_brain()._check_must_mention(t, "a MENTION b"), "a MENTION b")


class CheckFinalReply(unittest.TestCase):
    def test_unfetched_weather_and_clock_are_corrected_and_paths_remembered(self):
        t = turn(latest_user="hi")
        with mock.patch.object(brain, "_strip_unfetched_weather", return_value="W") as w, \
             mock.patch.object(brain, "_correct_unfetched_clock", return_value="C") as c, \
             mock.patch.object(brain, "_tidy_reply", return_value=("T", ["p"])):
            b = new_brain()
            self.assertEqual(b._check_final_reply(t, "hi"), "T")
        w.assert_called_once()
        c.assert_called_once()
        self.assertEqual(b._last_paths, ["p"])

    def test_brain_location_result_is_the_reply_and_skips_the_weather_strip(self):
        t = turn(successful_tools={"get_brain_location", "get_weather", "get_current_time"},
                 tool_outputs={"get_brain_location": "LOC"})
        with mock.patch.object(brain, "_tidy_reply", return_value=("LOC", [])):
            b = new_brain()
            self.assertEqual(b._check_final_reply(t, "model words"), "LOC")
        self.assertIsNone(b._last_paths)


class ForcedToolCall(unittest.TestCase):
    def test_an_existing_call_is_kept(self):
        call = {"name": "x", "arguments": {}}
        self.assertIs(new_brain()._forced_lookup_call(turn(), call), call)

    def test_nothing_to_force_returns_none(self):
        with mock.patch.object(brain, "_vault_query", return_value=None), \
             mock.patch.object(brain, "_weather_place", return_value=None):
            self.assertIsNone(new_brain()._forced_lookup_call(turn(), None))

    def test_a_single_verified_document_is_opened(self):
        t = turn(file_request=True, request_text="open it",
                 tool_outputs={"find_files": "Found 1 match\nC:\\a.pdf"})
        with mock.patch.object(brain, "_OPEN_DOCUMENT_REQUEST", re.compile("open")), \
             mock.patch.object(brain, "_vault_query", return_value=None), \
             mock.patch.object(brain, "_weather_place", return_value=None):
            call = new_brain()._forced_lookup_call(t, None)
        self.assertEqual(call["name"], "open_application")
        self.assertTrue(t.completion_attempted)

    def test_a_file_lookup_without_a_search_forces_find_files_once(self):
        t = turn(file_lookup_request=True, request_text="find passport")
        with mock.patch.object(brain, "_file_query", return_value="passport"), \
             mock.patch.object(brain, "_vault_query", return_value=None), \
             mock.patch.object(brain, "_weather_place", return_value=None):
            call = new_brain()._forced_lookup_call(t, None)
        self.assertEqual(call, {"name": "find_files", "arguments": {"query": "passport"}})
        self.assertTrue(t.search_forced)

    def test_the_last_round_forces_nothing(self):
        t = turn(file_lookup_request=True, last_round=True, offered_names={"search_vault", "get_weather"})
        with mock.patch.object(brain, "_file_query", return_value="q"), \
             mock.patch.object(brain, "_vault_query", return_value="v"), \
             mock.patch.object(brain, "_weather_place", return_value="Rome"):
            self.assertIsNone(new_brain()._forced_lookup_call(t, None))

    def test_vault_question_forces_search_vault(self):
        t = turn(offered_names={"search_vault"})
        with mock.patch.object(brain, "_vault_query", return_value="internships"), \
             mock.patch.object(brain, "_weather_place", return_value=None):
            call = new_brain()._forced_lookup_call(t, None)
        self.assertEqual(call["name"], "search_vault")
        self.assertTrue(t.vault_forced)

    def test_weather_follow_up_forces_get_weather(self):
        t = turn(offered_names={"get_weather"})
        with mock.patch.object(brain, "_vault_query", return_value=None), \
             mock.patch.object(brain, "_weather_place", return_value="Rome"):
            call = new_brain()._forced_lookup_call(t, None)
        self.assertEqual(call, {"name": "get_weather", "arguments": {"location": "Rome"}})


class RetryPlainReply(unittest.TestCase):
    def run_retry(self, t, fake_call, text):
        with mock.patch.object(brain.local_llm, "chat") as chat:
            out = retry_plain_reply(new_brain(), t, fake_call, text)
        return out, chat

    def test_a_forced_call_skips_every_retry(self):
        out, chat = self.run_retry(turn(), {"name": "x"}, "words")
        self.assertEqual(out, "words")
        chat.assert_not_called()

    def test_plain_text_goes_through_the_tool_talk_strip(self):
        with mock.patch.object(brain, "_strip_tool_talk", return_value="stripped"), \
             mock.patch.object(brain, "_DIDNT_CATCH", re.compile("NEVER_MATCHES_ZZ")), \
             mock.patch.object(brain, "_TOOL_NARRATION", re.compile("NEVER_MATCHES_ZZ")):
            out, chat = self.run_retry(turn(), None, "words")
        self.assertEqual(out, "stripped")
        chat.assert_not_called()

    def test_tool_narration_is_replaced_by_a_usable_retry(self):
        reply = {"message": {"content": "No worries."}}
        with mock.patch.object(brain, "_TOOL_NARRATION", re.compile("I will call")), \
             mock.patch.object(brain, "_DIDNT_CATCH", re.compile("NEVER_MATCHES_ZZ")), \
             mock.patch.object(brain.local_llm, "chat", return_value=reply):
            out = retry_plain_reply(new_brain(), turn(), None, "I will call a tool")
        self.assertEqual(out, "No worries.")

    def test_a_retry_that_is_still_narration_is_not_kept(self):
        reply = {"message": {"content": "I will call again"}}
        with mock.patch.object(brain, "_TOOL_NARRATION", re.compile("I will call")), \
             mock.patch.object(brain, "_DIDNT_CATCH", re.compile("NEVER_MATCHES_ZZ")), \
             mock.patch.object(brain.local_llm, "chat", return_value=reply):
            out = retry_plain_reply(new_brain(), turn(), None, "I will call a tool")
        self.assertEqual(out, "I will call a tool")

    def test_a_didnt_catch_reply_is_retried_once_without_history(self):
        t = turn(latest_user="hello there")
        reply = {"message": {"content": "Hi!"}}
        with mock.patch.object(brain, "_DIDNT_CATCH", re.compile("catch")), \
             mock.patch.object(brain, "_TOOL_NARRATION", re.compile("NEVER_MATCHES_ZZ")), \
             mock.patch.object(brain, "_clear_message", return_value=True), \
             mock.patch.object(brain, "_style_examples", return_value=[]), \
             mock.patch.object(brain.local_llm, "chat", return_value=reply):
            out = retry_plain_reply(new_brain(), t, None, "I didn't catch that")
        self.assertEqual(out, "Hi!")
        self.assertTrue(t.catch_retried)

    def test_news_reply_without_headlines_is_replaced(self):
        t = turn(news_result="NEWS")
        with mock.patch.object(brain, "_has_news_content", return_value=False), \
             mock.patch.object(brain, "_speak_headlines", return_value="HEADLINES"), \
             mock.patch.object(brain, "_DIDNT_CATCH", re.compile("NEVER_MATCHES_ZZ")), \
             mock.patch.object(brain, "_TOOL_NARRATION", re.compile("NEVER_MATCHES_ZZ")), \
             mock.patch.object(brain, "_strip_tool_talk", side_effect=lambda x: x):
            out, _ = self.run_retry(t, None, "words")
        self.assertEqual(out, "HEADLINES")

    def test_a_describing_reply_over_looked_text_is_retried(self):
        t = turn(successful_tools={"look_at_this"}, tool_outputs={"look_at_this": "raw"})
        reply = {"message": {"content": "uses it"}}
        with mock.patch.object(brain, "_looked_text", return_value="LOOKED"), \
             mock.patch.object(brain, "_uses_looked_text", side_effect=lambda r, l: r == "uses it"), \
             mock.patch.object(brain, "_DIDNT_CATCH", re.compile("NEVER_MATCHES_ZZ")), \
             mock.patch.object(brain, "_TOOL_NARRATION", re.compile("NEVER_MATCHES_ZZ")), \
             mock.patch.object(brain, "_strip_tool_talk", side_effect=lambda x: x), \
             mock.patch.object(brain.local_llm, "chat", return_value=reply):
            out = retry_plain_reply(new_brain(), t, None, "looks like text")
        self.assertEqual(out, "uses it")


class CheckDoneClaim(unittest.TestCase):
    def check(self, t, fake_call, text):
        with mock.patch.object(brain, "_CLAIMS_DONE", re.compile("done", re.I)), \
             mock.patch.object(brain, "_claim_without_its_tool", return_value=False), \
             mock.patch.object(brain, "UNCONFIRMED_REPLY", "UNCONFIRMED"), \
             mock.patch.object(brain, "FAILED_REPLY", "FAILED"):
            return new_brain()._check_done_claims(t, text, fake_call)

    def test_no_claim_passes_through(self):
        self.assertEqual(self.check(turn(), None, "hello"), ("hello", False))

    def test_a_forced_call_is_never_judged(self):
        self.assertEqual(self.check(turn(), {"name": "x"}, "Done."), ("Done.", False))

    def test_first_false_claim_nudges_and_records_it_for_this_call_only(self):
        t = turn()
        text, nudged = self.check(t, None, "Done.")
        self.assertTrue(nudged)
        self.assertTrue(t.honesty_nudged)
        self.assertEqual(t.full_messages[-1]["role"], "system")
        self.assertEqual(t.messages, [])

    def test_a_nudge_with_results_names_them(self):
        t = turn(turn_results=["Error: boom"], successful_tools=set())
        _, nudged = self.check(t, None, "Done.")
        self.assertTrue(nudged)
        self.assertIn("Error: boom", t.full_messages[-1]["content"])

    def test_a_wrong_tool_claim_names_the_tools_that_ran(self):
        t = turn(turn_results=["ok"], successful_tools={"calculate"})
        with mock.patch.object(brain, "_CLAIMS_DONE", re.compile("NEVER_MATCHES_ZZ")), \
             mock.patch.object(brain, "_claim_without_its_tool", return_value=True), \
             mock.patch.object(brain.tool_router, "MUTATING_TOOLS", {"calculate"}):
            _, nudged = new_brain()._check_done_claims(t, "Timer set", None)
        self.assertTrue(nudged)
        self.assertIn("calculate", t.full_messages[-1]["content"])

    def test_second_claim_over_only_errors_becomes_the_failed_reply(self):
        t = turn(honesty_nudged=True, turn_results=["Error: x"])
        with mock.patch.object(brain, "_confirms_nothing", return_value=True):
            self.assertEqual(self.check(t, None, "Done."), ("FAILED", False))

    def test_second_claim_otherwise_becomes_the_unconfirmed_reply(self):
        t = turn(honesty_nudged=True)
        self.assertEqual(self.check(t, None, "Done."), ("UNCONFIRMED", False))

    def test_last_round_never_nudges(self):
        t = turn(last_round=True)
        self.assertEqual(self.check(t, None, "Done."), ("UNCONFIRMED", False))


class PlainReplyStep(unittest.TestCase):
    def step(self, b, t, content="hello"):
        with mock.patch.object(b, "_forced_lookup_call", return_value=None) as _f:
            return _f, b._plain_reply_step(t, {"content": content})

    def test_a_clean_reply_is_done_and_appended(self):
        b, t = new_brain(), turn()
        with mock.patch.object(b, "_retry_didnt_catch", side_effect=lambda t, x, f: x), \
             mock.patch.object(b, "_retry_tool_talk", side_effect=lambda t, x, f: x), \
             mock.patch.object(b, "_retry_looked_text", side_effect=lambda t, x, f: x), \
             mock.patch.object(b, "_check_done_claims", side_effect=lambda t, x, f: (x, False)), \
             mock.patch.object(b, "_check_final_reply", side_effect=lambda t, x: x + "!"):
            _, out = self.step(b, t)
        self.assertEqual(out, ("done", "hello!"))
        self.assertEqual(t.messages, [{"role": "assistant", "content": "hello!"}])

    def test_a_nudge_is_returned_without_recording_the_reply(self):
        b, t = new_brain(), turn()
        with mock.patch.object(b, "_retry_didnt_catch", side_effect=lambda t, x, f: x), \
             mock.patch.object(b, "_retry_tool_talk", side_effect=lambda t, x, f: x), \
             mock.patch.object(b, "_retry_looked_text", side_effect=lambda t, x, f: x), \
             mock.patch.object(b, "_check_done_claims", return_value=("hello", True)):
            _, out = self.step(b, t)
        self.assertEqual(out, ("nudge", None))
        self.assertEqual(t.messages, [])

    def test_a_forced_call_is_returned_as_a_call(self):
        b, t = new_brain(), turn()
        call = {"name": "find_files", "arguments": {}}
        with mock.patch.object(b, "_forced_lookup_call", return_value=call), \
             mock.patch.object(b, "_retry_didnt_catch", side_effect=lambda t, x, f: x), \
             mock.patch.object(b, "_retry_tool_talk", side_effect=lambda t, x, f: x), \
             mock.patch.object(b, "_retry_looked_text", side_effect=lambda t, x, f: x), \
             mock.patch.object(b, "_check_done_claims", side_effect=lambda t, x, f: (x, False)):
            out = b._plain_reply_step(t, {"content": "hello"})
        self.assertEqual(out, ("call", call))
        self.assertEqual(t.messages, [])


if __name__ == "__main__":
    unittest.main()
