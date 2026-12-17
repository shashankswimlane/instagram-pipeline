"""Several Groq API keys used as one: when a key hits its daily limit for a model, calls move to
the next key, and the first key is tried again later (Groq's daily limits roll over).

Keys come from GROQ_API_KEY, then GROQ_API_KEY_2 ... GROQ_API_KEY_5 in the .env file.
Key values are never logged; keys are named by their position (key 1, key 2 ...).
"""
from __future__ import annotations

import logging
import os
import threading
import time
from typing import Any

from groq import Groq

logger = logging.getLogger(__name__)

RETRY_EXHAUSTED_AFTER_S = float(os.getenv("GROQ_KEY_RETRY_S", "1800"))


def _clean(key: str | None) -> str:
    return (key or "").strip("'\" \t\r\n")


def configured_keys(primary: str | None = None) -> list[str]:
    keys = [_clean(primary or os.getenv("GROQ_API_KEY"))]
    keys += [_clean(os.getenv(f"GROQ_API_KEY_{i}")) for i in range(2, 6)]
    out: list[str] = []
    for k in keys:
        if k and k != "your_groq_api_key_here" and k not in out:
            out.append(k)
    return out


def is_daily_limit(exc: Exception) -> bool:
    return getattr(exc, "status_code", None) == 429 and "per day" in str(exc).lower()


class _Path:
    def __init__(self, pool: "RotatingGroq", path: list[str]) -> None:
        self._pool, self._path = pool, path

    def __getattr__(self, name: str) -> "_Path":
        return _Path(self._pool, self._path + [name])

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        return self._pool._call(self._path, args, kwargs)


class RotatingGroq:
    """Drop-in for groq.Groq (client.chat.completions.create, client.audio.transcriptions.create ...)."""

    def __init__(self, keys: list[str]) -> None:
        if not keys:
            raise ValueError("No Groq API key configured")
        self._clients = [Groq(api_key=k) for k in keys]
        self._exhausted: dict[tuple[int, str], float] = {}  # (key index, model) -> when it ran out
        self._lock = threading.Lock()

    def __getattr__(self, name: str) -> _Path:
        return _Path(self, [name])

    @property
    def key_count(self) -> int:
        return len(self._clients)

    def _usable(self, idx: int, model: str) -> bool:
        with self._lock:
            since = self._exhausted.get((idx, model))
            if since is None:
                return True
            if time.time() - since > RETRY_EXHAUSTED_AFTER_S:
                del self._exhausted[(idx, model)]
                return True
            return False

    def _call(self, path: list[str], args: tuple, kwargs: dict) -> Any:
        model = str(kwargs.get("model", ""))
        last: Exception | None = None
        for idx, client in enumerate(self._clients):
            if not self._usable(idx, model):
                continue
            target: Any = client
            for part in path:
                target = getattr(target, part)
            try:
                return target(*args, **kwargs)
            except Exception as exc:
                if not is_daily_limit(exc):
                    raise
                last = exc
                with self._lock:
                    self._exhausted[(idx, model)] = time.time()
                nxt = "trying key %d" % (idx + 2) if idx + 1 < len(self._clients) else "no keys left"
                logger.warning("Groq key %d hit its daily limit for %s; %s", idx + 1, model or "this model", nxt)
        if last is None:  # every key was marked exhausted recently: try the first again to get a real error
            target = self._clients[0]
            for part in path:
                target = getattr(target, part)
            return target(*args, **kwargs)
        raise last


_shared: dict[tuple[str, ...], Any] = {}
_shared_lock = threading.Lock()


def make_client(primary: str | None = None) -> Any:
    """One client over every configured key (a plain Groq client when there is only one).
    Shared, so every part of the app knows which key has run out."""
    keys = tuple(configured_keys(primary))
    if not keys:
        raise ValueError("No Groq API key configured")
    with _shared_lock:
        if keys not in _shared:
            if len(keys) == 1:
                _shared[keys] = Groq(api_key=keys[0])
            else:
                logger.info("Groq: %d API keys configured; switching keys when one hits its daily limit", len(keys))
                _shared[keys] = RotatingGroq(list(keys))
        return _shared[keys]
