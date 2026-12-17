// Fake data for the tests that click buttons with side effects. The ids start with E2E so they can
// never match one of Sanjana's real reels.
function reelRow(id, extra = {}) {
  return {
    kind: 'reel', id, shortcode: id, title: id, url: `https://www.instagram.com/reel/${id}/`,
    status: 'done', message: 'ok', created_at: '2026-12-11 10:00:00', updated_at: '2026-12-11 10:05:00',
    duration: 12.5, shots: 6, described: 6, pending: false, prompt_ok: true, job_id: null,
    queue_pos: null, held: false, thumb: null, ...extra,
  };
}

/** Serve a fake "Your Videos" list. Returns a setter to change it between polls. */
function fakeVideoList(api, rows) {
  let current = rows;
  api.mock('GET', /\/api\/videos(\?|$)/, (route) => route.fulfill({
    contentType: 'application/json', body: JSON.stringify({ pipeline_online: true, items: current }),
  }));
  // The page opens the newest reel on load; the fake reels have no details on the server.
  api.mock('GET', /\/api\/instagram\/reels\/E2E/, { detail: 'test reel' }, 404);
  return (next) => { current = next; };
}

/** Serve a fake processing state (the queue lives inside it). Returns a setter. */
function fakeProcessing(api, state) {
  let current = state;
  api.mock('GET', /\/api\/processing(\?|$)/, (route) => route.fulfill({
    contentType: 'application/json', body: JSON.stringify(current),
  }));
  return (next) => { current = typeof next === 'function' ? next(current) : next; };
}

module.exports = { reelRow, fakeVideoList, fakeProcessing };
