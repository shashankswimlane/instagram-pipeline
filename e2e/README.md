# End-to-end tests (Playwright)

Browser tests for the reel app. They run against the server that is already up on
`http://127.0.0.1:8000`; they never start, stop or restart it.

```
cd e2e
npm install          # first time only
npm test             # headless, uses the Microsoft Edge that ships with Windows
npm run test:headed  # watch it click through
npm run report       # open the HTML report of the last run
```

Set `E2E_BASE_URL` to point at another server, or `E2E_CHANNEL=chromium` to use Playwright's own
Chromium (after `npx playwright install chromium`).

## Safe to run on real data

`tests/fixtures.js` intercepts every call to `/api/`. Reads (GET) go to the real server. Every
write (POST/DELETE) and every AI endpoint is either answered by a mock in the test or aborted,
and an aborted write fails the test. So the suite cannot delete reels, change the queue, touch the
workbook or use Groq quota. The tests that click Resume, Restart, queue and pause buttons serve fake
reels whose ids start with `E2E`.

| File | Covers |
| --- | --- |
| `main-page.spec.js` | header, processing state, "Your Videos" list vs `/api/videos`, opening a reel, Mood board link |
| `moodboard.spec.js` | board rendering; search vs `/api/catalog/search`, Enter/Escape, empty results, server error |
| `resume-restart.spec.js` | which reels get the buttons, `mode=resume` / `mode=restart`, busy state, completion toast, double click, 429 error |
| `queue.spec.js` | queue rendering, ▲▼ and typed positions, per-reel pause/resume, refused change, top Pause/Resume Preprocessing |

One test is marked `test.fail()`: gibberish searches still return a "100% match" because search
keeps hits relative to the best one with no minimum score. Remove `test.fail()` once that is fixed.
