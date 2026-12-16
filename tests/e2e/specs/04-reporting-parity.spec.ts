import fs from 'node:fs';
import path from 'node:path';
import { expect, test } from '@playwright/test';
import { EsisamaApiClient } from '../helpers/api-client.js';
import { E2E_ENV } from '../helpers/env.js';

interface DailySummaryReport {
  date: string;
  currency: string;
  sales_count: number;
  subtotal_minor: number;
  discount_minor: number;
  net_minor: number;
  nhil_minor: number;
  getfund_minor: number;
  vat_minor: number;
  gross_sales_minor: number;
  returns_total_minor: number;
  net_collected_minor: number;
  tenders: Array<{
    method: string;
    status: string;
    count: number;
    amount_minor: number;
  }>;
}

function parseGhsTextToMinor(text: string): number {
  const cleaned = text.replace(/[^0-9.-]/g, '');
  return Math.round(Number(cleaned || '0') * 100);
}

test.describe('04. Daily Sales, Tender & Act 1151 Tax Summary Parity (Desktop vs Cloud)', () => {
  test('Cloud Web Dashboard & API daily report reconcile with Desktop POS summary and Act 1151 math', async ({
    page,
  }) => {
    const adminApi = new EsisamaApiClient();
    await adminApi.login(E2E_ENV.adminEmail, E2E_ENV.adminPassword);

    const todayUtc = new Date().toISOString().slice(0, 10);
    const cloudSummaryRes = await adminApi.request<DailySummaryReport>(
      'GET',
      `/api/v1/reports/daily-summary?date=${todayUtc}`,
    );
    expect(cloudSummaryRes.status).toBe(200);
    expect(cloudSummaryRes.json.ok).toBe(true);

    const cloud = cloudSummaryRes.json.data!;
    // Invariant: net + nhil + getfund + vat == gross_sales_minor (0 pesewa drift)
    expect(cloud.net_minor + cloud.nhil_minor + cloud.getfund_minor + cloud.vat_minor).toBe(
      cloud.gross_sales_minor,
    );
    expect(cloud.sales_count).toBeGreaterThan(0);

    const tenderSumMinor = cloud.tenders.reduce((sum, t) => sum + t.amount_minor, 0);
    expect(tenderSumMinor).toBe(cloud.gross_sales_minor);

    // Inspect Desktop POS Reports view to confirm Desktop Act 1151 totals are populated & consistent
    await page.goto(E2E_ENV.desktopUiUrl);
    if (await page.locator('#login-page').isVisible()) {
      const options = await page.locator('#login-cashier-select option').allTextContents();
      const targetIdx = options.findIndex((t) => /owner|admin|supervisor/i.test(t));
      const selectIndex = targetIdx >= 0 ? targetIdx : 0;
      const pinToUse = targetIdx >= 0 ? E2E_ENV.ownerPin : E2E_ENV.cashierPin;
      await page.locator('#login-cashier-select').selectOption({ index: selectIndex });
      await page.locator('#login-pin-input').fill(pinToUse);
      await page.getByRole('button', { name: /Sign In to POS/i }).click();
    }
    await expect(page.locator('#pos-shell')).toBeVisible();
    await page.locator('button.tab-btn[data-tab="reports"]').click();

    const deskGross = parseGhsTextToMinor((await page.locator('#rep-gross').textContent()) ?? '0');
    const deskNet = parseGhsTextToMinor((await page.locator('#rep-net').textContent()) ?? '0');
    const deskNhil = parseGhsTextToMinor((await page.locator('#rep-nhil').textContent()) ?? '0');
    const deskGetfund = parseGhsTextToMinor((await page.locator('#rep-getfund').textContent()) ?? '0');
    const deskVat = parseGhsTextToMinor((await page.locator('#rep-vat').textContent()) ?? '0');

    expect(deskNet + deskNhil + deskGetfund + deskVat).toBe(deskGross);
    expect(deskGross).toBeGreaterThan(0);
    // Cloud includes Desktop synced sales plus API-created sales; Desktop gross <= Cloud gross
    expect(cloud.gross_sales_minor).toBeGreaterThanOrEqual(deskGross);

    // Verify Web Admin Dashboard renders daily totals & Act 1151 tax labels
    await page.goto(`${E2E_ENV.webBaseUrl}/login`);
    await page.locator('#login-email').fill(E2E_ENV.adminEmail);
    await page.locator('#login-password').fill(E2E_ENV.adminPassword);
    await page.getByRole('button', { name: /Sign In to Esisama/i }).click();

    await expect(page.getByText(/Ghana Act 1151 Tax Breakdown/i)).toBeVisible();
    await expect(page.getByText(/NHIL \(2\.5%\)/i)).toBeVisible();
    await expect(page.getByText(/GETFund \(2\.5%\)/i)).toBeVisible();
    await expect(page.getByText(/VAT \(15\.0%\)/i)).toBeVisible();
    await expect(page.getByText(/Tender Breakdown \(Cash vs MoMo\)/i)).toBeVisible();

    // Update live Web Admin Dashboard screenshot with populated post-sale totals
    fs.mkdirSync(E2E_ENV.screenshotDir, { recursive: true });
    await page.screenshot({
      path: path.join(E2E_ENV.screenshotDir, 'e2e-web-admin.png'),
      fullPage: true,
    });
  });
});
