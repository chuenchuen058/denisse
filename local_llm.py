"""One shared client for local Ollama chat calls, configured per job in local_llm.json.

    import local_llm
    r = local_llm.chat("don_extract", model=..., messages=[...], options={...},
                       keep_alive=..., schema=shape, structured=True, valid=lambda text: ...)

`job` is a model_routing.json job name. For that job, local_llm.json can set a smaller
num_ctx (used only when the prompt fits it), its own keep_alive, a disk cache of identical
calls and the shared GPU lease. Transport failures are retried with backoff. The reply is
whatever ollama.chat returned (a cached one is a dict of the same shape with "cached": True).

ollama.chat is looked up at call time, so a test's patch or the bench's meter sees every
call. Only the real client's replies are cached (local_llm.json cache._about).
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import time
from pathlib import Path

from ollama_output import call_with_schema

ROOT = Path(__file__).resolve().parent
log = logging.getLogger(__name__)


class LeaseBusy(OSError):
    """The GPU lease was still held by someone else after the job's wait."""


def config() -> dict:
    return json.loads(Path(__file__).with_suffix(".json").read_text(encoding="utf-8-sig"))


def settings(job: str | None, cfg: dict | None = None) -> dict:
    """The defaults with `job`'s own values laid over them."""
    cfg = cfg or config()
    out = {k: v for k, v in cfg["defaults"].items() if not k.startswith("_")}
    out.update({k: v for k, v in ((cfg.get("jobs") or {}).get(job or "") or {}).items()
                if not k.startswith("_")})
    return out


def fits(prompt_chars: int, ctx: int, s: dict) -> bool:
    return prompt_chars / s["chars_per_token"] + s["reply_tokens"] <= ctx


def num_ctx(job: str | None, default: int, prompt_chars: int | None = None, cfg: dict | None = None) -> int:
    """The context for one call of `job`: its own num_ctx when set and (if the prompt's size
    is given) the prompt fits it; otherwise `default`. Never smaller than the prompt needs."""
    s = settings(job, cfg)
    own = s.get("num_ctx")
    if not own:
        return default
    if prompt_chars is not None and not fits(prompt_chars, int(own), s):
        return default
    return int(own)


# ---------------------------------------------------------------- cache

def _cache_dir(c: dict) -> Path:
    d = Path(os.environ.get(c["dir_env"]) or c["dir"])
    return d if d.is_absolute() else ROOT / d


def _real_client(call, c: dict) -> bool:
    mod = getattr(call, "__module__", None) or ""
    return mod == c["real_client_module"] or mod.startswith(c["real_client_module"] + ".")


def cache_key(kwargs: dict, schema) -> str:
    keyed = {k: kwargs.get(k) for k in ("model", "messages", "options", "think")}
    keyed["format"] = schema
    return hashlib.sha256(json.dumps(keyed, sort_keys=True, ensure_ascii=False, default=str)
                          .encode("utf-8")).hexdigest()


def _cache_get(path: Path, ttl_s: float) -> str | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if time.time() - float(data.get("t", 0)) > ttl_s:
        with contextlib.suppress(OSError):
            path.unlink()
        return None
    content = data.get("content")
    return content if isinstance(content, str) else None


def _cache_put(path: Path, model, content: str, max_entries: int) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"t": time.time(), "model": model, "content": content}), encoding="utf-8")
        os.replace(tmp, path)
        files = sorted(path.parent.glob("*.json"), key=lambda p: p.stat().st_mtime)
        for old in files[:max(0, len(files) - max_entries)]:
            old.unlink()
    except OSError as exc:  # a cache that can't be written is no cache, never a failed call
        log.info("local_llm cache not written: %s", exc)


def content_of(r) -> str:
    msg = r["message"] if isinstance(r, dict) else getattr(r, "message", None)
    text = msg["content"] if isinstance(msg, dict) else getattr(msg, "content", "")
    return text or ""


# ---------------------------------------------------------------- retry, lease

def _transient(exc: Exception, statuses: list) -> bool:
    try:
        import httpx
        if isinstance(exc, (httpx.ConnectError, httpx.RemoteProtocolError)):
            return True
    except ImportError:
        pass
    try:
        import ollama
        if isinstance(exc, ollama.ResponseError):
            return getattr(exc, "status_code", None) in statuses
    except ImportError:
        pass
    return isinstance(exc, ConnectionError)


def with_retries(fn, r: dict, sleep=time.sleep):
    for n in range(r["attempts"]):
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001 -- re-raised unless transient
            if n + 1 >= r["attempts"] or not _transient(exc, r["statuses"]):
                raise
            wait = min(r["max_backoff_s"], r["backoff_s"] * r["factor"] ** n)
            log.info("local_llm: %s; retrying in %.1fs", exc, wait)
            sleep(wait)


@contextlib.contextmanager
def _lease(spec: dict | None, holder: str, lease_factory=None):
    if not spec:
        yield
        return
    if lease_factory is None:
        from orchestra.local_team.lease import GpuLease

        def lease_factory():
            return GpuLease.for_repo(ROOT, holder)
    lease = lease_factory()
    if (lease.info() or {}).get("pid") == os.getpid():  # this process holds it already (the bench)
        yield
        return
    if not lease.acquire(wait_s=float(spec.get("wait_s") or 0)):
        raise LeaseBusy(f"GPU lease held by {(lease.info() or {}).get('holder', '?')}")
    try:
        yield
    finally:
        lease.release()


# ---------------------------------------------------------------- the call

def chat(job: str | None, *, call=None, schema: dict | None = None, structured: bool = True,
         valid=None, cfg: dict | None = None, sleep=time.sleep, lease_factory=None, **kwargs):
    """One ollama.chat call for `job` (kwargs as ollama.chat takes them). `schema` goes to
    Ollama's format through ollama_output.call_with_schema when `structured`. `valid(text)`
    says whether a reply may be cached (default: non-empty)."""
    cfg = cfg or config()
    s = settings(job, cfg)
    if call is None:
        import ollama
        call = ollama.chat
    options = dict(kwargs.get("options") or {})
    if s.get("num_ctx") and "num_ctx" in options:
        chars = sum(len(str(m.get("content", ""))) for m in kwargs.get("messages") or [])
        options["num_ctx"] = num_ctx(job, options["num_ctx"], chars, cfg)
        kwargs["options"] = options
    if s.get("keep_alive") is not None:
        kwargs["keep_alive"] = s["keep_alive"]

    c = cfg["cache"]
    use_cache = bool(s.get("cache")) and not os.environ.get(c["off_env"]) and _real_client(call, c)
    path = _cache_dir(c) / f"{cache_key(kwargs, schema if structured else None)}.json" if use_cache else None
    if path is not None:
        hit = _cache_get(path, float(c["ttl_s"]))
        if hit is not None:
            return {"model": kwargs.get("model"), "message": {"role": "assistant", "content": hit},
                    "done": True, "cached": True}

    def once():
        return call_with_schema(call, schema=schema, enabled=structured, **kwargs)

    with _lease(s.get("lease"), cfg["lease_holder"], lease_factory):
        r = with_retries(once, cfg["retry"], sleep)
    if path is not None:
        text = content_of(r)
        if text and (valid is None or valid(text)):
            _cache_put(path, kwargs.get("model"), text, int(c["max_entries"]))
    return r
