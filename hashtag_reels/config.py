"""Settings for the hashtag top-Reels tool.

Reads hashtag_reels/.env first. Anything missing there falls back to the
webhook's instagram_pipeline/.env (same IG_USER_ID), then to the process
environment. Nothing secret is ever written to the repo.
"""
from __future__ import annotations

import os
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("HR_DATA_DIR", HERE / "data"))
STATIC_DIR = HERE / "static"


def _read_env_file(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not path.exists():
        return out
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def load_settings() -> dict:
    own = _read_env_file(HERE / ".env")
    webhook = _read_env_file(HERE.parent / "instagram_pipeline" / ".env")

    def get(key: str, default: str = "", *alts: str) -> str:
        for k in (key, *alts):
            for src in (own, os.environ, webhook):
                if src.get(k):
                    return src[k]
        return default

    return {
        # HR_ACCESS_TOKEN wins so a hashtag-capable token can live beside the
        # webhook's DM token without replacing it.
        "access_token": get("HR_ACCESS_TOKEN", "", "IG_ACCESS_TOKEN"),
        "ig_user_id": get("HR_IG_USER_ID", "", "IG_USER_ID"),
        "graph_base": get("HR_GRAPH_BASE", "https://graph.facebook.com/v21.0").rstrip("/"),
        "request_delay": float(get("HR_REQUEST_DELAY", "1.0")),
        # 50 = Meta's max page size; fewer requests against the app rate limit.
        "page_limit": max(1, min(50, int(get("HR_PAGE_LIMIT", "50")))),
        # top_media has no Reels until 16 Feb 2027; also look in recent_media.
        "recent_fallback": get("HR_RECENT_FALLBACK", "1") != "0",
        # Items of top_media to check per hashtag (cap 200). Until Reels join
        # top_media (16 Feb 2027) one page is enough; raise it to 200 then.
        # recent_media: read this many items per hashtag (cap 200) and keep the
        # 5 Reels with the most likes + comments, instead of the first 5.
        "rank_by_engagement": get("HR_RANK_BY_ENGAGEMENT", "1") != "0",
        "recent_scan": max(1, min(200, int(get("HR_RECENT_SCAN", "200")))),
        # Meta adds Reels to top_media on 16 Feb 2027. Before that date the
        # tool skips top_media entirely (it can't return Reels; saves calls).
        "skip_top_media_before": get("HR_SKIP_TOP_MEDIA_BEFORE", "2027-02-16"),
        # After Meta's hourly limit (#4) pause this long, then resume by itself.
        "throttle_pause_s": int(get("HR_THROTTLE_PAUSE_S", "3900")),
        # A Reel qualifies only with >= min_likes likes OR >= min_comments
        # comments (0 = off). Editable on the page; these are the defaults.
        "min_likes": int(get("HR_MIN_LIKES", "5000")),
        "min_comments": int(get("HR_MIN_COMMENTS", "50")),
        "top_media_scan": max(1, min(200, int(get("HR_TOP_MEDIA_SCAN", "50")))),
        # The 8010 pipeline that downloads + hands reels to 8000 for shot detailing.
        "pipeline_url": get("HR_PIPELINE_URL", "http://127.0.0.1:8010").rstrip("/"),
        "send_to_pipeline": get("HR_SEND_TO_PIPELINE", "1") != "0",
        "port": int(get("HR_PORT", "8020")),
    }


# Hard rules from Meta's docs / the spec.
QUOTA_LIMIT = 30                 # unique hashtags
QUOTA_WINDOW_SECONDS = 7 * 24 * 3600
REELS_PER_HASHTAG = 5
MAX_RESULTS_PER_HASHTAG = 200    # top_media result cap
MAX_PAGE_SIZE = 50
