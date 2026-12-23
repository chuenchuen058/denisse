"""local_llm.py: the one path every local model call takes (10 Nov 2026 Ollama wedge).

Fakes throughout: no Ollama, no real lease file, no process is killed or started.

    .venv\\Scripts\\python.exe -m unittest scripts.test_local_llm -v
"""
import datetime as dt
import io
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import local_llm  # noqa: E402


def cfg(**over):
    c = local_llm.config()
    for k, v in over.items():
        c[k] = {**c[k], **v} if isinstance(v, dict) and isinstance(c.get(k), dict) else v
    return c


class FakeLease:
    """GpuLease's four methods, over a dict instead of a file."""

    def __init__(self, held_by=None, frees=True):
        self.held_by, self.frees = held_by, frees
        self.acquired = self.released = 0
        self.waits = []

    def info(self):
        return self.held_by

    def acquire(self, wait_s=0, poll_s=None):
        self.waits.append(wait_s)
        if self.held_by is not None and not self.frees:
            return False
        self.held_by = {"pid": -1, "holder": "us"}
        self.acquired += 1
        return True

    def release(self):
        self.released += 1
        self.held_by = None


def opener_for(ps=None, error=None):
    """A urlopen stand-in for /api/ps."""
    def opener(url, timeout=None):
        if error is not None:
            raise error
        m = mock.MagicMock()
        m.__enter__.return_value = io.BytesIO(json.dumps(ps or {"models": []}).encode())
        return m
    return opener


def ago(seconds):
    return (dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=seconds)).isoformat().replace("+00:00", "Z")


class OneContext(unittest.TestCase):
    def test_a_callers_num_ctx_is_replaced_by_the_models_one_value(self):
        c = cfg(num_ctx_by_model={"tiny:1b": 2048})
        with mock.patch.dict(os.environ, {c["context"]["env"]: "8192"}):
            self.assertEqual(local_llm.options("big:8b", {"num_ctx": 4096}, cfg=c)["num_ctx"], 8192)
            self.assertEqual(local_llm.options("big:8b", None, cfg=c)["num_ctx"], 8192)
            self.assertEqual(local_llm.options("tiny:1b", {"num_ctx": 8192}, cfg=c)["num_ctx"], 2048)

    def test_every_reply_is_capped(self):
        c = cfg(num_predict=100, num_predict_max=300)
        self.assertEqual(local_llm.options("m", {}, cfg=c)["num_predict"], 100)
        self.assertEqual(local_llm.options("m", {"num_predict": 50}, cfg=c)["num_predict"], 50)
        self.assertEqual(local_llm.options("m", {"num_predict": 10_000}, cfg=c)["num_predict"], 300)
        self.assertEqual(local_llm.options("m", {"num_predict": -1}, cfg=c)["num_predict"], 100)

    def test_embedding_options_are_left_alone(self):
        self.assertEqual(local_llm.options("embedder", {"x": 1}, kind="embed"), {"x": 1})

    def test_a_prompt_too_long_for_the_context_is_flagged(self):
        c = cfg(chars_per_token=2.5)
        opts = {"num_ctx": 1000, "num_predict": 200}
        self.assertIsNone(local_llm.too_long({"messages": [{"content": "x" * 1000}]}, opts, c))
        self.assertIn("> 800", local_llm.too_long({"messages": [{"content": "x" * 5000}]}, opts, c))

    def test_fakes_still_see_the_one_num_ctx(self):
        import ollama
        seen = {}

        def fake(**kw):
            seen.update(kw)
            return {"message": {"content": "ok"}}

        with mock.patch.object(ollama, "chat", fake):
            local_llm.chat(job="t", model="m", messages=[], options={"num_ctx": 4096})
        self.assertEqual(seen["options"]["num_ctx"], local_llm.num_ctx("m"))
        self.assertIn("num_predict", seen["options"])


class Timeouts(unittest.TestCase):
    def test_by_job_then_kind_then_default_and_never_longer_than_asked(self):
        c = cfg(timeout_s=300, timeout_s_by_kind={"embed": 60}, timeout_s_by_job={"slow": 900})
        self.assertEqual(local_llm.timeout_for("chat", None, cfg=c), 300)
        self.assertEqual(local_llm.timeout_for("embed", None, cfg=c), 60)
        self.assertEqual(local_llm.timeout_for("chat", "slow", cfg=c), 900)
        self.assertEqual(local_llm.timeout_for("chat", None, asked=30, cfg=c), 30)

    def test_the_real_client_gets_the_timeout_and_the_guarded_path(self):
        import ollama
        made, guarded = [], []

        class Client:
            def __init__(self, host=None, timeout=None):
                made.append(timeout)

            def chat(self, **kw):
                return {"message": {"content": "ok"}}

        def fake_guarded(job, kind, t, send, **kw):
            guarded.append((job, kind, t))
            return send()

        with mock.patch.object(local_llm, "_real_ollama", return_value=True), \
                mock.patch.object(ollama, "Client", Client), \
                mock.patch.object(sys.modules["ollama._client"], "Client", Client), \
                mock.patch.object(local_llm, "_guarded", fake_guarded):
            local_llm.chat(job="don_extract", model="m", messages=[], timeout=12)
        self.assertEqual(made, [12.0])
        self.assertEqual(guarded, [("don_extract", "chat", 12.0)])


class Lease(unittest.TestCase):
    def test_a_free_lease_is_taken_and_given_back(self):
        fake = FakeLease()
        with local_llm.lease("j", 10, factory=lambda h, t: fake) as got:
            self.assertIs(got, True)
        self.assertEqual((fake.acquired, fake.released), (1, 1))

    def test_held_by_this_process_or_the_named_parent_is_reentrant(self):
        mine = FakeLease(held_by={"pid": os.getpid()})
        with local_llm.lease("j", 10, factory=lambda h, t: mine) as got:
            self.assertEqual(got, "held")
        self.assertEqual((mine.acquired, mine.released), (0, 0))
        parent = FakeLease(held_by={"pid": 424242})
        with mock.patch.dict(os.environ, local_llm.owner_env(424242)):
            with local_llm.lease("j", 10, factory=lambda h, t: parent) as got:
                self.assertEqual(got, "held")
        self.assertEqual(parent.released, 0)

    def test_busy_past_the_wait_raises_or_runs_by_job(self):
        c = cfg(lease={"wait_s": 3, "on_busy": "raise", "by_job": {"live": {"wait_s": 1, "on_busy": "run"}}})
        busy = FakeLease(held_by={"pid": 999999, "holder": "eval"}, frees=False)
        with self.assertRaises(local_llm.LeaseBusy) as e:
            with local_llm.lease("batch", 10, factory=lambda h, t: busy, cfg=c):
                pass
        self.assertIsInstance(e.exception, TimeoutError)
        self.assertIn("eval", str(e.exception))
        with local_llm.lease("live", 10, factory=lambda h, t: busy, cfg=c) as got:
            self.assertIs(got, False)
        self.assertEqual(busy.waits, [3, 1])

    def test_the_ttl_covers_the_call(self):
        seen = []
        c = cfg(lease={"ttl_margin_s": 30})
        with local_llm.lease("j", 100, factory=lambda h, t: seen.append(t) or FakeLease(), cfg=c):
            pass
        self.assertEqual(seen, [130])

    def test_a_real_http_call_runs_under_the_lease(self):
        fake, order = FakeLease(), []

        def urlopen(req, timeout=None):
            order.append(("call" if hasattr(req, "data") else "ps", fake.held_by is not None, timeout))
            m = mock.MagicMock()
            m.__enter__.return_value = io.BytesIO(b'{"models": []}' if not hasattr(req, "data")
                                                  else b'{"message": {"content": "{}"}}')
            return m

        urlopen.__module__, urlopen.__name__ = "urllib.request", "urlopen"
        data = local_llm.http("http://x", "/api/chat", {"model": "m", "messages": []}, job="j", timeout=7,
                              opener=urlopen, lease_factory=lambda h, t: fake)
        self.assertEqual(data["message"]["content"], "{}")
        self.assertEqual([o[:2] for o in order], [("ps", True), ("call", True)])
        self.assertEqual(order[1][2], 7.0)
        self.assertEqual(fake.released, 1)


class Wedge(unittest.TestCase):
    def test_stopping_too_long_is_a_wedge_and_recent_or_future_is_not(self):
        c = cfg(wedge={"stopping_s": 60})
        self.assertIn("Stopping for", local_llm.wedged({"models": [{"name": "m", "expires_at": ago(600)}]}, cfg=c))
        self.assertIsNone(local_llm.wedged({"models": [{"name": "m", "expires_at": ago(5)}]}, cfg=c))
        self.assertIsNone(local_llm.wedged({"models": [{"name": "m", "expires_at": ago(-600)}]}, cfg=c))
        self.assertIsNone(local_llm.wedged({"models": []}, cfg=c))

    def test_ollamas_nanosecond_timestamps_parse(self):
        old = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%S.123456789Z")
        self.assertIsNotNone(local_llm.wedged({"models": [{"name": "m", "expires_at": old}]}))

    def test_a_hanging_ps_is_a_wedge_and_a_refused_one_is_not(self):
        self.assertIsNotNone(local_llm.wedged(None, ps_error=TimeoutError("timed out")))
        import urllib.error
        self.assertIsNotNone(local_llm.wedged(None, ps_error=urllib.error.URLError(TimeoutError())))
        self.assertIsNone(local_llm.wedged(None, ps_error=ConnectionRefusedError()))

    def test_a_ps_reply_cut_short_is_an_error_read_not_a_crash(self):
        import http.client
        ps, err = local_llm.read_ps("http://x", opener_for(error=http.client.IncompleteRead(b"")), cfg())
        self.assertIsNone(ps)
        self.assertIsInstance(err, http.client.IncompleteRead)
        self.assertIsNone(local_llm.wedged(ps, cfg=cfg(), ps_error=err))

    def test_the_restart_decision(self):
        c = cfg(wedge={"auto_restart": True, "min_restart_interval_s": 600})
        self.assertTrue(local_llm.may_restart({}, 1000.0, c))
        self.assertFalse(local_llm.may_restart({"last_restart": 900.0}, 1000.0, c))
        self.assertTrue(local_llm.may_restart({"last_restart": 100.0}, 1000.0, c))
        self.assertFalse(local_llm.may_restart({}, 1000.0, cfg(wedge={"auto_restart": False})))


class Restart(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.ran, self.started = [], []
        self.c = cfg(wedge={"auto_restart": True, "min_restart_interval_s": 600, "up_wait_s": 4, "up_poll_s": 1,
                            "restart": {"testos": {"kill": [["kill", "a"], ["kill", "b"]], "start": ["start-it"]}}})

    def go(self, opener, clock=None):
        t = iter(range(0, 1000))
        return local_llm.restart("why", runner=lambda argv, **k: self.ran.append(argv),
                                 popen=lambda argv, **k: self.started.append(argv), opener=opener,
                                 clock=clock or (lambda: float(next(t))), sleep=lambda s: None,
                                 state_path=self.dir / "state.json", log_path=self.dir / "log", cfg=self.c,
                                 platform="testos")

    def test_kills_starts_waits_and_logs(self):
        self.assertTrue(self.go(opener_for()))
        self.assertEqual(self.ran, [["kill", "a"], ["kill", "b"]])
        self.assertEqual(self.started, [["start-it"]])
        log = (self.dir / "log").read_text(encoding="utf-8")
        self.assertIn("WEDGED (why); restarting Ollama", log)
        self.assertIn("answers again", log)

    def test_rate_limited(self):
        self.assertTrue(self.go(opener_for(), clock=lambda: 1000.0))
        self.ran.clear()
        self.assertFalse(self.go(opener_for(), clock=lambda: 1100.0))
        self.assertEqual(self.ran, [])
        self.assertIn("not restarting", (self.dir / "log").read_text(encoding="utf-8"))

    def test_no_commands_for_the_platform_only_logs(self):
        self.c["wedge"]["restart"] = {}
        self.assertFalse(self.go(opener_for()))
        self.assertEqual((self.ran, self.started), ([], []))
        self.assertIn("by hand", (self.dir / "log").read_text(encoding="utf-8"))

    def test_still_down_after_the_wait_is_logged(self):
        self.assertFalse(self.go(opener_for(error=ConnectionRefusedError())))
        self.assertIn("still not answering", (self.dir / "log").read_text(encoding="utf-8"))

    def test_a_timed_out_call_checks_for_a_wedge_and_restarts(self):
        restarted = []
        wedged_ps = opener_for({"models": [{"name": "m", "expires_at": ago(3600)}]})
        calls = iter([opener_for(), wedged_ps])  # free before the call, wedged after it

        def opener(url, timeout=None):
            return next(calls)(url, timeout)

        def send():
            raise TimeoutError("timed out")

        with mock.patch.object(local_llm, "restart", lambda why, **k: restarted.append(why)):
            with self.assertRaises(TimeoutError):
                local_llm._guarded("j", "chat", 5, send, base="http://x", opener=opener,
                                   lease_factory=lambda h, t: FakeLease(), cfg=self.c)
        self.assertEqual(len(restarted), 1)
        self.assertIn("Stopping", restarted[0])

# -- per job: keep_alive, the reply cache, transport retries (branch 2026-11-10T0015) --------

def jobs_cfg(**jobs):
    c = local_llm.config()
    c["jobs"] = jobs
    return c


def reply(text):
    return {"message": {"role": "assistant", "content": text}}


class FakeClient:
    """A stand-in that counts calls; `real` makes it look like the Ollama client to the cache."""

    def __init__(self, texts=None, real=False, errors=()):
        self.calls, self.texts, self.errors = [], list(texts or ["{}"]), list(errors)
        if real:
            self.__module__ = local_llm.config()["cache"]["real_client_module"] + "._client"

    def __call__(self, **kw):
        self.calls.append(kw)
        if self.errors:
            raise self.errors.pop(0)
        return reply(self.texts[min(len(self.calls), len(self.texts)) - 1])


def msgs(user="u"):
    return [{"role": "system", "content": "s"}, {"role": "user", "content": user}]


class Settings(unittest.TestCase):
    def test_job_values_lay_over_defaults(self):
        c = jobs_cfg(j={"keep_alive": "1m", "_note": "ignored"})
        s = local_llm.settings("j", c)
        self.assertEqual(s["keep_alive"], "1m")
        self.assertNotIn("_note", s)
        self.assertEqual(local_llm.settings("other", c)["keep_alive"], c["defaults"]["keep_alive"])


class PerJobChat(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        c = local_llm.config()["cache"]
        p = mock.patch.dict(os.environ, {c["dir_env"]: self.tmp.name})
        p.start()
        self.addCleanup(p.stop)
        os.environ.pop(c["off_env"], None)

    def chat(self, c, call, job="j", **kw):
        kw.setdefault("model", "m:1b")
        kw.setdefault("messages", msgs())
        kw.setdefault("options", {"num_ctx": 8192, "temperature": 0.2})
        return local_llm.chat(job, call=call, cfg=c, sleep=lambda s: None, **kw)

    def test_job_keep_alive_replaces_the_callers_and_num_ctx_stays_the_models(self):
        call = FakeClient()
        c = jobs_cfg(j={"keep_alive": "1m"})
        self.chat(c, call, keep_alive="10m", options={"num_ctx": 2048})
        self.assertEqual(call.calls[0]["options"]["num_ctx"], local_llm.num_ctx("m:1b", c))
        self.assertEqual(call.calls[0]["keep_alive"], "1m")

    def test_nothing_set_passes_the_call_through_but_normalised(self):
        call = FakeClient()
        self.chat(jobs_cfg(), call, keep_alive="10m", think=False)
        self.assertEqual(call.calls[0]["options"]["temperature"], 0.2)
        self.assertIn("num_predict", call.calls[0]["options"])
        self.assertEqual(call.calls[0]["keep_alive"], "10m")
        self.assertIs(call.calls[0]["think"], False)
        self.assertNotIn("format", call.calls[0])

    def test_schema_goes_to_format(self):
        call = FakeClient()
        self.chat(jobs_cfg(), call, schema={"type": "object"})
        self.assertEqual(call.calls[0]["format"], {"type": "object"})
        call = FakeClient()
        self.chat(jobs_cfg(), call, schema={"type": "object"}, structured=False)
        self.assertNotIn("format", call.calls[0])

    def test_identical_real_calls_are_answered_from_the_cache(self):
        c, call = jobs_cfg(j={"cache": True}), FakeClient(["first", "second"], real=True)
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
        c, call = jobs_cfg(j={"cache": True}), FakeClient(real=False)
        self.chat(c, call)
        self.chat(c, call)
        self.assertEqual(len(call.calls), 2)
        self.assertEqual(list(Path(self.tmp.name).glob("*")), [])

    def test_a_tests_client_in_place_of_ollamas_means_no_cache(self):
        import ollama

        class Client:
            pass
        c, call = jobs_cfg(j={"cache": True}), FakeClient(real=True)
        with mock.patch.object(ollama, "Client", Client):
            self.chat(c, call)
            self.chat(c, call)
        self.assertEqual(len(call.calls), 2)

    def test_invalid_replies_off_switch_and_expiry(self):
        c, call = jobs_cfg(j={"cache": True}), FakeClient(["no json", "{}"], real=True)
        self.chat(c, call, valid=lambda t: t.startswith("{"))
        self.chat(c, call, valid=lambda t: t.startswith("{"))
        self.assertEqual(len(call.calls), 2)  # the bad one was not kept
        with mock.patch.dict(os.environ, {c["cache"]["off_env"]: "1"}):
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

    def test_a_damaged_cache_file_is_a_miss_not_a_failed_call(self):
        c, call = jobs_cfg(j={"cache": True}), FakeClient(real=True)
        self.chat(c, call)
        files = list(Path(self.tmp.name).glob("*.json"))
        self.assertEqual(len(files), 1)
        for n, damaged in enumerate(('[1, 2]', '"text"', '{"t": "soon", "content": "x"}',
                                     '{"t": null, "content": "x"}', '{not json'), start=2):
            files[0].write_text(damaged, encoding="utf-8")
            self.chat(c, call)  # must not raise
            self.assertEqual(len(call.calls), n, damaged)

    def test_cache_job_off_by_default(self):
        call = FakeClient(real=True)
        self.chat(jobs_cfg(), call)
        self.chat(jobs_cfg(), call)
        self.assertEqual(len(call.calls), 2)

    def test_transport_failures_are_retried_with_backoff(self):
        import ollama
        waits = []
        c = jobs_cfg()
        call = FakeClient(errors=[ConnectionError("refused"), ollama.ResponseError("busy", 503)])
        local_llm.chat("j", call=call, cfg=c, sleep=waits.append, model="m", messages=msgs())
        self.assertEqual(len(call.calls), 3)
        r = c["retry"]
        self.assertEqual(waits, [r["backoff_s"], min(r["max_backoff_s"], r["backoff_s"] * r["factor"])])

    def test_model_request_timeout_and_lease_errors_are_not_retried(self):
        import ollama
        for exc in (ollama.ResponseError("model not found", 404), ValueError("bad"),
                    TimeoutError("read"), local_llm.LeaseBusy("held")):
            call = FakeClient(errors=[exc])
            with self.assertRaises(type(exc)):
                self.chat(jobs_cfg(), call)
            self.assertEqual(len(call.calls), 1)

    def test_retries_give_up_after_attempts(self):
        c = jobs_cfg()
        call = FakeClient(errors=[ConnectionError("x")] * (c["retry"]["attempts"] + 1))
        with self.assertRaises(ConnectionError):
            self.chat(c, call)
        self.assertEqual(len(call.calls), c["retry"]["attempts"])


class Tutor(unittest.TestCase):
    """Don's calls go through local_llm under their routing job, at the model's one num_ctx."""

    def test_tutor_calls_carry_the_routing_job_schema_and_one_context(self):
        from tutor import conf, model
        seen = []

        def chat(**kw):
            seen.append(kw)
            return reply("{}")
        with mock.patch.object(conf, "num_ctx", return_value=8192), \
                mock.patch("ollama.chat", chat), mock.patch("model_routing.model_for", return_value="m:1b"):
            with model.job("consult"):
                self.assertEqual(model.chunk_chars(), model.chunk_chars(8192))
                model.ollama_call("s", "u", schema='{"a": "x"}')
            with model.job("teach"):
                model.ollama_call("s", "u")
        self.assertEqual([kw["options"]["num_ctx"] for kw in seen], [local_llm.num_ctx("m:1b")] * 2)
        self.assertIn("format", seen[0])
        self.assertNotIn("format", seen[1])


if __name__ == "__main__":
    unittest.main()
