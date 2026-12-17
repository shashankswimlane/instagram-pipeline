// Mood board and its similarity search. Search is local TF-IDF (no AI call), so it runs on real data.
const { test, expect } = require('./fixtures');

test.describe('Mood board', () => {
  test('renders the board from the catalog', async ({ page, request, api }) => {
    const board = await (await request.get('/api/catalog/moodboard')).json();
    const errors = [];
    page.on('pageerror', (e) => errors.push(e.message));
    await page.goto('/moodboard');
    await expect(page.locator('#board .empty', { hasText: 'Loading' })).toHaveCount(0);
    await expect(page.locator('#statbar')).not.toBeEmpty();
    const tiles = page.locator('#board .reel');
    if (JSON.stringify(board).includes('"id"')) await expect(tiles.first()).toBeVisible();
    // Every tile links to an existing page and carries a reel id.
    const n = await tiles.count();
    for (let i = 0; i < Math.min(n, 5); i++) {
      await expect(tiles.nth(i)).toHaveAttribute('data-id', /.+/);
      await expect(tiles.nth(i)).toHaveAttribute('href', /.+/);
    }
    expect(errors, 'uncaught page errors').toEqual([]);
  });
});

test.describe('Search', () => {
  test('shows the same matches as the search API, then clears', async ({ page, request, api }) => {
    const q = 'jewellery';
    const expected = await (await request.get(`/api/catalog/search?q=${q}&limit=50`)).json();
    await page.goto('/moodboard');
    await expect(page.locator('#board .empty', { hasText: 'Loading' })).toHaveCount(0);

    await page.getByRole('searchbox', { name: 'Search reels by similarity' }).fill(q);
    await expect(page.locator('#searchClear')).toBeVisible();
    await page.getByRole('button', { name: 'Search', exact: true }).click();

    const hit = page.locator('#searchHit');
    await expect(hit).toBeVisible();
    await expect(hit).toContainText(`Showing ${expected.count} similar reel`);
    await expect(hit).toContainText(q);
    await expect(page.locator('body')).toHaveClass(/searching/);
    await expect(page.locator('#board .reel')).toHaveCount(expected.count);
    if (expected.count) {
      await expect(page.locator('#board .reel').first()).toHaveAttribute('data-id', expected.results[0].id);
    }

    await page.locator('#searchClear').click();
    await expect(hit).toBeHidden();
    await expect(page.locator('body')).not.toHaveClass(/searching/);
    await expect(page.getByRole('searchbox', { name: 'Search reels by similarity' })).toHaveValue('');
  });

  test('Enter searches and Escape clears', async ({ page, api }) => {
    await page.goto('/moodboard');
    const box = page.getByRole('searchbox', { name: 'Search reels by similarity' });
    await box.fill('outfit');
    await box.press('Enter');
    await expect(page.locator('#searchHit')).toBeVisible();
    await box.press('Escape');
    await expect(page.locator('#searchHit')).toBeHidden();
  });

  test('a query with no matches explains what to try', async ({ page, api }) => {
    api.mock('GET', /\/api\/catalog\/search/, { query: 'nothing', count: 0, results: [], min_match: 0.6, hidden_below_min: 0 });
    await page.goto('/moodboard');
    const box = page.getByRole('searchbox', { name: 'Search reels by similarity' });
    await box.fill('nothing');
    await box.press('Enter');
    await expect(page.locator('#searchHit')).toContainText('Showing 0 similar reels');
    await expect(page.locator('#board .empty')).toContainText('Nothing is similar');
    await page.locator('#searchReset2').click();
    await expect(page.locator('#searchHit')).toBeHidden();
  });

  // Match % is absolute (how much of the query a reel contains), so gibberish matches nothing.
  test('gibberish finds nothing', async ({ request }) => {
    const res = await (await request.get('/api/catalog/search?q=zqxvbnmplk&limit=50')).json();
    expect(res.count).toBe(0);
  });

  test('a server error is shown, not swallowed', async ({ page, api }) => {
    api.mock('GET', /\/api\/catalog\/search/, { detail: 'boom' }, 500);
    await page.goto('/moodboard');
    const box = page.getByRole('searchbox', { name: 'Search reels by similarity' });
    await box.fill('jewellery');
    await box.press('Enter');
    await expect(page.locator('#searchHit')).toHaveText('Search failed: HTTP 500');
    await expect(page.getByRole('button', { name: 'Search', exact: true })).toBeEnabled();
  });
});
