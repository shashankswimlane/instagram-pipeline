// Resume / Restart on reels whose AI descriptions are pending.
// The describe call is mocked: no real job starts and no Groq quota is used.
const { test, expect } = require('./fixtures');
const { reelRow, fakeVideoList } = require('./helpers');

const PENDING = 'E2EPENDING1';
const DONE = 'E2EDONE1';

test.describe('Resume / Restart', () => {
  let setList;
  test.beforeEach(async ({ api }) => {
    setList = fakeVideoList(api, [
      reelRow(PENDING, { described: 2, pending: true, prompt_ok: false }),
      reelRow(DONE),
    ]);
  });

  test('only pending reels get the buttons', async ({ page, api }) => {
    await page.goto('/');
    const pend = page.locator('#igList .ig-pend');
    await expect(pend).toHaveCount(1);
    await expect(page.locator(`#igList .ig-item[data-key="reel:${PENDING}"] .ig-status`)).toHaveText('pending');
    await expect(page.locator(`#igList .ig-item[data-key="reel:${PENDING}"] .ig-sub`)).toContainText('2/6 described');
    await expect(pend.getByRole('button', { name: 'Resume' })).toBeEnabled();
    await expect(pend.getByRole('button', { name: 'Restart' })).toBeEnabled();
  });

  test('Resume asks for the missing shots only, shows progress, then announces completion', async ({ page, api }) => {
    api.mock('POST', /\/describe\?mode=resume/, { ok: true, already: false });
    await page.goto('/');
    const pend = page.locator('#igList .ig-pend');
    await pend.getByRole('button', { name: 'Resume' }).click();

    await expect.poll(() => api.writes(/\/describe/).map((c) => new URL(c.url).pathname + new URL(c.url).search))
      .toEqual([`/api/videos/reel/${PENDING}/describe?mode=resume`]);
    await expect(page.locator('.toast-msg', { hasText: 'Resuming the missing descriptions…' })).toBeVisible();
    await expect(pend.getByRole('button', { name: 'Resuming…' })).toBeDisabled();
    await expect(pend.getByRole('button', { name: 'Restart' })).toBeDisabled();

    // The server picks it up, then finishes it.
    setList([reelRow(PENDING, { status: 'processing', described: 2, pending: true }), reelRow(DONE)]);
    await expect(page.locator(`#igList .ig-item[data-key="reel:${PENDING}"] .ig-status`)).toHaveText('processing', { timeout: 10_000 });
    setList([reelRow(PENDING), reelRow(DONE)]);
    await expect(page.locator('.toast-msg', { hasText: `✓ ${PENDING}: all descriptions are done` })).toBeVisible({ timeout: 10_000 });
    await expect(page.locator('#igList .ig-pend')).toHaveCount(0);
  });

  test('Restart sends mode=restart', async ({ page, api }) => {
    api.mock('POST', /\/describe\?mode=restart/, { ok: true });
    await page.goto('/');
    await page.locator('#igList .ig-pend').getByRole('button', { name: 'Restart' }).click();
    await expect.poll(() => api.writes(/\/describe/).length).toBe(1);
    expect(api.writes(/\/describe/)[0].url).toContain(`/api/videos/reel/${PENDING}/describe?mode=restart`);
    await expect(page.locator('.toast-msg', { hasText: 'Restarting the analysis…' })).toBeVisible();
  });

  test('a double click sends only one request', async ({ page, api }) => {
    api.mock('POST', /\/describe/, async (route) => {
      await new Promise((r) => setTimeout(r, 500));
      await route.fulfill({ contentType: 'application/json', body: '{"ok":true}' });
    });
    await page.goto('/');
    await page.locator('#igList .ig-pend').getByRole('button', { name: 'Resume' }).dblclick();
    await page.waitForTimeout(800);
    expect(api.writes(/\/describe/)).toHaveLength(1);
  });

  test('when another video is being analysed, the error is shown and the buttons come back', async ({ page, api }) => {
    api.mock('POST', /\/describe/, { detail: 'busy' }, 429);
    await page.goto('/');
    const pend = page.locator('#igList .ig-pend');
    await pend.getByRole('button', { name: 'Resume' }).click();
    await expect(page.locator('#uiError')).toContainText('Another video is being analysed right now');
    await expect(pend.getByRole('button', { name: 'Resume' })).toBeEnabled();
    await expect(pend.getByRole('button', { name: 'Restart' })).toBeEnabled();
  });
});
