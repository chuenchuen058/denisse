"""local_llm: the shared Ollama client. Fake calls only: no model, no server, no real cache dir."""
import copy
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import ollama  # noqa: E402

import local_llm  # noqa: E402

BASE = local_llm.config()


def cfg(**jobs):
    c = copy.deepcopy(BASE)
    c["jobs"] = jobs
    return c


def reply(text):
    return {"message": {"role": "assistant", "content": text}}


class FakeClient:
    """A stand-in that counts calls; `real` makes it look like the Ollama client to the cache."""

    def __init__(self, texts=None, real=False, errors=()):
        self.calls, self.texts, self.errors = [], list(texts or ["{}"]), list(errors)
        if real:
            self.__module__ = BASE["cache"]["real_client_module"] + "._client"

    def __call__(self, **kw):
        self.calls.append(kw)
        if self.errors:
            raise self.errors.pop(0)
        return reply(self.texts[min(len(self.calls), len(self.texts)) - 1])


def msgs(user="u"):
    return [{"role": "system", "content": "s"}, {"role": "user", "content": user}]


class SettingsTests(unittest.TestCase):
    def test_job_values_lay_over_defaults(self):
        c = cfg(j={"num_ctx": 2048, "_note": "ignored"})
        s = local_llm.settings("j", c)
        self.assertEqual(s["num_ctx"], 2048)
        self.assertNotIn("_note", s)
        self.assertEqual(local_llm.settings("other", c)["num_ctx"], BASE["defaults"]["num_ctx"])

    def test_num_ctx_used_only_when_the_prompt_fits(self):
        c = cfg(j={"num_ctx": 4096})
        d = c["defaults"]
        room = int((4096 - d["reply_tokens"]) * d["chars_per_token"])
        self.assertEqual(local_llm.num_ctx("j", 8192, room, c), 4096)
        self.assertEqual(local_llm.num_ctx("j", 8192, room + 100, c), 8192)
        self.assertEqual(local_llm.num_ctx("j", 8192, None, c), 4096)
        self.assertEqual(local_llm.num_ctx("none", 8192, 10, c), 8192)


class ChatTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        p = patch.dict(os.environ, {BASE["cache"]["dir_env"]: self.tmp.name})
        p.start()
        self.addCleanup(p.stop)
        os.environ.pop(BASE["cache"]["off_env"], None)

    def chat(self, c, call, job="j", **kw):
        kw.setdefault("model", "m:1b")
        kw.setdefault("messages", msgs())
        kw.setdefault("options", {"num_ctx": 8192, "temperature": 0.2})
        return local_llm.chat(job, call=call, cfg=c, sleep=lambda s: None, **kw)

    def test_job_context_and_keep_alive_replace_the_callers(self):
        call = FakeClient()
        self.chat(cfg(j={"num_ctx": 4096, "keep_alive": "1m"}), call, keep_alive="10m")
        self.assertEqual(call.calls[0]["options"]["num_ctx"], 4096)
        self.assertEqual(call.calls[0]["keep_alive"], "1m")

    def test_nothing_set_passes_the_call_through_unchanged(self):
        call = FakeClient()
        self.chat(cfg(), call, keep_alive="10m", think=False)
        self.assertEqual(call.calls[0]["options"], {"num_ctx": 8192, "temperature": 0.2})
        self.assertEqual(call.calls[0]["keep_alive"], "10m")
        self.assertIs(call.calls[0]["think"], False)
        self.assertNotIn("format", call.calls[0])

    def test_schema_goes_to_format(self):
        call = FakeClient()
        self.chat(cfg(), call, schema={"type": "object"})
        self.assertEqual(call.calls[0]["format"], {"type": "object"})
        call = FakeClient()
        self.chat(cfg(), call, schema={"type": "object"}, structured=False)
        self.assertNotIn("format", call.calls[0])

    def test_identical_real_calls_are_answered_from_the_cache(self):
        c, call = cfg(j={"cache": True}), FakeClient(["first", "second"], real=True)
        self.assertEqual(local_llm.content_of(self.chat(c, call)), "first")
        again = self.chat(c, call)
        self.assertEqual(local_llm.content_of(again), "first")
        self.assertTrue(again["cached"])
        self.assertEqual(len(call.calls), 1)
        self.chat(c, call, options={"num_ctx": 8192, "temperature": 0.7})  # a retry's tweak: not the same call
        self.chat(c, call, model="other:1b")
        self.chat(c, call, schema={"type": "object"})
        self.assertEqual(len(call.calls), 4)

    def test_fakes_and_the_bench_meter_are_never_cached(self):
        c, call = cfg(j={"cache": True}), FakeClient(real=False)
        self.chat(c, call)
        self.chat(c, call)
        self.assertEqual(len(call.calls), 2)
        self.assertEqual(list(Path(self.tmp.name).glob("*")), [])

    def test_invalid_replies_off_switch_and_expiry(self):
        c, call = cfg(j={"cache": True}), FakeClient(["no json", "{}"], real=True)
        self.chat(c, call, valid=lambda t: t.startswith("{"))
        self.chat(c, call, valid=lambda t: t.startswith("{"))
        self.assertEqual(len(call.calls), 2)  # the bad one was not kept
        with patch.dict(os.environ, {c["cache"]["off_env"]: "1"}):
            self.chat(c, call)
        self.assertEqual(len(call.calls), 3)
        self.chat(c, call)
        self.assertEqual(len(call.calls), 3)  # the "{}" was kept
        for f in Path(self.tmp.name).glob("*.json"):
            data = json.loads(f.read_text(encoding="utf-8"))
            data["t"] = time.time() - c["cache"]["ttl_s"] - 1
            f.write_text(json.dumps(data), encoding="utf-8")
        self.chat(c, call)
        self.assertEqual(len(call.calls), 4)

    def test_cache_job_off_by_default(self):
        call = FakeClient(real=True)
        self.chat(cfg(), call)
        self.chat(cfg(), call)
        self.assertEqual(len(call.calls), 2)

    def test_transport_failures_are_retried_with_backoff(self):
        waits = []
        c = cfg()
        call = FakeClient(errors=[ConnectionError("refused"), ollama.ResponseError("busy", 503)])
        local_llm.chat("j", call=call, cfg=c, sleep=waits.append, model="m", messages=msgs())
        self.assertEqual(len(call.calls), 3)
        r = c["retry"]
        self.assertEqual(waits, [r["backoff_s"], min(r["max_backoff_s"], r["backoff_s"] * r["factor"])])

    def test_model_and_request_errors_are_not_retried(self):
        for exc in (ollama.ResponseError("model not found", 404), ValueError("bad")):
            call = FakeClient(errors=[exc])
            with self.assertRaises(type(exc)):
                self.chat(cfg(), call)
            self.assertEqual(len(call.calls), 1)

    def test_retries_give_up_after_attempts(self):
        c = cfg()
        call = FakeClient(errors=[ConnectionError("x")] * (c["retry"]["attempts"] + 1))
        with self.assertRaises(ConnectionError):
            self.chat(c, call)
        self.assertEqual(len(call.calls), c["retry"]["attempts"])


class FakeLease:
    def __init__(self, holder_pid=None, free=True):
        self.holder_pid, self.free, self.acquired, self.released = holder_pid, free, 0, 0

    def info(self):
        return None if self.holder_pid is None else {"pid": self.holder_pid, "holder": "someone"}

    def acquire(self, wait_s=0):
        self.acquired += 1
        return self.free

    def release(self):
        self.released += 1


class LeaseTests(unittest.TestCase):
    def chat(self, lease, c):
        return local_llm.chat("j", call=FakeClient(), cfg=c, lease_factory=lambda: lease,
                              model="m", messages=msgs())

    def test_lease_taken_and_released_when_the_job_asks(self):
        lease = FakeLease()
        self.chat(lease, cfg(j={"lease": {"wait_s": 0}}))
        self.assertEqual((lease.acquired, lease.released), (1, 1))

    def test_busy_lease_is_a_failed_call(self):
        with self.assertRaises(local_llm.LeaseBusy):
            self.chat(FakeLease(holder_pid=-1, free=False), cfg(j={"lease": {"wait_s": 0}}))

    def test_own_process_lease_counts_as_held(self):
        lease = FakeLease(holder_pid=os.getpid(), free=False)
        self.chat(lease, cfg(j={"lease": {"wait_s": 0}}))
        self.assertEqual(lease.acquired, 0)

    def test_no_lease_by_default(self):
        lease = FakeLease(free=False)
        self.chat(lease, cfg())
        self.assertEqual(lease.acquired, 0)


class TutorTests(unittest.TestCase):
    """Don's calls go through local_llm under their routing job."""

    def test_tutor_call_and_chunks_follow_the_jobs_context(self):
        from tutor import conf, model
        c = cfg(**{model._M["route_jobs"]["consult"]: {"num_ctx": 4096}})
        seen = []

        def chat(**kw):
            seen.append(kw)
            return reply("{}")
        with patch.object(local_llm, "config", return_value=c), patch.object(conf, "num_ctx", return_value=8192), \
                patch("ollama.chat", chat), patch("model_routing.model_for", return_value="m:1b"):
            self.assertEqual(model.chunk_chars(), model.chunk_chars(8192))
            with model.job("consult"):
                self.assertEqual(model.chunk_chars(), model.chunk_chars(4096))
                model.ollama_call("s", "u", schema='{"a": "x"}')
            with model.job("teach"):
                model.ollama_call("s", "u")
        self.assertEqual([kw["options"]["num_ctx"] for kw in seen], [4096, 8192])
        self.assertIn("format", seen[0])


if __name__ == "__main__":
    unittest.main()
