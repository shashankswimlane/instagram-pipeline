// Shared fixture: a safety net around every test.
//
// The app runs on real data, so tests may only READ from it. Every non-GET call to /api/ is
// intercepted: a test can answer it with `mockApi`, and anything left unanswered is aborted and
// fails the test. That keeps Sanjana's reels and workbook untouched and makes it impossible for a
// test to start an AI (Groq) job, which would use up the free-tier quota.
const base = require('@playwright/test');

const AI_PATHS = [/\/describe\b/, /\/analyze-(shots|video)\b/, /\/chat-followup\b/, /\/recategorize\b/, /\/catalog\/(bulk|sync|upload)\b/, /\/retry\b/];

const test = base.test.extend({
  api: async ({ page }, use) => {
    const mocks = [];     // { method, pattern, handler }
    const calls = [];     // every intercepted write: { method, url }
    const blocked = [];   // writes nobody mocked (aborted)

    await page.route('**/api/**', async (route) => {
      const req = route.request();
      const method = req.method();
      const url = req.url();
      const mock = mocks.find((m) => (m.method === '*' || m.method === method) && m.pattern.test(url));
      if (mock) {
        if (method !== 'GET') calls.push({ method, url });
        return mock.handler(route, req);
      }
      if (method === 'GET' && !AI_PATHS.some((p) => p.test(url))) return route.continue();
      if (/\/client-log$/.test(url)) return route.fulfill({ status: 204, body: '' });   // UI telemetry only
      blocked.push({ method, url });
      return route.abort('blockedbyclient');
    });

    const api = {
      calls,
      blocked,
      /** Answer requests matching `pattern` (RegExp). `body` may be an object or a function(route, req). */
      mock(method, pattern, body, status = 200) {
        const handler = typeof body === 'function'
          ? body
          : (route) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
        mocks.unshift({ method, pattern, handler });   // later mocks win
      },
      writes(pattern) { return calls.filter((c) => pattern.test(c.url)); },
    };
    await use(api);
    base.expect(blocked, 'a test tried to change real data or start an AI job').toEqual([]);
  },
});

module.exports = { test, expect: base.expect };
