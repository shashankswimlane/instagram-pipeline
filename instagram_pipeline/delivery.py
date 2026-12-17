"""Keeps Instagram DM delivery working and says plainly when it is not.

A DM reaches this pipeline only if all of these hold:
  1. the Cloudflare quick tunnel is running and reachable from the internet,
  2. Meta's webhook subscription points at that tunnel's current address
     (a quick tunnel gets a NEW address every time it restarts),
  3. Meta accepts our app's API calls (the app is not blocked or restricted).

Tunnel: if ngrok is installed and signed in (`ngrok config add-authtoken ...`), the free
ngrok dev domain is used. It keeps the SAME address across restarts, so Meta never has to be
re-pointed. Otherwise the Cloudflare quick tunnel is used (new address on every restart).
Force one with TUNNEL=ngrok or TUNNEL=cloudflared in .env.

A watchdog thread checks this every minute. It restarts a dead tunnel, re-points
Meta's webhook when the address changed, and records what is wrong so the UI can
show it instead of reels silently never arriving.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

log = logging.getLogger("ig-pipeline.delivery")

BASE = Path(__file__).parent
STATE_PATH = BASE / "data" / "delivery.json"
CLOUDFLARED = BASE / "tools" / "cloudflared.exe"
METRICS = "127.0.0.1:20241"
NGROK_API = "http://127.0.0.1:4040/api/tunnels"
LOCAL_URL = "http://127.0.0.1:8010"
GRAPH = "https://graph.facebook.com/v21.0"
CALLBACK_PATH = "/webhook/instagram"
CHECK_EVERY_S = 60
# The tunnel is checked every minute (local, free). Meta's webhook settings are
# read only when the tunnel address changes, after a problem, on "Check now", or
# every META_CHECK_EVERY_S. Reading them every minute cost ~60 Graph calls an hour
# against the app's small hourly limit, which the hashtag tool (8020) shares.
META_CHECK_EVERY_S = int(os.getenv("META_CHECK_EVERY_S", "1800"))
_meta_cache = {"at": 0.0, "host": None, "sub": None, "err": None}
_force_meta = threading.Event()

_lock = threading.Lock()
_state: dict = {}
_fails = {"ready": 0, "public": 0}
_wake = threading.Event()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _load() -> None:
    global _state
    try:
        _state = json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except Exception:
        _state = {}


def _save() -> None:
    try:
        STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        STATE_PATH.write_text(json.dumps(_state, indent=2), encoding="utf-8")
    except Exception as exc:
        log.warning("Could not save delivery state: %s", exc)


def note_webhook(found: int) -> None:
    """Called for every webhook POST Meta delivers."""
    with _lock:
        _state["last_webhook_at"] = _now()
        _state["last_webhook_found"] = found
        _save()


def status() -> dict:
    with _lock:
        return dict(_state)


def check_now() -> None:
    _force_meta.set()
    _wake.set()


def _meta_subscription_cached(host: str | None) -> tuple[dict | None, str | None]:
    """Meta's webhook subscription, re-read only when it can have changed."""
    c = _meta_cache
    fresh = (time.time() - c["at"] < META_CHECK_EVERY_S and c["host"] == host
             and c["err"] is None and c["sub"] is not None and not _force_meta.is_set())
    if fresh:
        return c["sub"], None
    _force_meta.clear()
    sub, err = _meta_subscription()
    c.update(at=time.time(), host=host, sub=sub, err=err)
    return sub, err


# ------------------------------------------------------------------ tunnel
def _ngrok_exe() -> str | None:
    local = BASE / "tools" / "ngrok.exe"
    if local.exists():
        return str(local)
    found = shutil.which("ngrok")
    if found:
        return found
    # installed by winget after this process started (PATH not refreshed yet)
    winget = Path(os.getenv("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Packages"
    hits = sorted(winget.glob("Ngrok.Ngrok_*/ngrok.exe")) if winget.is_dir() else []
    return str(hits[0]) if hits else None


def _ngrok_signed_in() -> bool:
    """True if `ngrok config add-authtoken` was run (we only check the line exists, never read the token)."""
    if os.getenv("NGROK_AUTHTOKEN"):
        return True
    for cfg in (Path(os.getenv("LOCALAPPDATA", "")) / "ngrok" / "ngrok.yml",
                Path.home() / "AppData" / "Local" / "ngrok" / "ngrok.yml",
                Path.home() / ".config" / "ngrok" / "ngrok.yml"):
        try:
            if any(line.strip().startswith("authtoken:") for line in cfg.read_text(encoding="utf-8").splitlines()):
                return True
        except OSError:
            continue
    return False


def provider() -> str:
    choice = os.getenv("TUNNEL", "auto").strip().lower()
    if choice in ("ngrok", "cloudflared"):
        return choice
    return "ngrok" if _ngrok_exe() and _ngrok_signed_in() else "cloudflared"


def _ngrok_info() -> tuple[str | None, bool]:
    try:
        for t in requests.get(NGROK_API, timeout=4).json().get("tunnels", []):
            url = t.get("public_url", "")
            if url.startswith("https://") and str((t.get("config") or {}).get("addr", "")).endswith("8010"):
                return url[len("https://"):].rstrip("/"), True
    except Exception:
        pass
    return None, False


def _restart_ngrok() -> str | None:
    exe = _ngrok_exe()
    if not exe:
        log.error("ngrok not found")
        return None
    log.warning("Restarting the ngrok tunnel")
    subprocess.run(["taskkill", "/F", "/IM", "ngrok.exe"], capture_output=True)
    time.sleep(1)
    logf = open(BASE / "ngrok.log", "ab")
    flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    cmd = [exe, "http", "8010", "--log", "stdout"]
    if os.getenv("NGROK_DOMAIN"):
        cmd.insert(3, f"--url=https://{os.getenv('NGROK_DOMAIN')}")
    subprocess.Popen(cmd, stdout=logf, stderr=logf, stdin=subprocess.DEVNULL, creationflags=flags, close_fds=True)
    for _ in range(30):
        time.sleep(2)
        host, ready = _ngrok_info()
        if host and ready:
            with _lock:
                _state["tunnel_restarted_at"] = _now()
            return host
    return None


def _tunnel_info() -> tuple[str | None, bool]:
    """(hostname, ready) of the active tunnel; (None, False) if it is not running."""
    if provider() == "ngrok":
        return _ngrok_info()
    try:
        ready = requests.get(f"http://{METRICS}/ready", timeout=4).status_code == 200
        host = requests.get(f"http://{METRICS}/quicktunnel", timeout=4).json().get("hostname") or None
        return host, ready
    except Exception:
        return None, False


def _public_ok(host: str) -> bool:
    try:
        r = requests.get(f"https://{host}/health", timeout=12)
        return r.status_code == 200 and r.json().get("status") == "ok"
    except Exception:
        return False


def _restart_tunnel() -> str | None:
    if provider() == "ngrok":
        # the quick tunnel is no longer needed once ngrok holds the fixed address
        subprocess.run(["taskkill", "/F", "/IM", "cloudflared.exe"], capture_output=True)
        return _restart_ngrok()
    if not CLOUDFLARED.exists():
        log.error("cloudflared not found at %s", CLOUDFLARED)
        return None
    log.warning("Restarting the Cloudflare tunnel")
    subprocess.run(["taskkill", "/F", "/IM", "cloudflared.exe"], capture_output=True)
    time.sleep(1)
    logf = open(BASE / "cloudflared.log", "ab")
    flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    subprocess.Popen(
        [str(CLOUDFLARED), "tunnel", "--url", LOCAL_URL, "--no-autoupdate", "--metrics", METRICS],
        stdout=logf, stderr=logf, stdin=subprocess.DEVNULL, creationflags=flags, close_fds=True,
    )
    for _ in range(45):
        time.sleep(2)
        host, ready = _tunnel_info()
        if host and ready:
            with _lock:
                _state["tunnel_restarted_at"] = _now()
            # a brand-new hostname takes a little while to resolve publicly
            for _ in range(12):
                if _public_ok(host):
                    break
                time.sleep(5)
            return host
    return None


# ------------------------------------------------------------------ Meta
def _app_token() -> str | None:
    secret = os.getenv("IG_APP_SECRET", "")
    app_id = os.getenv("IG_APP_ID", "2123835464966599")
    return f"{app_id}|{secret}" if secret else None


def _graph_error(resp: requests.Response) -> str:
    try:
        err = resp.json().get("error") or {}
        msg = err.get("message") or resp.text[:200]
        sub = err.get("error_subcode")
        return f"{msg} (code {err.get('code')}{', subcode ' + str(sub) if sub else ''})"
    except ValueError:
        return f"HTTP {resp.status_code}"


def _meta_subscription() -> tuple[dict | None, str | None]:
    token = _app_token()
    if not token:
        return None, "IG_APP_SECRET is missing from .env"
    app_id = token.split("|", 1)[0]
    try:
        r = requests.get(f"{GRAPH}/{app_id}/subscriptions", params={"access_token": token}, timeout=15)
    except requests.RequestException as exc:
        return None, f"Could not reach Meta: {exc}"
    if r.status_code != 200:
        return None, _graph_error(r)
    for sub in r.json().get("data", []):
        if sub.get("object") == "instagram":
            return sub, None
    return {}, None


def _meta_point_to(host: str) -> str | None:
    """Re-point Meta's instagram webhook at this tunnel. Returns an error or None."""
    token = _app_token()
    if not token:
        return "IG_APP_SECRET is missing from .env"
    app_id = token.split("|", 1)[0]
    data = {
        "object": "instagram",
        "callback_url": f"https://{host}{CALLBACK_PATH}",
        "verify_token": os.getenv("IG_VERIFY_TOKEN", ""),
        "fields": "messages",
        "include_values": "true",
        "access_token": token,
    }
    try:
        r = requests.post(f"{GRAPH}/{app_id}/subscriptions", data=data, timeout=30)
    except requests.RequestException as exc:
        return f"Could not reach Meta: {exc}"
    return None if r.status_code == 200 else _graph_error(r)


# ------------------------------------------------------------------ the check
def run_check() -> dict:
    host, ready = _tunnel_info()
    _fails["ready"] = 0 if (host and ready) else _fails["ready"] + 1
    public = _public_ok(host) if host and ready else False
    _fails["public"] = 0 if public else _fails["public"] + 1

    # restart only when it is clearly dead, not on one network blip
    if host is None or _fails["ready"] >= 3 or _fails["public"] >= 5:
        new_host = _restart_tunnel()
        _fails["ready"] = _fails["public"] = 0
        if new_host:
            host, ready = new_host, True
            public = _public_ok(host)

    expected = f"https://{host}{CALLBACK_PATH}" if host else None
    sub, meta_err = _meta_subscription_cached(host)
    callback = (sub or {}).get("callback_url")
    if expected and public and sub is not None and callback != expected:
        err = _meta_point_to(host)
        if err:
            meta_err = f"Could not re-point the webhook: {err}"
        else:
            log.info("Meta webhook re-pointed to %s", expected)
            with _lock:
                _state["webhook_repointed_at"] = _now()
            _force_meta.set()
            sub, meta_err = _meta_subscription_cached(host)
            callback = (sub or {}).get("callback_url")

    fields = [f.get("name") for f in (sub or {}).get("fields", [])]
    problems = []
    if not host or not ready:
        problems.append(f"The {provider()} tunnel is not running.")
    elif not public:
        problems.append("The tunnel is running but not reachable from the internet yet.")
    if meta_err:
        problems.append(f"Meta: {meta_err}")
        if "blocked" in meta_err.lower():
            problems.append("Meta has blocked this app's API access, so the webhook address cannot be checked or "
                            "updated. Sign in to developers.facebook.com and open the app dashboard to see why.")
    elif sub == {}:
        problems.append("Meta has no Instagram webhook subscription for this app.")
    else:
        if callback != expected:
            problems.append(f"Meta sends DMs to {callback}, not to the current tunnel.")
        if not sub.get("active"):
            problems.append("Meta's Instagram webhook subscription is not active.")
        if "messages" not in fields:
            problems.append("Meta's webhook is not subscribed to 'messages'.")

    with _lock:
        _state.update({
            "checked_at": _now(),
            "tunnel_provider": provider(),
            "tunnel_fixed_address": provider() == "ngrok",
            "tunnel_host": host,
            "tunnel_ready": bool(host and ready),
            "public_ok": public,
            "expected_callback": expected,
            "meta_callback": callback,
            "meta_active": bool((sub or {}).get("active")),
            "meta_fields": fields,
            "meta_error": meta_err,
            "problems": problems,
            "ok": not problems,
        })
        _save()
        return dict(_state)


def _loop() -> None:
    while True:
        try:
            st = run_check()
            if st["ok"]:
                log.info("Delivery check OK (%s)", st["tunnel_host"])
            else:
                log.warning("Delivery check: %s", " | ".join(st["problems"]))
        except Exception:
            log.exception("Delivery check failed")
        _wake.wait(CHECK_EVERY_S)
        _wake.clear()


def start() -> None:
    _load()
    threading.Thread(target=_loop, name="delivery-watchdog", daemon=True).start()
