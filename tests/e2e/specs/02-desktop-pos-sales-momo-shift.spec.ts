import fs from 'node:fs';
import path from 'node:path';
import { expect, test } from '@playwright/test';
import { EsisamaApiClient } from '../helpers/api-client.js';
import { verifyEntitlementSnapshotSignature, type SignedEntitlementSnapshot } from '../helpers/ed25519.js';
import { E2E_ENV, generateUuidV7 } from '../helpers/env.js';
import { dispatchSimulatedMomoWebhook } from '../helpers/momo-webhook.js';
import { readSharedE2EState, writeSharedE2EState } from '../helpers/state.js';

test.describe('02. Desktop POS Sales, Offline Negative Stock, MoMo Gate, Return/Void & Shift Close', () => {
  test('Desktop POS syncs catalogue & Ed25519 entitlement, opens shift, executes cash & MoMo sales, return/void, and closes shift', async ({
    page,
  }) => {
    const state = readSharedE2EState();
    test.skip(!state.terminalId || !state.terminalSecret, 'Requires 01-web-admin-provisioning state');

    const terminalApi = new EsisamaApiClient();
    terminalApi.setTerminalCredentials(state.terminalId!, state.terminalSecret!);

    // 1. Verify Terminal Sync Bootstrap & Ed25519 Signed Entitlement Snapshot
    const bootstrap = await terminalApi.request<{
      entitlement_snapshot: SignedEntitlementSnapshot;
      products: Array<{ variant_id: string; sku: string }>;
      cashiers: Array<{ id: string; role: string }>;
      tax_configurations: Array<{ id: string }>;
    }>('GET', '/api/v1/sync/bootstrap', { useTerminalAuth: true });

    expect(bootstrap.status).toBe(200);
    expect(bootstrap.json.ok).toBe(true);
    const snapshot = bootstrap.json.data!.entitlement_snapshot;
    expect(snapshot.payload.subscription_status).toBe('active');
    expect(snapshot.payload.terminal_id).toBe(state.terminalId);

    const publicKeyPem = process.env.ENTITLEMENT_ED25519_PUBLIC_KEY_PEM?.replace(/\\n/g, '\n');
    if (publicKeyPem) {
      expect(verifyEntitlementSnapshotSignature(snapshot, publicKeyPem)).toBe(true);
    }

    const taxConfigId = bootstrap.json.data!.tax_configurations[0]?.id;
    expect(bootstrap.json.data!.products.some((p) => p.variant_id === state.variantId)).toBe(true);

    // 2. Open Live Desktop POS UI, Sync & Sign In with Cashier/Owner PIN
    await page.goto(E2E_ENV.desktopUiUrl);
    await expect(page.locator('#login-page:visible, #pos-shell:visible').first()).toBeVisible();

    if (await page.locator('#login-page').isVisible()) {
      const options = await page.locator('#login-cashier-select option').allTextContents();
      const targetIdx = options.findIndex((t) => /owner|admin|supervisor/i.test(t));
      const selectIndex = targetIdx >= 0 ? targetIdx : 0;
      const pinToUse = targetIdx >= 0 ? E2E_ENV.ownerPin : state.cashierPin ?? E2E_ENV.cashierPin;
      await page.locator('#login-cashier-select').selectOption({ index: selectIndex });
      await page.locator('#login-pin-input').fill(pinToUse);
      await page.getByRole('button', { name: /Sign In to POS/i }).click();
    }

    await expect(page.locator('#pos-shell')).toBeVisible();

    // Trigger immediate Sync Now on Desktop POS to pull newly created product & entitlement
    await page.locator('#sync-now-btn').click();
    await expect(page.locator('#entitlement-pill')).toContainText(/Active|Grace/i);

    // Open Shift on Desktop POS if not already open
    await page.locator('button.tab-btn[data-tab="shift"]').click();
    if (await page.locator('#resume-shift-btn').isVisible()) {
      await page.locator('#resume-shift-btn').click();
      await page.locator('#resume-dialog-confirm').click();
    } else if (await page.locator('#open-shift-btn').isEnabled()) {
      await page.locator('#open-shift-btn').click();
      await page.locator('#opening-float-input').fill('100.00');
      await page.locator('#shift-dialog-confirm').click();
    }
    await expect(page.locator('#shift-pill')).toContainText(/Shift: Open/i);

    // Switch back to Register view and verify product synced down
    await page.locator('button.tab-btn[data-tab="register"]').click();
    await page.locator('#product-search').fill(state.barcode!);
    await page.waitForTimeout(300);

    // Capture live Desktop POS screenshot
    fs.mkdirSync(E2E_ENV.screenshotDir, { recursive: true });
    await page.screenshot({
      path: path.join(E2E_ENV.screenshotDir, 'e2e-desktop-pos.png'),
      fullPage: true,
    });

    // 3. Complete Online Cash Sale via Desktop POS UI (consumes 1 unit: stock 1 -> 0)
    await page.locator('.product-card', { hasText: state.productName! }).first().click();
    await expect(page.locator('#charge-btn')).toBeEnabled();
    await page.locator('#charge-btn').click();
    await page.locator('#pay-method-cash').click();
    await page.locator('#confirm-sale-btn').click();

    await expect(page.locator('#receipt-dialog')).toBeVisible();
    await page.locator('#receipt-close-btn').click();

    // 4. Simulate Cloud Disconnect via Desktop Connector Settings -> Offline Cash Sale with Negative-Stock Warning (stock 0 -> -1)
    await page.locator('button.tab-btn[data-tab="settings"]').click();
    await page.locator('button.settings-nav-btn[data-settings-tab="sync"]').click();
    await page.locator('#cfg-api-url').fill('http://127.0.0.1:18999');
    await page.locator('#connector-form button[type="submit"]').click();
    await page.locator('button.tab-btn[data-tab="register"]').click();

    await page.locator('.product-card', { hasText: state.productName! }).first().click();
    await expect(page.locator('#cart-oversell-banner')).toBeVisible();
    await expect(page.locator('#cart-oversell-banner')).toContainText(/Negative stock warning/i);
    await page.locator('#charge-btn').click();
    await page.locator('#pay-method-cash').click();
    await page.locator('#confirm-sale-btn').click();
    await expect(page.locator('#receipt-dialog')).toBeVisible();
    await page.locator('#receipt-close-btn').click();
    await expect(page.locator('#outbox-pill')).toContainText(/[1-9]\d*\s+pend/i);

    // Restore live Cloud API URL and drain Desktop's queued offline sales cleanly
    await page.locator('button.tab-btn[data-tab="settings"]').click();
    await page.locator('button.settings-nav-btn[data-settings-tab="sync"]').click();
    await page.locator('#cfg-api-url').fill(E2E_ENV.apiBaseUrl);
    await page.locator('#connector-form button[type="submit"]').click();
    await page.locator('button.tab-btn[data-tab="register"]').click();

    await page.locator('#sync-now-btn').click();
    await expect(page.locator('#outbox-pill')).toContainText(/Outbox:\s*0\s+pending/i);

    // 5. MoMo Pending Blocks Release -> Signed Webhook Confirms -> Completes Release
    const adminApi = new EsisamaApiClient();
    await adminApi.login(E2E_ENV.adminEmail, E2E_ENV.adminPassword);

    // Ensure an active shift exists in Cloud for API-level MoMo sale & release verification
    const shiftOpenRes = await adminApi.request<{ shift_id: string }>('POST', '/api/v1/shifts/open', {
      body: {
        terminal_id: state.provisionedTerminalId ?? state.terminalId,
        opening_float: '50.00',
      },
    });
    expect([200, 201]).toContain(shiftOpenRes.status);
    const cloudShiftId = shiftOpenRes.json.data!.shift_id;

    const momoSaleId = generateUuidV7();
    const momoPaymentId = generateUuidV7();
    const momoSaleRes = await adminApi.request<{
      sale_id: string;
      receipt_number: string;
      goods_released_allowed: boolean;
    }>('POST', '/api/v1/sales', {
      idempotencyKey: momoSaleId,
      body: {
        sale_id: momoSaleId,
        terminal_id: state.provisionedTerminalId ?? state.terminalId,
        shift_id: cloudShiftId,
        cashier_id: state.cashierId ?? state.adminUserId,
        tax_configuration_id: taxConfigId,
        prices_include_tax: true,
        items: [
          {
            variant_id: state.variantId,
            quantity: 1,
            unit_price_minor: 6000,
            line_discount_minor: 0,
            tax_class: 'standard',
          },
        ],
        payments: [],
      },
    });
    expect(momoSaleRes.status).toBe(201);

    // Initiate asynchronous MoMo payment (returns status = 'pending')
    const momoInit = await adminApi.request<{
      payment_id: string;
      provider_ref: string;
      status: string;
      goods_released_allowed: boolean;
    }>('POST', '/api/v1/payments/momo/initiate', {
      idempotencyKey: momoPaymentId,
      body: {
        sale_id: momoSaleId,
        payment_id: momoPaymentId,
        provider: 'simulator',
        amount_minor: 6000,
        currency: 'GHS',
        customer_phone: '0241234567',
      },
    });
    expect(momoInit.status).toBe(201);
    expect(momoInit.json.data!.status).toBe('pending');
    expect(momoInit.json.data!.goods_released_allowed).toBe(false);

    // Release check MUST block while MoMo payment is pending (403 MOMO_NOT_CONFIRMED)
    const blockedRelease = await adminApi.request(
      'POST',
      `/api/v1/sales/${momoSaleId}/release`,
    );
    expect(blockedRelease.status).toBe(403);
    expect(blockedRelease.json.error?.code).toBe('MOMO_NOT_CONFIRMED');

    // Simulated HMAC-SHA256 signed webhook confirms MoMo payment
    const webhookRes = await dispatchSimulatedMomoWebhook({
      paymentId: momoPaymentId,
      providerRef: momoInit.json.data!.provider_ref,
      status: 'confirmed',
      amountMinor: 6000,
    });
    expect(webhookRes.status).toBe(200);

    // Status poll reflects confirmed & release succeeds
    const pollRes = await adminApi.request<{ status: string; goods_released_allowed: boolean }>(
      'GET',
      `/api/v1/payments/${momoPaymentId}/status`,
    );
    expect(pollRes.status).toBe(200);
    expect(pollRes.json.data!.status).toBe('confirmed');
    expect(pollRes.json.data!.goods_released_allowed).toBe(true);

    const releaseOk = await adminApi.request<{ goods_released_allowed: boolean }>(
      'POST',
      `/api/v1/sales/${momoSaleId}/release`,
    );
    expect(releaseOk.status).toBe(200);
    expect(releaseOk.json.data!.goods_released_allowed).toBe(true);

    // 6. Partial/Full Return (Credit Note CN-...) and Void on a separate sale
    const detailRes = await adminApi.request<{
      items: Array<{ id: string; quantity: number }>;
    }>('GET', `/api/v1/sales/${momoSaleId}`);
    expect(detailRes.status).toBe(200);
    const firstItemId = detailRes.json.data!.items[0].id;

    const returnRes = await adminApi.request<{ credit_note_number: string }>(
      'POST',
      `/api/v1/sales/${momoSaleId}/returns`,
      {
        body: {
          reason: 'E2E customer return verification',
          refund_method: 'CASH',
          items: [{ sale_item_id: firstItemId, quantity: 1, restock: true }],
        },
      },
    );
    expect(returnRes.status).toBe(201);
    expect(returnRes.json.data!.credit_note_number).toMatch(/^CN-/);

    // Create a sale to void cleanly
    const voidTargetId = generateUuidV7();
    const voidTargetRes = await adminApi.request('POST', '/api/v1/sales', {
      idempotencyKey: voidTargetId,
      body: {
        sale_id: voidTargetId,
        terminal_id: state.provisionedTerminalId ?? state.terminalId,
        shift_id: cloudShiftId,
        cashier_id: state.cashierId ?? state.adminUserId,
        tax_configuration_id: taxConfigId,
        prices_include_tax: true,
        items: [
          {
            variant_id: state.variantId,
            quantity: 1,
            unit_price_minor: 6000,
            line_discount_minor: 0,
            tax_class: 'standard',
          },
        ],
        payments: [{ method: 'CASH', amount_minor: 6000, received_minor: 6000, change_minor: 0 }],
      },
    });
    expect(voidTargetRes.status).toBe(201);

    const voidRes = await adminApi.request<{ status: string }>(
      'POST',
      `/api/v1/sales/${voidTargetId}/void`,
      { body: { reason: 'E2E void audit verification' } },
    );
    expect(voidRes.status).toBe(200);
    expect(voidRes.json.data!.status).toBe('VOIDED');

    // 7. Close Shift Cash-Up on Desktop POS & Cloud
    await page.locator('button.tab-btn[data-tab="shift"]').click();
    await page.locator('#close-shift-btn').click();
    await page.locator('#closing-cash-input').fill('220.00');
    await page.locator('#close-shift-confirm').click();
    await expect(page.locator('#zreport-card')).toBeVisible();

    const closeCloudShift = await adminApi.request<{ status: string }>(
      'POST',
      `/api/v1/shifts/${cloudShiftId}/close`,
      { body: { closing_cash: '50.00' } },
    );
    expect(closeCloudShift.status).toBe(200);
    expect(closeCloudShift.json.data!.status).toBe('CLOSED');

    writeSharedE2EState({ taxConfigurationId: taxConfigId, shiftId: cloudShiftId });
  });
});
