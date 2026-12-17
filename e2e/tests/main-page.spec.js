// Main page (Reel Studio): read-only checks against the real reel list.
const { test, expect } = require('./fixtures');

test.describe('Main page', () => {
  test('loads the header, processing state and links', async ({ page, api }) => {
    const errors = [];
    page.on('pageerror', (e) => errors.push(e.message));
    await page.goto('/');
    await expect(page).toHaveTitle('Reel Studio');
    await expect(page.locator('#procLabel')).not.toHaveText('');
    await expect(page.locator('#procToggle')).toHaveText(/Pause Preprocessing|Resume Preprocessing/);
    await expect(page.getByRole('link', { name: /Mood board/ })).toHaveAttribute('href', '/moodboard');
    await expect(page.locator('#excelBadge')).toHaveAttribute('href', '/api/catalog/workbook');
    await expect(page.locator('#uiError')).toBeHidden();
    expect(errors, 'uncaught page errors').toEqual([]);
  });

  test('"Your Videos" lists every video the server has', async ({ page, request, api }) => {
    const data = await (await request.get('/api/videos')).json();
    await page.goto('/');
    const rows = page.locator('#igList .ig-item');
    if (!data.items.length) {
      await expect(page.locator('#igList .ig-empty')).toBeVisible();
      return;
    }
    await expect(rows).toHaveCount(data.items.length);
    await expect(rows.first().locator('.ig-name')).toHaveText(data.items[0].title);
    // Rows with missing AI descriptions get their own Resume / Restart buttons.
    const pending = data.items.filter((r) => r.status === 'done' && r.pending).length;
    await expect(page.locator('#igList .ig-pend')).toHaveCount(pending);
  });

  test('opens the newest video on load and another one on click', async ({ page, request, api }) => {
    const { items } = await (await request.get('/api/videos')).json();
    test.skip(items.length < 2, 'needs at least two videos');
    await page.goto('/');
    await expect(page.locator('#resultsContainer')).toBeVisible();
    await expect(page.locator('#igList .ig-item').first()).toHaveClass(/active/);

    const second = items.find((r, i) => i > 0 && r.status === 'done');
    test.skip(!second, 'needs a second finished video');
    await page.locator(`#igList .ig-item[data-key="${second.kind}:${second.id}"]`).click();
    await expect(page.locator(`#igList .ig-item[data-key="${second.kind}:${second.id}"]`)).toHaveClass(/active/);
    await expect(page.locator('#heroTitle')).toHaveText(second.kind === 'reel' ? second.shortcode : second.title);
  });

  test('the Mood board link opens the mood board', async ({ page, api }) => {
    await page.goto('/');
    await page.getByRole('link', { name: /Mood board/ }).click();
    await expect(page).toHaveURL(/\/moodboard$/);
    await expect(page).toHaveTitle('Reel Mood Board');
  });
});
