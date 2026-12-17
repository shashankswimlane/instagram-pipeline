"""Offline tests: the Graph API is faked, nothing touches the network."""
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config import QUOTA_WINDOW_SECONDS  # noqa: E402
from engine import Engine, parse_bucket, parse_bucket_document  # noqa: E402
from graph import GraphClient, GraphError, Interrupted  # noqa: E402
from store import Store  # noqa: E402

SETTINGS = {"access_token": "TESTTOKEN", "ig_user_id": "1784", "graph_base": "https://x/v21.0",
            "request_delay": 0, "page_limit": 25, "port": 0}


def media(n, video_every=3, prefix="m"):
    return [{"id": f"{prefix}{i}", "media_type": "VIDEO" if i % video_every == 0 else "IMAGE",
             "permalink": f"https://www.instagram.com/reel/{prefix}{i}/", "caption": f"cap {i}",
             "timestamp": "2026-12-01T00:00:00+0000", "like_count": i * 10, "comments_count": i,
             "media_url": f"https://cdn/{prefix}{i}.mp4"} for i in range(n)]


class FakeClient:
    """Mimics GraphClient: pages of 25 over a per-hashtag media list."""
    def __init__(self, engine, pages=None, gate=None):
        self.engine = engine
        self.searches, self.page_calls, self.request_count = [], [], 0
        self.pages = pages or {}
        self.gate = gate

    def hashtag_search(self, tag):
        self.request_count += 1
        self.searches.append(tag)
        return f"id_{tag}"

    def top_media_page(self, hid, limit, after=None):
        if self.gate:
            self.gate(hid, after)
        self.request_count += 1
        self.page_calls.append((hid, limit, after))
        items = self.pages.get(hid, media(200, prefix=hid + "_"))
        start = int(after or 0)
        chunk = items[start:start + limit]
        nxt = start + limit
        paging = {"cursors": {"after": str(nxt)}, "next": "url"} if nxt < len(items) else {}
        return {"data": chunk, "paging": paging}


@pytest.fixture
def env(tmp_path):
    store = Store(tmp_path / "t.db")
    holder = {}
    eng = Engine(store, dict(SETTINGS), tmp_path, client_factory=lambda: holder["c"])
    holder["c"] = FakeClient(eng)
    return eng, store, holder


def wait_done(eng, timeout=10):
    t0 = time.time()
    while eng.running and time.time() - t0 < timeout:
        time.sleep(0.01)
    assert not eng.running


def test_parse_bucket_formats():
    assert parse_bucket('{"bucket": ["#Coffee", "latteart", "coffee"]}') == ["coffee", "latteart"]
    assert parse_bucket("hashtag\ncoffee\nespresso") == ["coffee", "espresso"]
    assert parse_bucket("coffee, espresso ,#brew") == ["coffee", "espresso", "brew"]
    with pytest.raises(ValueError):
        parse_bucket('["not valid!"]')


def test_parse_bucket_with_categories_and_csv():
    tags, cats = parse_bucket_document(
        '{"bucket": ["#SareeLove", "perfume"], "categories": {'
        '"sareelove": "Fashion & Ethnic > Indian Traditional", '
        '"perfume": "Beauty & Personal Care", "extra": "Ignored"}}')
    assert tags == ["sareelove", "perfume"]
    assert cats == {"sareelove": "Fashion & Ethnic > Indian Traditional",
                    "perfume": "Beauty & Personal Care"}
    tags, cats = parse_bucket_document(
        "hashtag,category\nsareelove,Fashion & Ethnic > Indian Traditional\n"
        "perfume,Beauty & Personal Care\n")
    assert tags == ["sareelove", "perfume"]
    assert cats == {"sareelove": "Fashion & Ethnic > Indian Traditional",
                    "perfume": "Beauty & Personal Care"}
    tags, cats = parse_bucket_document("sareelove,Fashion & Ethnic\nperfume,Beauty & Personal Care")
    assert tags == ["sareelove", "perfume"] and cats["perfume"] == "Beauty & Personal Care"
    tags, cats = parse_bucket_document("coffee, espresso")
    assert tags == ["coffee", "espresso"] and cats == {}
    tags, cats = parse_bucket_document('[{"hashtag": "cricket", "category": "Sports & Recreation"}]')
    assert tags == ["cricket"] and cats == {"cricket": "Sports & Recreation"}


def test_sample_bucket_has_25_hashtags_and_mapping():
    p = Path(__file__).resolve().parents[1] / "bucket.json"
    tags, cats = parse_bucket_document(p.read_text(encoding="utf-8"))
    assert len(tags) == 25 and len(set(tags)) == 25
    assert set(cats) == set(tags)
    assert cats["sareelove"] == "Fashion & Ethnic > Indian Traditional"
    assert cats["cricket"] == "Sports & Recreation > Cricket Highlights"


def test_saved_bucket_keeps_categories_when_input_has_none(env):
    eng, store, _ = env
    eng.save_bucket(["coffee"], {"coffee": "Food & Beverage"})
    eng.save_bucket(["coffee", "espresso"], None)
    assert store.kv_get("bucket_categories") == {"coffee": "Food & Beverage"}
    eng.save_bucket(["espresso"], {"espresso": "Beverages"})
    assert store.kv_get("bucket_categories") == {"espresso": "Beverages"}


def test_run_collects_five_videos_and_stops_paging(env):
    eng, store, h = env
    r = eng.run(["coffee", "espresso"])
    assert r["ok"]
    wait_done(eng)
    run = store.latest_run()
    assert run["status"] == "done"
    for tag in ("coffee", "espresso"):
        reels = run["results"][tag]["reels"]
        assert len(reels) == 5 and all(x["media_type"] == "VIDEO" for x in reels)
    # 5 videos (every 3rd item) are inside the first page of 25: one page each.
    assert len(h["c"].page_calls) == 2
    assert store.quota_used() == 2
    assert {k: len(v) for k, v in store.buckets().items()} == {"coffee": 5, "espresso": 5}
    assert Path(run["output_file"]).exists()


def test_pagination_until_five_and_200_cap(env):
    eng, store, h = env
    h["c"].pages = {"id_sparse": media(200, video_every=40), "id_none": media(300, video_every=10**9 + 1)[1:]}
    eng.run(["sparse", "none"])
    wait_done(eng)
    res = store.latest_run()["results"]
    assert len(res["sparse"]["reels"]) == 5          # ids 0,40,80,120,160
    assert res["sparse"]["scanned"] <= 200
    assert res["none"]["reels"] == [] and res["none"]["scanned"] == 200   # cap respected
    assert all(lim <= 50 for _, lim, _ in h["c"].page_calls)


def test_dedup_on_rerun_and_no_new_quota(env):
    eng, store, h = env
    eng.run(["coffee"]); wait_done(eng)
    eng.run(["coffee"]); wait_done(eng)
    assert len(store.buckets()["coffee"]) == 5
    assert h["c"].searches == ["coffee"]           # second run used the cached id
    assert store.quota_used() == 1
    assert store.latest_run()["results"]["coffee"]["added"] == 0


def test_buckets_persist_across_restart(tmp_path):
    store = Store(tmp_path / "t.db")
    holder = {}
    eng = Engine(store, dict(SETTINGS), tmp_path, client_factory=lambda: holder["c"])
    holder["c"] = FakeClient(eng)
    eng.run(["coffee"]); wait_done(eng)
    store2 = Store(tmp_path / "t.db")
    assert len(store2.buckets()["coffee"]) == 5
    assert store2.quota_used() == 1 and store2.cached_hashtag_id("coffee") == "id_coffee"


def test_over_30_refused(env):
    eng, _, _ = env
    r = eng.run([f"tag{i}" for i in range(31)])
    assert not r["ok"] and "31" in r["error"]


def test_quota_never_exceeds_30_and_skips(env):
    eng, store, h = env
    now = time.time()
    for i in range(28):
        store.quota_reserve(f"old{i}", now - 3600)
    eng.run(["a", "b", "c", "old0"]); wait_done(eng)
    res = store.latest_run()["results"]
    assert res["a"]["status"] == "ok" and res["b"]["status"] == "ok"
    assert res["c"]["status"] == "skipped_quota"
    assert res["old0"]["status"] == "ok"           # already in window: free
    assert store.quota_used() == 30
    assert "c" not in h["c"].searches


def test_rolling_window_expiry_and_repeats_dont_reset(env):
    eng, store, _ = env
    t0 = time.time() - QUOTA_WINDOW_SECONDS + 60   # first query almost 7 days ago
    store.quota_reserve("coffee", t0)
    store.cache_hashtag_id("coffee", "id_coffee")
    eng.run(["coffee"]); wait_done(eng)
    assert store.quota_active()["coffee"] == t0    # repeat did not move the timer
    assert eng.client_factory().searches == []     # cached id used
    # After the window passes the slot is free and a new search is needed.
    assert store.quota_used(now=t0 + QUOTA_WINDOW_SECONDS + 1) == 0


def test_pause_stops_after_in_flight_request_and_resumes_without_quota(env):
    eng, store, h = env
    entered, release = threading.Event(), threading.Event()

    def gate(hid, after):
        if hid == "id_b" and not release.is_set():
            entered.set()
            release.wait(5)
    h["c"].gate = gate
    eng.run(["a", "b", "c", "d"])
    assert entered.wait(5)
    eng.pause()                     # request for #b is in flight
    assert eng.status() == "Pausing"
    release.set()
    wait_done(eng)
    run = store.latest_run()
    assert eng.status() == "Paused" and run["status"] == "paused"
    assert run["position"] == 2     # a and b finished, c next
    assert set(run["results"]) == {"a", "b"}
    searches_before = list(h["c"].searches)
    assert eng.resumable_run()["id"] == run["id"]

    r = eng.run(["a", "b", "c", "d"])   # Run = resume
    assert r["ok"] and r["resumed"]
    wait_done(eng)
    run = store.latest_run()
    assert run["status"] == "done" and set(run["results"]) == {"a", "b", "c", "d"}
    assert h["c"].searches == searches_before + ["c", "d"]   # a, b not searched again
    assert store.quota_used() == 4


def test_restart_while_running_becomes_resumable(tmp_path):
    store = Store(tmp_path / "t.db")
    rid = store.create_run("manual", ["a", "b"])
    store.update_run(rid, position=1)
    eng = Engine(store, dict(SETTINGS), tmp_path, client_factory=lambda: None)
    assert eng.resumable_run()["id"] == rid
    assert eng.status() == "Paused"


def test_scheduler_once_per_day_and_respects_pause(env):
    eng, store, h = env
    store.kv_set("bucket", ["coffee"])
    store.kv_set("schedule", {"enabled": True, "time": "09:00"})
    assert eng.scheduler_tick(datetime(2026, 12, 17, 8, 59)) is None
    assert eng.scheduler_tick(datetime(2026, 12, 17, 9, 0)) == "started"
    wait_done(eng)
    assert eng.scheduler_tick(datetime(2026, 12, 17, 15, 0)) is None     # once per day
    assert store.latest_run()["trigger"] == "schedule"
    eng.pause()
    assert eng.scheduler_tick(datetime(2026, 12, 18, 9, 1)) == "skipped_paused"
    assert store.latest_run()["trigger"] == "schedule" and eng.status() == "Paused"


def test_permission_error_releases_quota_and_stops(env):
    eng, store, h = env

    def denied(tag):
        raise GraphError("To use 'Instagram Public Content Access', your use of this endpoint must be reviewed",
                         status=400, code=10)
    h["c"].hashtag_search = denied
    eng.run(["coffee", "espresso"]); wait_done(eng)
    run = store.latest_run()
    assert run["status"] == "error" and store.quota_used() == 0
    assert "espresso" not in run["results"]


# ---------------- GraphClient backoff ----------------
class Resp:
    def __init__(self, status, body):
        self.status_code, self._b = status, body
        self.ok = 200 <= status < 300

    def json(self):
        return self._b


class Sess:
    def __init__(self, responses):
        self.responses, self.calls = list(responses), []

    def get(self, url, params=None, timeout=None):
        self.calls.append((url, params))
        return self.responses.pop(0)


def test_backoff_on_429_then_success():
    waits, logs = [], []
    s = Sess([Resp(429, {"error": {"message": "slow"}}),
              Resp(429, {}),
              Resp(200, {"data": [{"id": "123"}]})])
    c = GraphClient("https://g/v21.0", "TOK", "1", delay=0.5, session=s,
                    wait=lambda x: (waits.append(x), False)[1], log=lambda l, m: logs.append((l, m)))
    assert c.hashtag_search("coffee") == "123"
    backoffs = [w for w in waits if w != 0.5]
    assert len(backoffs) == 2 and 2 <= backoffs[0] < 3 and 4 <= backoffs[1] < 5
    assert sum(1 for l, _ in logs if l == "rate") == 2
    assert s.calls[0][1]["q"] == "coffee" and s.calls[0][1]["user_id"] == "1"


def test_pause_during_backoff_interrupts():
    s = Sess([Resp(429, {"error": {"message": "slow", "code": 4}})])
    c = GraphClient("https://g", "T", "1", delay=0, session=s, wait=lambda x: True)
    with pytest.raises(Interrupted):
        c.hashtag_search("coffee")


def test_token_redacted_in_logs(env):
    eng, _, _ = env
    eng.log("req", "GET x?access_token=TESTTOKEN")
    assert "TESTTOKEN" not in eng.logs_since(0)[-1]["msg"]


# ---------------- recent_media fallback + 8010 hand-off ----------------
def test_recent_media_fallback_fills_to_five_without_new_quota(env):
    eng, store, h = env
    c = h["c"]
    c.pages = {"id_coffee": media(60, video_every=10**9 + 1, prefix="t")[1:]}   # top: no videos
    recent_calls = []

    def recent(hid, limit, after=None):
        recent_calls.append(hid)
        c.request_count += 1
        return {"data": media(30, video_every=2, prefix="r"), "paging": {}}
    c.recent_media_page = recent
    eng.run(["coffee"]); wait_done(eng)
    res = store.latest_run()["results"]["coffee"]
    assert len(res["reels"]) == 5 and all(r["source"] == "recent_media" for r in res["reels"])
    assert recent_calls == ["id_coffee"] and c.searches == ["coffee"] and store.quota_used() == 1
    assert res["sources"] == {"top_media": 0, "recent_media": 5}


class CtxResp(Resp):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def raise_for_status(self):
        pass

    def iter_content(self, n):
        return [b"video-bytes"]


class FakeHTTP:
    def __init__(self):
        self.posts, self.pipe, self.deletes = [], [], []

    def delete(self, url, timeout=None):
        self.deletes.append(url)
        return CtxResp(200, {"ok": True})

    def get(self, url, stream=False, timeout=None):
        return CtxResp(200, self.pipe if url.endswith("/hashtag-reels") else {})

    def post(self, url, json=None, timeout=None):
        self.posts.append(json)
        return CtxResp(200, {"ok": True})


def test_pipeline_link_download_enqueue_and_done(env, tmp_path):
    from pipeline_link import PipelineLink
    eng, store, h = env
    eng.run(["coffee"]); wait_done(eng)
    http = FakeHTTP()
    link = PipelineLink(store, {"pipeline_url": "http://p", "send_to_pipeline": True}, tmp_path,
                        eng.log, categories=lambda: {"coffee": "Food & Beverage"}, http=http)
    link.tick()
    rows = store.buckets()["coffee"]
    # Human in the loop: downloaded, but nothing is sent until approved.
    assert all(r["pipeline_status"] == "awaiting_approval" for r in rows) and http.posts == []
    rej = rows[4]["shortcode"]
    assert link.reject(rej)["ok"]
    assert http.deletes == [f"http://p/reels/{rej}"]                     # gone from 8010
    assert (tmp_path / "rejected" / f"{rej}.mp4").exists()                 # video moved, not deleted
    assert not (tmp_path / "videos" / f"{rej}.mp4").exists()
    assert rej not in [r["shortcode"] for r in store.buckets()["coffee"]]  # gone from the bucket
    eng.run(["coffee"]); wait_done(eng)                                    # fetched again ...
    assert rej not in [r["shortcode"] for r in store.buckets()["coffee"]]  # ... still not offered
    for r in rows[:4]:
        assert link.approve(r["shortcode"])["ok"]
    link.tick()
    rows = store.buckets()["coffee"]
    assert sorted(r["pipeline_status"] for r in rows) == ["queued"] * 4
    enq = [p for p in http.posts if p and "bucket" in p]
    assert len(enq) == 4 and enq[0]["bucket"] == "coffee"
    http.posts = enq
    assert http.posts[0]["category"] == "Food & Beverage"
    assert http.posts[0]["url"].startswith("https://www.instagram.com/reel/")
    assert Path(http.posts[0]["video_path"]).read_bytes() == b"video-bytes"
    sc = rows[0]["shortcode"]
    http.pipe = [{"shortcode": sc, "status": "done", "frames": 7, "message": "ok"}]
    link.tick()
    done = [r for r in store.buckets()["coffee"] if r["shortcode"] == sc][0]
    assert done["pipeline_status"] == "done" and "7 shots" in done["pipeline_note"]
    assert len([p for p in http.posts if p and "bucket" in p]) == 4          # nothing re-sent


def test_no_media_url_is_not_sent(env, tmp_path):
    from pipeline_link import PipelineLink
    eng, store, h = env
    store.save_reels("coffee", [{"id": "1", "permalink": "https://www.instagram.com/reel/ABCDEF1/",
                                 "media_type": "VIDEO", "media_url": None}], None)
    http = FakeHTTP()
    link = PipelineLink(store, {"pipeline_url": "http://p"}, tmp_path, eng.log, http=http)
    link.tick()
    assert store.buckets()["coffee"][0]["pipeline_status"] == "no_media" and http.posts == []


def test_recent_media_keeps_most_liked_reels(env):
    eng, store, h = env
    c = h["c"]
    c.pages = {"id_coffee": media(60, video_every=10**9 + 1, prefix="t")[1:]}   # top: no videos
    calls = []

    def recent(hid, limit, after=None):
        calls.append(after)
        start = int(after or 0)
        items = media(150, video_every=1, prefix="r")[start:start + limit]
        for it in items:                       # likes peak in the middle of the feed
            n = int(it["id"][1:])
            it["like_count"], it["comments_count"] = 1000 - abs(n - 100) * 10, 0
        nxt = start + limit
        return {"data": items, "paging": {"cursors": {"after": str(nxt)}, "next": "u"} if nxt < 150 else {}}
    c.recent_media_page = recent
    eng.run(["coffee"]); wait_done(eng)
    reels = store.latest_run()["results"]["coffee"]["reels"]
    assert [r["id"] for r in reels] == ["r100", "r99", "r101", "r98", "r102"] or \
        sorted(r["id"] for r in reels) == sorted(["r100", "r99", "r101", "r98", "r102"])
    assert reels[0]["id"] == "r100" and len(calls) == 6     # read all 150 (pages of 25)
    assert store.quota_used() == 1


def test_meta_hourly_limit_pauses_and_auto_resumes(env):
    eng, store, h = env
    c = h["c"]
    state = {"blocked": True}
    orig = c.top_media_page

    def page(hid, limit, after=None):
        if hid == "id_b" and state["blocked"]:
            raise GraphError("(#4) Application request limit reached", status=403, code=4)
        return orig(hid, limit, after)
    c.top_media_page = page
    eng.run(["a", "b", "c"]); wait_done(eng)
    run = store.latest_run()
    assert run["status"] == "paused" and run["position"] == 1 and eng.status() == "Paused"
    at = store.kv_get("auto_resume_at")
    assert at and at > time.time() + 3000
    assert eng.scheduler_tick(datetime.fromtimestamp(at - 10)) is None      # too early
    state["blocked"] = False
    assert eng.scheduler_tick(datetime.fromtimestamp(at + 1)) == "resumed"
    wait_done(eng)
    run = store.latest_run()
    assert run["status"] == "done" and set(run["results"]) == {"a", "b", "c"}
    assert c.searches == ["a", "b", "c"]             # b not searched twice


def test_throttle_gets_one_slow_retry_only():
    waits = []
    s = Sess([Resp(403, {"error": {"message": "(#4) Application request limit reached", "code": 4}}),
              Resp(403, {"error": {"message": "(#4) Application request limit reached", "code": 4}})])
    c = GraphClient("https://g", "T", "1", delay=0, session=s, wait=lambda x: (waits.append(x), False)[1])
    with pytest.raises(GraphError) as ei:
        c.hashtag_search("coffee")
    assert ei.value.is_app_throttle and len(s.calls) == 2 and waits[0] >= 60


def test_top_media_skipped_before_reels_date(env):
    eng, store, h = env
    eng.settings["skip_top_media_before"] = "2999-01-01"
    c = h["c"]
    c.recent_media_page = lambda hid, limit, after=None: {"data": media(20, video_every=1, prefix="r"), "paging": {}}
    eng.run(["coffee"]); wait_done(eng)
    assert c.page_calls == []                          # no top_media call at all
    assert len(store.latest_run()["results"]["coffee"]["reels"]) == 5


def test_like_or_comment_filter(env):
    eng, store, h = env
    eng.settings.update(min_likes=5000, min_comments=50)
    c = h["c"]
    c.pages = {"id_coffee": []}
    items = [
        {"id": "a", "media_type": "VIDEO", "like_count": 6000, "comments_count": 1},     # likes ok
        {"id": "b", "media_type": "VIDEO", "like_count": 100, "comments_count": 60},     # comments ok
        {"id": "c", "media_type": "VIDEO", "like_count": None, "comments_count": 75},    # hidden likes, comments ok
        {"id": "d", "media_type": "VIDEO", "like_count": 4999, "comments_count": 49},    # below both
        {"id": "e", "media_type": "IMAGE", "like_count": 90000, "comments_count": 900},  # not a Reel
    ]
    for it in items:
        it.update(permalink=f"https://www.instagram.com/reel/{it['id']}xxxxx/", media_url="https://cdn/x.mp4")
    c.recent_media_page = lambda hid, limit, after=None: {"data": items, "paging": {}}
    eng.run(["coffee"]); wait_done(eng)
    res = store.latest_run()["results"]["coffee"]
    assert [r["id"] for r in res["reels"]] == ["a", "b", "c"]
    assert res["below_filter"] == 1
    eng.set_reel_filter(0, 0)
    assert eng._qualifies(items[3], eng.reel_filter())
