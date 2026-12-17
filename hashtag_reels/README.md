# Hashtag top Reels

Fetches the top 5 Reels for each hashtag in a bucket with the **official
Instagram Graph API** only (no scraping, no unofficial libraries), saves each
Reel into its hashtag's bucket, and shows everything on one page with a
**Run** and a **Pause** button.

```
hashtag_reels/
  app.py          FastAPI app + JSON API
  engine.py       Run / Pause / Resume, quota guard, buckets, daily scheduler
  graph.py        Graph API client (delay between requests, backoff on 429)
  store.py        SQLite persistence
  config.py       settings from .env
  static/index.html  the UI
  bucket.json     sample bucket
  tests/          offline tests (Graph API faked)
  data/           created at runtime, git-ignored (DB, run files, logs)
```

## Setup

1. Python 3.11+ with `fastapi`, `uvicorn`, `requests` (already in the repo's
   `.venv`; otherwise `pip install fastapi uvicorn requests`).
2. Create `hashtag_reels/.env` (never commit it):

   ```
   HR_ACCESS_TOKEN=EAA...        # token that can call ig_hashtag_search (see below)
   HR_IG_USER_ID=17841...        # the Instagram professional account id
   # optional
   HR_GRAPH_BASE=https://graph.facebook.com/v21.0
   HR_REQUEST_DELAY=1.0          # seconds between requests
   HR_PAGE_LIMIT=25              # top_media page size, capped at 50
   HR_PORT=8020
   ```

   Anything missing falls back to `IG_ACCESS_TOKEN` / `IG_USER_ID` from
   `../instagram_pipeline/.env`.
3. Start it: `..\.venv\Scripts\python.exe run_server.py` and open
   <http://127.0.0.1:8020>.
4. Press **Test token** (it reads the IG user only and costs no hashtag quota).

### Which token works

Hashtag search is a Facebook-Login Graph API feature. It needs:

- an Instagram **Business or Creator** account linked to a Facebook Page;
- an access token from the app with `instagram_basic` (plus
  `pages_show_list` / `pages_read_engagement` to reach the account);
- the app's **Instagram Public Content Access** feature. While the app is in
  Development mode, *Standard* access works for people who hold a role on the
  app (admin / developer / tester) using their own user token. A **system
  user** token, or anyone without a role, needs *Advanced* access, which means
  App Review. If the token lacks it, Meta answers
  `(#10) To use 'Instagram Public Content Access'...` and the tool stops the run
  and gives back the quota slot.

Tokens from the newer "Instagram API with Instagram Login" (`IGAA...`) can't
call hashtag search at all.

## Input

Paste or load a bucket as JSON, CSV or one tag per line. `bucket.json` is the
25-hashtag catalog sample (with the hashtag -> category mapping); it is loaded
automatically on a fresh start and the **Sample** button reloads it.

```json
{
  "bucket": ["sareelove", "ethnicwear", "bridallehenga"],
  "categories": {
    "sareelove": "Fashion & Ethnic > Indian Traditional",
    "ethnicwear": "Fashion & Ethnic > Ethnic Wear",
    "bridallehenga": "Fashion & Ethnic > Bridal Fashion"
  }
}
```

- `categories` is optional; it labels each hashtag bucket with its Reel Catalog
  category on the page. A bare list (`{"bucket": [...]}` or `["a", "b"]`) and
  `{"hashtag": "a", "category": "…"}` list entries also work.
- CSV: a single row of tags, one tag per line, or two columns with a header:

  ```csv
  hashtag,category
  sareelove,Fashion & Ethnic > Indian Traditional
  perfume,Beauty & Personal Care
  ```

  Without a header, a second column is read as a category when its values are
  not valid hashtag tokens (e.g. contain spaces or `&`).

Tags are lower-cased, `#` is stripped and duplicates are dropped. **Load
JSON/CSV…** reads a file into the box. **Validate** shows how many are new vs
already counted this week, how many quota slots are free (and how many stay
spare after this run). A bucket with more than 30 hashtags is refused.

## How the 7-day rolling quota is tracked

Meta allows **30 unique hashtags per rolling 7 days**; only the first query
of a hashtag counts, and repeats neither count nor restart its timer.

- The `quota` table in `data/hashtag_reels.db` stores one row per hashtag:
  the time of its **first** query in the current window.
- "Used" = rows whose first query is less than 7 days old. A slot frees exactly
  7 days after that hashtag's first query; the UI lists each one with its free
  time.
- Before calling `ig_hashtag_search` for a hashtag that is not already in the
  window, the tool **reserves** its slot atomically. If 30 are already used it
  does not send the request: the hashtag is marked *skipped (quota)* and a
  warning goes to the log. So a run can never send a 31st unique hashtag.
- Re-querying a hashtag inside its window costs nothing and does not touch its
  timestamp.
- If the request never reached Meta (network error) or Meta refused it for
  permissions, the reservation is released.
- If Meta itself reports the hashtag limit, the rest of the run skips new
  hashtags.

### Hashtag id cache

`hashtag_cache` keeps `hashtag -> hashtag_id`. The cached id is used while the
hashtag is inside its 7-day window; `ig_hashtag_search` is only called when the
id isn't cached or the window has expired (which then counts as a new slot).

## Fetching

For each hashtag: `GET /<hashtag_id>/top_media?user_id=...&fields=id,caption,media_type,media_url,permalink,timestamp,like_count,comments_count&limit=25`,
following `paging.cursors.after` page by page (page size capped at 50). Only
`media_type == "VIDEO"` items are kept. Paging stops as soon as 5 are found,
when there is no next page, or at the 200-result cap.

Rate limits: a pause of `HR_REQUEST_DELAY` before every request; on HTTP 429,
Graph throttling codes (4, 17, 32, 613, 800xx) or 5xx it retries with
exponential backoff (2s, 4s, 8s... up to 60s, plus jitter, 5 tries). Every
request and every quota / rate-limit event is shown in the log panel and
written to `data/logs/hashtag_reels.log`. The token is masked in logs.

## How Pause / Resume works

- **Run** starts the job. If a paused run exists for the same bucket, Run
  resumes it (the button says `Run (resume #tag)`).
- **Pause** sets a flag. The worker checks it before every request, so it
  stops after the request in flight finishes (a backoff wait is cut short).
- Progress (`position` = next hashtag) is saved after every hashtag. Finished
  hashtags are never queried again on resume, so no quota is re-used. If it
  paused in the middle of a hashtag's pages, the Reels found so far are saved
  and that hashtag is redone on resume using the cached id (no quota).
- Status: **Idle / Running / Pausing / Paused / Done** (or Error).
- If the server stops mid-run, the run comes back as resumable.
- Pause also pauses the daily schedule until Run is pressed again. Pause works
  even when nothing is running, for exactly that.

## How Reels are saved into their buckets

After a hashtag is fetched, each Reel is written to `bucket_reels` under that
hashtag with id, permalink, caption, timestamp, likes, comments and media URL.
The key is `(hashtag, reel_id)`, so re-runs never create duplicates; a Reel
seen again just gets its counts refreshed. The same Reel can sit in two
hashtags' buckets if it ranks for both. A readable copy of all buckets is kept
in `data/buckets.json` (with the hashtag -> category labels). Everything is on
disk, so restarts lose nothing.

## Output

- Each run writes `data/runs/run_<id>_<YYYYmmdd_HHMMSS>.json` (bucket, per
  hashtag status, Reels, quota at the end).
- The page shows the latest run as a table (hashtag -> top 5 Reels with
  preview, likes, comments, link), the status, the quota counter
  (`12/30 unique hashtags used in last 7 days`) and every hashtag bucket with
  its saved Reels, grouped by its catalog category.

## Daily schedule

Tick **Run automatically every day at HH:MM** (this PC's local time) and
Save. A background thread checks every 20 s and fires at most once per day,
using the saved bucket and the same quota logic. If the time has already
passed when you save, the first automatic run is tomorrow. When paused, or if
a run is already going, that day's slot is skipped and logged. Manual Run works
anytime.

## Tests

```
..\.venv\Scripts\python.exe -m pytest tests -q
```

They cover parsing, the 5-Reel/VIDEO filter, pagination and the 200 cap,
dedup, persistence across restart, the 30-hashtag refusal and skip, window
expiry, pause/resume without re-using quota, the scheduler and backoff.

## Why recent_media too (Reels and top_media)

Meta's `top_media` edge does not include Reels until **16 Feb 2027** (see the
IG Hashtag Top Media reference), so on today's API it returns photos and
non-Reel videos only; live runs on #sareelove and #recipe found 0 VIDEO items
in 200 results. When `top_media` gives fewer than 5 VIDEO items, the tool also
pages the official `/<hashtag_id>/recent_media` edge (media from the last 24
hours) with the same fields and the same 5-item stop. That edge belongs to the
same hashtag, which is already in its 7-day window, so it uses no new quota
slot. Each saved Reel records `source` = `top_media` or `recent_media`; the UI
labels them "top" / "recent (24 h)". Turn it off with `HR_RECENT_FALLBACK=0`.

## Hand-off to the 8010 pipeline (and 8000 shot detailing)

Every Reel saved into a bucket is followed through the existing pipeline by
`pipeline_link.py` (a background thread, every 10 s and right after a save):

1. **Download** the video from Meta's `media_url` straight away (it is a signed
   URL that expires) into `data/videos/<shortcode>.mp4`. No scraping and no
   yt-dlp. If Meta gives no `media_url` (downloads turned off by the owner or
   copyrighted audio), the Reel is marked *No video from Meta* and not sent.
2. **Send** it to 8010 with `POST /reels/enqueue` (local only):
   `{shortcode, url: permalink, bucket: hashtag, category, video_path}`. 8010
   copies the file to its `downloads/` folder and queues it **after any DM
   reels**. A Reel found under two hashtags is queued once and remembers both
   buckets (`reels.buckets`, comma-separated) and the catalog category.
3. **Follow** it with `GET /hashtag-reels` on 8010 until 8000's shot analysis
   finishes.

Until then the Reel is shown only on 8020, with a badge: *Saved, downloading /
In 8010 queue / Shot detailing on 8000 / Done · in 8010* (or the failure
reason). 8010's `GET /reels` (and so the 8000 page, which reads it) hides
hashtag Reels until their status is `done`; then they appear there with
`source: "hashtag"`, `buckets` and `category`. Set `HR_SEND_TO_PIPELINE=0` to
keep Reels on 8020 only.

## Meta's app rate limit

Besides the 30-hashtag quota, Meta throttles the app per hour (error `#4
Application request limit reached`). The client backs off and retries 5 times,
then records the hashtag as an error; run it again later (it is already in
the window, so no quota is used). Pages are 50 items by default to keep the
request count low.

## Human in the loop (Confirm / Reject)

Nothing is sent for shot detailing without a person's OK. After a run, each
Reel's video is downloaded (Meta's link expires) and the Reel waits on 8020
with the yellow badge **Needs your approval** and two buttons:

- **Confirm** sends it to 8010 (`POST /reels/enqueue`), which runs it through
  8000's shot detailing. When that finishes it appears in 8010/8000.
- **Reject** keeps it out (it stays on 8020 as *Rejected*; *Confirm anyway*
  undoes that).

API: `POST /api/reels/<shortcode>/approve` and `/reject`. Reels that were sent
to 8010 before this step existed were put on hold in 8010's queue and now
wait for approval as well. Recent Reels are picked by likes + comments
(`HR_RANK_BY_ENGAGEMENT`, `HR_RECENT_SCAN`). Previews play from the local copy
at `/media/<shortcode>.mp4`, since Instagram's CDN refuses to play in other sites.

## Saving Meta calls (why the hourly limit was hit so fast)

Checked 2026-12-17 with Meta's own usage headers:

- Calls about the Instagram account (`/<ig_user_id>`, its media) are counted
  per account (`x-business-use-case-usage`, `type: instagram`) and were at 1%.
- The hashtag endpoints and `/me` fall under the **app-level platform limit**
  (`x-app-usage`), which is shared by every caller of the app: this tool, and
  the 8010 delivery watchdog, which read the webhook subscription with the
  app token **every minute** (~60 calls/hour, all day).

What changed:

- 8010 `delivery.py` reads Meta's webhook settings only when the tunnel address
  changes, after a problem, on "Check now", or every 30 min
  (`META_CHECK_EVERY_S`): ~2 calls/hour instead of ~60.
- On Meta's hourly limit (#4/#17/#32/#613) the client retries once after 60 s,
  then the run pauses (no more calls) and resumes by itself ~65 min later
  (`HR_THROTTLE_PAUSE_S`), or when someone presses Run. Previously each
  blocked call was retried 5 times, and every retry counted.
- `top_media` is skipped until 16 Feb 2027 (`HR_SKIP_TOP_MEDIA_BEFORE`), since
  it cannot return Reels before then.
- recent_media reads 100 posts per tag by default (`HR_RECENT_SCAN`), 2 calls.
- Each response's usage headers are written to the log panel.

A tag now costs 2 calls (3 if its id isn't cached yet).
