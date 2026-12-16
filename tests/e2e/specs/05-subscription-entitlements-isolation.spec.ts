import { expect, test } from '@playwright/test';
import { EsisamaApiClient } from '../helpers/api-client.js';
import { verifyEntitlementSnapshotSignature, type SignedEntitlementSnapshot } from '../helpers/ed25519.js';
import { E2E_ENV, generateUuidV7 } from '../helpers/env.js';
import { readSharedE2EState } from '../helpers/state.js';

test.describe('05. Manual Prepaid MoMo Subscription Renewal, Signed Entitlement & Cross-Tenant Isolation', () => {
  test('Manual prepaid MoMo subscription renewal reconciles and issues new Ed25519 signed entitlement snapshot', async ({
    page,
  }) => {
    const state = readSharedE2EState();
    test.skip(!state.terminalId || !state.terminalSecret, 'Requires provisioned terminal state');

    const adminApi = new EsisamaApiClient();
    await adminApi.login(E2E_ENV.adminEmail, E2E_ENV.adminPassword);

    const terminalApi = new EsisamaApiClient();
    terminalApi.setTerminalCredentials(state.terminalId!, state.terminalSecret!);

    const beforeRes = await terminalApi.request<SignedEntitlementSnapshot>(
      'GET',
      '/api/v1/entitlements/snapshot',
      { useTerminalAuth: true },
    );
    expect(beforeRes.status).toBe(200);
    const seqBefore = beforeRes.json.data!.payload.monotonic_seq;

    // 1. Record manual prepaid MoMo subscription payment
    const recordPayRes = await adminApi.request<{
      payment_id: string;
      status: string;
      provider_ref: string;
      period_days: number;
    }>('POST', '/api/v1/subscriptions/momo-payments', {
      body: {
        provider: 'simulator',
        provider_ref: `MOMO-SUB-${Date.now()}`,
        amount: '250.00',
        period_days: 30,
        notes: 'E2E prepaid MoMo subscription renewal',
      },
    });
    expect(recordPayRes.status).toBe(201);
    const paymentId = recordPayRes.json.data!.payment_id;

    // 2. Reconcile MoMo subscription payment & extend active period
    const reconcileRes = await adminApi.request<{
      payment_id: string;
      payment_status: string;
      subscription_status: string;
    }>('POST', `/api/v1/subscriptions/momo-payments/${paymentId}/reconcile`, {
      body: {
        approve: true,
        notes: 'Verified in MoMo settlement statement (E2E)',
      },
    });
    expect(reconcileRes.status).toBe(200);
    expect(reconcileRes.json.data!.payment_status.toLowerCase()).toBe('reconciled');
    expect(reconcileRes.json.data!.subscription_status).toBe('active');

    // 3. Issue/fetch updated Ed25519 entitlement snapshot and verify monotonic seq + 7-day grace
    const afterRes = await terminalApi.request<SignedEntitlementSnapshot>(
      'GET',
      '/api/v1/entitlements/snapshot',
      { useTerminalAuth: true },
    );
    expect(afterRes.status).toBe(200);
    const afterSnapshot = afterRes.json.data!;
    expect(afterSnapshot.payload.monotonic_seq).toBeGreaterThan(seqBefore);
    expect(afterSnapshot.payload.subscription_status).toBe('active');

    const issuedMs = Date.parse(afterSnapshot.payload.issued_at_utc);
    const graceMs = Date.parse(afterSnapshot.payload.grace_expires_at_utc);
    const diffDays = (graceMs - issuedMs) / (1000 * 60 * 60 * 24);
    expect(diffDays).toBeGreaterThanOrEqual(6.99);
    expect(diffDays).toBeLessThanOrEqual(7.01);

    const publicKeyPem = process.env.ENTITLEMENT_ED25519_PUBLIC_KEY_PEM?.replace(/\\n/g, '\n');
    if (publicKeyPem) {
      expect(verifyEntitlementSnapshotSignature(afterSnapshot, publicKeyPem)).toBe(true);
    }

    // 4. Verify Web UI Subscriptions page displays reconciled payment & snapshot inspector via SPA link
    await page.goto(`${E2E_ENV.webBaseUrl}/login`);
    await page.locator('#login-email').fill(E2E_ENV.adminEmail);
    await page.locator('#login-password').fill(E2E_ENV.adminPassword);
    await page.getByRole('button', { name: /Sign In to Esisama/i }).click();
    await expect(page).not.toHaveURL(/\/login$/);
    await page.getByRole('link', { name: /Billing & Entitlements/i }).click();
    await expect(page).toHaveURL(/\/subscriptions$/);
    await expect(page.getByText(/RECONCILED/i).first()).toBeVisible();
  });

  test('Cross-tenant isolation rejects forged tenant_id claims and cross-tenant resource access with 403/404', async () => {
    const state = readSharedE2EState();
    test.skip(!state.tenantId || !state.productId, 'Requires Tenant A provisioned resources');

    const adminApi = new EsisamaApiClient();
    await adminApi.login(E2E_ENV.adminEmail, E2E_ENV.adminPassword);

    // 1. Forged client-supplied X-Tenant-Id header must NEVER escape verified JWT tenant scope
    const foreignTenantId = generateUuidV7();
    const forgedProductsRes = await adminApi.request<Array<{ product_id: string }>>(
      'GET',
      '/api/v1/products',
      { headers: { 'X-Tenant-Id': foreignTenantId } },
    );
    expect(forgedProductsRes.status).toBe(200);
    // Must still return Tenant A's own products, never trusting foreignTenantId
    expect(forgedProductsRes.json.data!.some((p) => p.product_id === state.productId)).toBe(true);

    // 2. Non-existent / guessed resource IDs return 404 safely without leaking stack traces
    const guessedSale = await adminApi.request('GET', `/api/v1/sales/${generateUuidV7()}`);
    expect(guessedSale.status).toBe(404);
    expect(guessedSale.json.ok).toBe(false);

    // 3. If a secondary tenant account is seeded, assert strict 403/404 cross-tenant isolation
    const tenantBApi = new EsisamaApiClient();
    let tenantBLogin;
    try {
      tenantBLogin = await tenantBApi.login(
        E2E_ENV.secondaryTenantEmail,
        E2E_ENV.secondaryTenantPassword,
      );
    } catch {
      return;
    }

    expect(tenantBLogin.tenant.id).not.toBe(state.tenantId);

    const writeCross = await tenantBApi.request('PATCH', `/api/v1/products/${state.productId}`, {
      body: { name: 'Tampered Cross Tenant Product' },
    });
    expect([403, 404]).toContain(writeCross.status);

    const listProductsB = await tenantBApi.request<Array<{ product_id: string }>>(
      'GET',
      '/api/v1/products',
    );
    expect(listProductsB.status).toBe(200);
    expect(listProductsB.json.data!.some((p) => p.product_id === state.productId)).toBe(false);
  });
});
