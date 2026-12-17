"""Thin client for the two official Instagram Graph API hashtag endpoints.

- GET /ig_hashtag_search?q=<hashtag>&user_id=<IG_USER_ID>
- GET /<hashtag_id>/top_media?user_id=<IG_USER_ID>&fields=...&limit=N

Rate-limit friendly: a fixed pause before every request, and exponential
backoff (with jitter) on HTTP 429, Graph rate-limit error codes and 5xx.
"""
from __future__ import annotations

import random
import time
from typing import Callable

import requests

TOP_MEDIA_FIELDS = "id,caption,media_type,media_url,permalink,timestamp,like_count,comments_count"

# Graph error codes that mean "slow down" (app / user / account throttling).
RATE_LIMIT_CODES = {4, 17, 32, 613, 80001, 80002, 80006}


class GraphError(Exception):
    def __init__(self, message: str, status: int | None = None, code: int | None = None,
                 subcode: int | None = None, reached_meta: bool = True):
        super().__init__(message)
        self.status = status
        self.code = code
        self.subcode = subcode
        # False only when the request never got an answer (DNS, timeout...).
        self.reached_meta = reached_meta

    @property
    def is_hashtag_quota(self) -> bool:
        """Meta itself says the 30-hashtag limit is hit."""
        m = str(self).lower()
        return "hashtag" in m and ("limit" in m or "30" in m)

    @property
    def is_app_throttle(self) -> bool:
        """Meta's hourly app / user / account limit. Every retry counts as a
        call and keeps the block going, so these are not hammered."""
        return self.code in RATE_LIMIT_CODES

    @property
    def is_permission(self) -> bool:
        return self.code in (10, 200, 190) or "public content access" in str(self).lower()


class Interrupted(Exception):
    """A pause arrived while waiting out a backoff."""


class GraphClient:
    def __init__(self, base: str, token: str, ig_user_id: str, *, delay: float = 1.0,
                 log: Callable[[str, str], None] = lambda lvl, msg: None,
                 wait: Callable[[float], bool] | None = None,
                 max_retries: int = 5, session: requests.Session | None = None,
                 throttle_retries: int = 1):
        self.base = base.rstrip("/")
        self.token = token
        self.ig_user_id = ig_user_id
        self.delay = delay
        self.log = log
        # wait(seconds) -> True if interrupted by a pause request.
        self.wait = wait or (lambda s: (time.sleep(s), False)[1])
        self.max_retries = max_retries
        self.throttle_retries = throttle_retries
        self.http = session or requests.Session()
        self.request_count = 0

    # ---------- public API ----------
    def hashtag_search(self, hashtag: str) -> str:
        data = self._get("/ig_hashtag_search", {"q": hashtag, "user_id": self.ig_user_id},
                         label=f"ig_hashtag_search q={hashtag}")
        items = data.get("data") or []
        if not items:
            raise GraphError(f"No hashtag id returned for #{hashtag}", status=200)
        return str(items[0]["id"])

    def top_media_page(self, hashtag_id: str, limit: int, after: str | None = None) -> dict:
        params = {"user_id": self.ig_user_id, "fields": TOP_MEDIA_FIELDS, "limit": limit}
        if after:
            params["after"] = after
        return self._get(f"/{hashtag_id}/top_media", params,
                         label=f"top_media id={hashtag_id} limit={limit}" + (" (next page)" if after else ""))

    def recent_media_page(self, hashtag_id: str, limit: int, after: str | None = None) -> dict:
        """Official recent_media edge: media tagged in the last 24 hours."""
        params = {"user_id": self.ig_user_id, "fields": TOP_MEDIA_FIELDS, "limit": limit}
        if after:
            params["after"] = after
        return self._get(f"/{hashtag_id}/recent_media", params,
                         label=f"recent_media id={hashtag_id} limit={limit}" + (" (next page)" if after else ""))

    # ---------- plumbing ----------
    def _get(self, path: str, params: dict, label: str) -> dict:
        attempt = 0
        while True:
            if self.delay > 0 and self.wait(self.delay):
                raise Interrupted()
            self.request_count += 1
            self.log("req", f"GET {path} · {label}")
            try:
                resp = self.http.get(self.base + path, params={**params, "access_token": self.token},
                                     timeout=30)
            except requests.RequestException as e:
                err = GraphError(f"Network error: {type(e).__name__}", reached_meta=False)
                if attempt < self.max_retries:
                    attempt += 1
                    self._backoff(attempt, f"network error on {label}")
                    continue
                raise err

            try:
                body = resp.json()
            except ValueError:
                body = {}
            usage = self._usage(resp)
            if resp.ok and "error" not in body:
                self.log("ok", f"{resp.status_code} {label}{usage}")
                return body

            e = body.get("error", {}) if isinstance(body, dict) else {}
            err = GraphError(e.get("message") or f"HTTP {resp.status_code}", status=resp.status_code,
                             code=e.get("code"), subcode=e.get("error_subcode"))
            throttled = resp.status_code == 429 or err.code in RATE_LIMIT_CODES
            retryable = throttled or resp.status_code >= 500 or e.get("is_transient")
            # Meta's hourly limit (#4/#17/#32/#613): one slow retry, then give up
            # so the run pauses instead of spending more calls on a closed door.
            limit = self.throttle_retries if err.is_app_throttle else self.max_retries
            if retryable and not err.is_hashtag_quota and attempt < limit:
                attempt += 1
                kind = "rate-limit" if throttled else "server error"
                self._backoff(attempt, f"{kind} ({resp.status_code}, code {err.code}) on {label}{usage}",
                              level="rate" if throttled else "warn",
                              minimum=60.0 if err.is_app_throttle else 0.0, limit=limit)
                continue
            self.log("rate" if err.is_app_throttle else "error",
                     f"{resp.status_code} {label}: {err} (code {err.code}){usage}")
            raise err

    @staticmethod
    def _usage(resp) -> str:
        """Meta's own usage counters, shown in the log so limits can be seen coming."""
        headers = getattr(resp, "headers", None) or {}
        parts = []
        for h in ("x-app-usage", "x-business-use-case-usage", "x-ad-account-usage"):
            v = headers.get(h)
            if v:
                parts.append(f"{h}={v[:160]}")
        return (" · " + " · ".join(parts)) if parts else ""

    def _backoff(self, attempt: int, why: str, level: str = "warn", minimum: float = 0.0,
                 limit: int | None = None) -> None:
        secs = max(minimum, min(60.0, 2.0 ** attempt)) + random.uniform(0, 1)
        self.log(level, f"{why} · retry {attempt}/{limit or self.max_retries} in {secs:.1f}s")
        if self.wait(secs):
            raise Interrupted()
