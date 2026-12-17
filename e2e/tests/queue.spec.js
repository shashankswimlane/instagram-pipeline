// Processing queue and the top Pause / Resume Preprocessing button.
// The queue state is faked and every queue change is mocked, so the real queue is never touched.
const { test, expect } = require('./fixtures');
const { fakeProcessing } = require('./helpers');

const q = (shortcode, status, position, held = false) => ({ shortcode, status, position, held });
const STATE = {
  state: 'running', label: 'Processing', paused: false, pipeline_online: true,
  job: { video: 'video_20261211_100000_E2ENOW.mp4', stage: 'shots', current: 1, total: 5, paused: false },
  queue: [q('E2ENOW', 'processing', null), q('E2EQ1', 'queued', 1), q('E2EQ2', 'queued', 2), q('E2EQ3', 'queued', 3, true)],
};

test.describe('Processing queue', () => {
  let setProc;
  test.beforeEach(async ({ api }) => { setProc = fakeProcessing(api, STATE); });

  test('shows the running reel, the waiting reels and the held one', async ({ page, api }) => {
    await page.goto('/');
    const panel = page.locator('#qPanel');
    await expect(panel).toBeVisible();
    await expect(page.locator('#qCount')).toHaveText('3 waiting');
    const items = page.locator('#qList .q-item');
    await expect(items).toHaveCount(4);
    await expect(items.nth(0)).toHaveClass(/processing/);
    await expect(items.nth(0).locator('.q-state')).toHaveText('Processing now');
    await expect(items.nth(1).locator('.q-pos')).toHaveValue('1');
    await expect(items.nth(1).getByRole('button', { name: '▲' })).toBeDisabled();
    await expect(items.nth(3).getByRole('button', { name: '▼' })).toBeDisabled();
    await expect(items.nth(3)).toHaveClass(/held/);
    await expect(items.nth(3).locator('.q-state')).toHaveText('Paused');
    await expect(items.nth(3).getByRole('button', { name: '▶ Resume' })).toBeVisible();
    await expect(page.locator('#procDetail')).toContainText('E2ENOW · shot 2 of 5');
    await expect(page.locator('#procDetail')).toContainText('3 reels waiting');
  });

  test('▼ moves a reel down one place', async ({ page, api }) => {
    api.mock('POST', /\/api\/instagram\/reels\/E2EQ1\/move/, { ok: true });
    await page.goto('/');
    await page.locator('#qList .q-item').nth(1).getByRole('button', { name: '▼' }).click();
    await expect.poll(() => api.writes(/\/move/).map((c) => new URL(c.url).pathname + new URL(c.url).search))
      .toEqual(['/api/instagram/reels/E2EQ1/move?position=2']);
  });

  test('typing a queue number moves the reel there', async ({ page, api }) => {
    api.mock('POST', /\/move/, { ok: true });
    await page.goto('/');
    const pos = page.locator('#qList .q-item').nth(1).locator('.q-pos');
    await pos.fill('3');
    await pos.press('Enter');
    await expect.poll(() => api.writes(/\/move/).map((c) => new URL(c.url).search)).toEqual(['?position=3']);
  });

  test('Pause holds one reel and Resume releases it', async ({ page, api }) => {
    api.mock('POST', /\/(hold|release)$/, { ok: true });
    await page.goto('/');
    await page.locator('#qList .q-item').nth(2).getByRole('button', { name: '⏸ Pause' }).click();
    await expect.poll(() => api.writes(/\/hold$/).length).toBe(1);
    expect(api.writes(/\/hold$/)[0].url).toContain('/api/instagram/reels/E2EQ2/hold');

    await page.locator('#qList .q-item').nth(3).getByRole('button', { name: '▶ Resume' }).click();
    await expect.poll(() => api.writes(/\/release$/).length).toBe(1);
    expect(api.writes(/\/release$/)[0].url).toContain('/api/instagram/reels/E2EQ3/release');
  });

  test('a refused queue change is reported', async ({ page, api }) => {
    api.mock('POST', /\/move/, { detail: 'reel is not in the queue' }, 409);
    await page.goto('/');
    await page.locator('#qList .q-item').nth(1).getByRole('button', { name: '▼' }).click();
    await expect(page.locator('#uiError')).toContainText('Could not change the queue: reel is not in the queue');
  });

  test('an empty queue hides the panel', async ({ page, api }) => {
    setProc({ ...STATE, state: 'idle', label: 'Idle', job: null, queue: [] });
    await page.goto('/');
    await expect(page.locator('#procLabel')).toHaveText('Idle');
    await expect(page.locator('#qPanel')).toBeHidden();
  });
});

test.describe('Pause / Resume Preprocessing', () => {
  test('toggles between pause and resume', async ({ page, api }) => {
    const setProc = fakeProcessing(api, STATE);
    const paused = { ...STATE, state: 'paused', label: 'Paused', paused: true };
    api.mock('POST', /\/api\/processing\/pause$/, (route) => { setProc(paused); return route.fulfill({ contentType: 'application/json', body: JSON.stringify(paused) }); });
    api.mock('POST', /\/api\/processing\/resume$/, (route) => { setProc(STATE); return route.fulfill({ contentType: 'application/json', body: JSON.stringify(STATE) }); });

    await page.goto('/');
    const toggle = page.locator('#procToggle');
    await expect(toggle).toHaveText('⏸ Pause Preprocessing');
    await toggle.click();
    await expect(toggle).toHaveText('▶ Resume Preprocessing');
    await expect(page.locator('#procLabel')).toHaveText('Paused');
    await expect(page.locator('#qList .q-item').nth(0).locator('.q-state')).toHaveText('Paused (top button)');
    await toggle.click();
    await expect(toggle).toHaveText('⏸ Pause Preprocessing');
    expect(api.calls.map((c) => new URL(c.url).pathname).filter((p) => p.startsWith('/api/processing')))
      .toEqual(['/api/processing/pause', '/api/processing/resume']);
  });
});
