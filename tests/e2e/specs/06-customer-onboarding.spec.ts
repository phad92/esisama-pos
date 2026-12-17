import { spawn, type ChildProcess } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { expect, test } from '@playwright/test';
import { E2E_ENV } from '../helpers/env.js';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, '../../..');

async function startIsolatedDesktopUi(port: number, dbPath: string): Promise<ChildProcess> {
  const entry = path.join(REPO_ROOT, 'apps', 'desktop', 'dist', 'electron', 'start-ui.js');
  const childEnv: NodeJS.ProcessEnv = { ...process.env };
  delete childEnv.ESISAMA_TERMINAL_ID;
  delete childEnv.ESISAMA_TERMINAL_SECRET;
  delete childEnv.ESISAMA_API_URL;
  delete childEnv.ESISAMA_ENTITLEMENT_PUBLIC_KEY_PEM;
  delete childEnv.WOOPOS_TERMINAL_ID;
  delete childEnv.WOOPOS_HMAC_SECRET;
  delete childEnv.WOOPOS_WP_URL;

  childEnv.ESISAMA_ENV = 'development';
  childEnv.ESISAMA_UI_PORT = String(port);
  childEnv.ESISAMA_DB_PATH = dbPath;
  childEnv.ESISAMA_GRA_MODE = 'mock';
  childEnv.ESISAMA_ALLOW_DEMO = '0';
  childEnv.ESISAMA_FORCE_ONBOARDING = '1';

  const child = spawn(process.execPath, [entry], {
    cwd: REPO_ROOT,
    env: childEnv,
    stdio: 'pipe',
  });

  const url = `http://127.0.0.1:${port}/api/state`;
  for (let i = 0; i < 40; i++) {
    if (child.exitCode !== null) {
      throw new Error(`Isolated Desktop UI exited unexpectedly with code ${child.exitCode}`);
    }
    try {
      const res = await fetch(url);
      if (res.ok) return child;
    } catch {
      // Wait for loopback listener
    }
    await new Promise((r) => setTimeout(r, 250));
  }
  child.kill('SIGTERM');
  throw new Error(`Timed out waiting for isolated Desktop UI at ${url}`);
}

test.describe('06. Customer Onboarding (Cloud Wizard, Desktop Pairing & Assisted Platform)', () => {
  test('Full self-service signup, 8-step setup wizard, Desktop pairing/sync/print, Ready-to-Sell gate, and assisted activation', async ({
    page,
    context,
  }) => {
    const suffix = Date.now().toString().slice(-6);
    const ownerEmail = `owner-${suffix}@goldcoastmart.gh`;
    const cashierEmail = `cashier-${suffix}@goldcoastmart.gh`;
    const desktopPort = 4174;
    const tempDir = fs.mkdtempSync(path.join(os.tmpdir(), 'esisama-e2e-onb-'));
    const tempDbPath = path.join(tempDir, 'terminal.sqlite');
    let desktopChild: ChildProcess | null = null;

    try {
      // 1. Self-service signup + email verification
      await page.goto(`${E2E_ENV.webBaseUrl}/signup`);
      await page.locator('#signup-business-name').fill(`Gold Coast Mart ${suffix}`);
      await page.locator('#signup-owner-name').fill('Kwame Nkrumah');
      await page.locator('#signup-owner-email').fill(ownerEmail);
      await page.locator('#signup-owner-phone').fill('+233 24 555 0101');
      await page.locator('#signup-tin').fill(`C00${suffix}12`);
      await page.locator('#signup-password').fill('StrongPass!2026');
      await page.locator('#signup-confirm-password').fill('StrongPass!2026');
      await page.getByRole('button', { name: /Create Free Trial Account/i }).click();

      await expect(page.getByText(/Business workspace created/i)).toBeVisible();
      await page.locator('[data-testid="dev-verify-link"]').click();
      await expect(page).toHaveURL(/\/onboarding$/, { timeout: 20_000 });
      await expect(page.getByText('Esisama — Business setup')).toBeVisible();

      // 2. Step 1 (Business profile) & Step 2 (Operations & tax)
      await page.getByRole('button', { name: /Save & Continue/i }).click();
      await expect(page.getByRole('heading', { name: /02 · Operations & tax/i })).toBeVisible();
      await page.getByRole('button', { name: /Save & Continue/i }).click();
      await expect(page.getByRole('heading', { name: /03 · First branch/i })).toBeVisible();

      // 3. Step 3: Create Branch KUM01
      const branchSection = page.locator('section').filter({ hasText: '03 · First branch' });
      const branchInputs = branchSection.locator('input');
      await branchInputs.nth(0).fill('KUM01');
      await branchInputs.nth(1).fill('Kumasi Onboarding Branch');
      await page.getByRole('button', { name: /Add Branch/i }).click();
      await expect(branchSection.getByText('KUM01')).toBeVisible();
      await page.getByRole('button', { name: /Continue to Terminal Setup/i }).click();

      // 4. Step 4: Create Register & Terminal + generate single-use pairing code
      await expect(page.getByRole('heading', { name: /04 · Register & terminal pairing/i })).toBeVisible();
      await page.getByRole('button', { name: /Create Terminal & Code/i }).click();
      const pairingBanner = page.locator('[data-testid="pairing-code-banner"]');
      await expect(pairingBanner).toBeVisible();
      const pairingCode = (await page.locator('[data-testid="pairing-code-value"]').textContent())!.trim();
      expect(pairingCode).toMatch(/^ESI-[A-Z0-9]{4}-[A-Z0-9]{4}$/);
      await page.getByRole('button', { name: /Continue to Team Setup/i }).click();

      // 5. Step 5: Add Cashier with 4-digit POS PIN
      await expect(page.getByRole('heading', { name: /05 · Your team/i })).toBeVisible();
      const teamForm = page.locator('form');
      await teamForm.locator('input').nth(0).fill('Ama Cashier');
      await teamForm.locator('input[type="email"]').fill(cashierEmail);
      await teamForm.locator('input[placeholder="2468"]').fill('2468');
      await teamForm.locator('input[type="password"]').fill('StrongPass!2026');
      await page.getByRole('button', { name: /Add Team Member/i }).click();
      await expect(page.getByText('Ama Cashier')).toBeVisible();
      await page.getByRole('button', { name: /Continue to Products/i }).click();

      // 6. Step 6: CSV Bulk Import (Preview + Atomic Commit)
      await expect(page.getByRole('heading', { name: /06 · Products/i })).toBeVisible();
      await page
        .locator('#onboarding-csv-textarea')
        .fill(
          `sku,name,unit_price,tax_class\nRICE-E2E-${suffix},Jasmine Rice 5kg,145.00,standard\nWATER-E2E-${suffix},Voltic Water 750ml,5.00,exempt`,
        );
      await page.locator('[data-testid="csv-preview-btn"]').click();
      await expect(page.locator('[data-testid="csv-preview-summary"]')).toContainText('2 valid');
      await page.locator('[data-testid="csv-commit-btn"]').click();
      await expect(page.getByRole('heading', { name: /06 · Products \(2 active\)/i })).toBeVisible();
      await page.getByRole('button', { name: /Continue to Opening Stock/i }).click();

      // 7. Step 7: Opening Stock
      await expect(page.getByRole('heading', { name: /07 · Opening stock/i })).toBeVisible();
      await page.getByRole('button', { name: /Record Opening Stock/i }).click();
      await expect(page.getByText('Opening stock recorded.')).toBeVisible();
      await page.getByRole('button', { name: /Review Ready-to-Sell Check/i }).click();

      // 8. Step 8: Ready to Sell must stay BLOCKED before Desktop terminal pairs!
      await expect(page.getByRole('heading', { name: /08 · Ready to sell/i })).toBeVisible();
      await expect(page.locator('[data-testid="complete-onboarding-btn"]')).toBeDisabled();

      // 9. Launch isolated fresh Desktop UI and execute 4-step Terminal Activation Wizard
      desktopChild = await startIsolatedDesktopUi(desktopPort, tempDbPath);
      const desktopPage = await context.newPage();
      await desktopPage.goto(`http://127.0.0.1:${desktopPort}`);
      await expect(desktopPage.locator('#onboarding-page')).toBeVisible();

      await desktopPage.locator('#onb-api-url').fill(E2E_ENV.apiBaseUrl);
      await desktopPage.locator('#onb-pairing-code').fill(pairingCode);
      await desktopPage.locator('#onb-device-name').fill('E2E Counter Till');
      await desktopPage.locator('#onb-pair-btn').click();

      await expect(desktopPage.locator('#onb-badge-paired')).toHaveText('Paired');
      const bodyTextAfterPair = (await desktopPage.locator('body').innerText()) ?? '';
      expect(bodyTextAfterPair).not.toContain('est_');

      // Cloud Step 8 must remain BLOCKED after pairing BEFORE Desktop clicks Sync!
      await page.locator('[data-testid="recheck-readiness-btn"]').click();
      await expect(page.getByText(/Terminal paired \(1\/1\)/i)).toBeVisible();
      await expect(page.getByText(/Terminal synced store data & staff \(0\/1\)/i)).toBeVisible();
      await expect(page.locator('[data-testid="complete-onboarding-btn"]')).toBeDisabled();

      await desktopPage.locator('#onb-sync-btn').click();
      await expect(desktopPage.locator('#onb-sync-summary')).toContainText('2 product(s)');
      await expect(desktopPage.locator('#onb-sync-summary')).toContainText('1 cashier(s)');

      await desktopPage.locator('#onb-test-print-btn').click();
      await expect(desktopPage.locator('#onb-badge-hw')).toHaveText('Tested');

      const finishDesktopBtn = desktopPage.locator('#onb-finish-btn');
      await expect(finishDesktopBtn).toBeEnabled();
      await finishDesktopBtn.click();

      // Lands on Desktop Cashier Sign In and signs in with synced cashier PIN 2468!
      await expect(desktopPage.locator('#login-page')).toBeVisible();
      await desktopPage.locator('#login-pin-input').fill('2468');
      await desktopPage.getByRole('button', { name: /Sign In to POS/i }).click();
      await expect(desktopPage.locator('#pos-shell')).toBeVisible();
      await desktopPage.close();

      // 10. Re-check Cloud Ready-to-Sell -> turns GREEN -> Finish Setup -> Dashboard!
      await page.locator('[data-testid="recheck-readiness-btn"]').click();
      await expect(page.getByText(/Terminal synced store data & staff \(1\/1\)/i)).toBeVisible();
      const completeBtn = page.locator('[data-testid="complete-onboarding-btn"]');
      await expect(completeBtn).toBeEnabled();
      await completeBtn.click();
      await expect(page).toHaveURL(/\/$/);
      await expect(page.getByRole('heading', { name: /Dashboard & Daily Reports/i })).toBeVisible();

      // 11. Assisted Platform Operator (JWT login with seeded operator) -> /activate flow
      const opsPage = await context.newPage();
      await opsPage.goto(`${E2E_ENV.webBaseUrl}/platform`);
      await opsPage.locator('#platform-operator-email').fill(E2E_ENV.platformOperatorEmail);
      await opsPage.locator('#platform-operator-password').fill(E2E_ENV.platformOperatorPassword);
      await opsPage.getByRole('button', { name: /Open Operator Console/i }).click();
      await expect(opsPage.getByText('Assisted Tenant Provisioning')).toBeVisible();
      await expect(opsPage.locator('[data-testid="platform-operator-badge"]')).toContainText(
        E2E_ENV.platformOperatorEmail,
      );

      const assistedForm = opsPage.locator('form');
      await assistedForm.locator('input').nth(0).fill(`Assisted Shop ${suffix}`);
      await assistedForm.locator('input').nth(1).fill('Abena Ofori');
      await assistedForm.locator('input[type="email"]').fill(`assisted-${suffix}@tema.gh`);
      await opsPage.getByRole('button', { name: /Create Tenant & Activation Link/i }).click();

      const actBox = opsPage.locator('[data-testid="assisted-activation-box"]');
      await expect(actBox).toBeVisible();
      await opsPage.locator('[data-testid="assisted-activation-route"]').click();
      await expect(opsPage).toHaveURL(/\/activate/);

      await opsPage.locator('#activate-password').fill('AssistedPass!2026');
      await opsPage.locator('#activate-confirm').fill('AssistedPass!2026');
      await opsPage.getByRole('button', { name: /Activate Account & Start Setup/i }).click();
      await expect(opsPage).toHaveURL(/\/onboarding$/, { timeout: 20_000 });
      await opsPage.close();
    } finally {
      if (desktopChild && desktopChild.exitCode === null) {
        desktopChild.kill('SIGTERM');
      }
      try {
        fs.rmSync(tempDir, { recursive: true, force: true, maxRetries: 5, retryDelay: 50 });
      } catch {
        // Ignore transient Windows SQLite lock on temp dir cleanup
      }
    }
  });
});
