import { expect, test } from '@playwright/test';

test('serves the compiled page, styles and timestamped health result', async ({ page }) => {
  const response = await page.goto('/');

  expect(response.status()).toBe(200);
  await expect(page.getByRole('heading', { name: 'Technical Intelligence Engine' })).toBeVisible();
  await expect(page.getByRole('main')).toHaveCSS('background-color', 'rgb(23, 28, 35)');
  await expect(page.getByText('Local service at page load')).toBeVisible();
  await expect(page.getByRole('status')).toHaveText('Operational');
  await expect(page.locator('time')).toBeVisible();
  await expect(page.locator('time')).toHaveAttribute('datetime', /^\d{4}-\d{2}-\d{2}T/);
  expect(await page.locator('body').evaluate((body) => body.scrollWidth)).toBeLessThanOrEqual(
    (await page.viewportSize()).width,
  );

  const health = await page.request.get('/health');
  await expect(health).toBeOK();
  expect(await health.json()).toEqual({ status: 'ok' });
});

test('shows an unavailable service when the health request fails', async ({ page }) => {
  await page.route('**/health', (route) => route.fulfill({ status: 503 }));
  await page.goto('/');

  await expect(page.getByRole('status')).toHaveText('Unavailable');
});
