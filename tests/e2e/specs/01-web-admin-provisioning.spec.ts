import fs from 'node:fs';
import path from 'node:path';
import { expect, test } from '@playwright/test';
import { EsisamaApiClient } from '../helpers/api-client.js';
import { E2E_ENV } from '../helpers/env.js';
import { writeSharedE2EState } from '../helpers/state.js';

test.describe('01. Web Admin Provisioning (Product, Terminal, Cashier)', () => {
  test('Admin logs into Vue 3 Web Admin, creates product/variant/barcode/price, provisions terminal, and creates cashier with PIN', async ({
    page,
  }) => {
    const api = new EsisamaApiClient();
    const loginData = await api.login(E2E_ENV.adminEmail, E2E_ENV.adminPassword);
    expect(loginData.tenant.id).toBeTruthy();

    // 1. Web Admin Login via Vue 3 UI (/login)
    await page.goto(`${E2E_ENV.webBaseUrl}/login`);
    await page.locator('#login-email').fill(E2E_ENV.adminEmail);
    await page.locator('#login-password').fill(E2E_ENV.adminPassword);
    await page.getByRole('button', { name: /Sign In to Esisama/i }).click();

    await expect(page).not.toHaveURL(/\/login$/);
    await expect(page.getByText(loginData.tenant.name)).toBeVisible();
    await expect(page.getByRole('heading', { name: /Dashboard & Daily Reports/i })).toBeVisible();
    await expect(page.getByText(/Ghana Act 1151 Tax Breakdown/i)).toBeVisible();

    // Capture live Web Admin Dashboard screenshot
    fs.mkdirSync(E2E_ENV.screenshotDir, { recursive: true });
    await page.screenshot({
      path: path.join(E2E_ENV.screenshotDir, 'e2e-web-admin.png'),
      fullPage: true,
    });

    // 2. Fetch active branch & register from /api/v1/branches and /api/v1/registers
    const branchesRes = await api.request<Array<{ id: string; code: string; name: string }>>(
      'GET',
      '/api/v1/branches',
    );
    expect(branchesRes.status).toBe(200);
    const primaryBranch = branchesRes.json.data![0];
    expect(primaryBranch).toBeTruthy();

    const registersRes = await api.request<Array<{ id: string; branch_id: string; code: string }>>(
      'GET',
      '/api/v1/registers',
    );
    expect(registersRes.status).toBe(200);
    const primaryRegister =
      registersRes.json.data!.find((r) => r.branch_id === primaryBranch.id) ??
      registersRes.json.data![0];
    expect(primaryRegister).toBeTruthy();

    // 3. Create native Esisama product + variant + barcode + GHS price via /api/v1/products
    const uniqueSuffix = Date.now().toString().slice(-6);
    const productName = `Pilot Milo 400g ${uniqueSuffix}`;
    const sku = `SKU-MILO-${uniqueSuffix}`;
    const barcode = `603${uniqueSuffix}101`;

    const productRes = await api.request<{
      product_id: string;
      variant_id: string;
      sku: string;
      name: string;
    }>('POST', '/api/v1/products', {
      body: {
        name: productName,
        sku,
        variant_name: '400g Tin',
        barcodes: [barcode],
        tax_class: 'standard',
        track_inventory: true,
        unit_price: '60.00',
        cost_price: '42.00',
      },
    });
    expect(productRes.status).toBe(201);
    expect(productRes.json.ok).toBe(true);
    const productId = productRes.json.data!.product_id;
    const variantId = productRes.json.data!.variant_id;

    // Seed initial stock = 1 unit so the second sale triggers negative-stock oversell warning (ADR-003)
    const stockRes = await api.request('POST', '/api/v1/inventory/movements', {
      body: {
        branch_id: primaryBranch.id,
        variant_id: variantId,
        movement_type: 'RESTOCK',
        quantity_delta: '1',
        reason_code: 'E2E_INIT',
        notes: 'E2E initial pilot stock (1 unit)',
      },
    });
    expect([200, 201]).toContain(stockRes.status);

    // Navigate to Catalogue via Vue Router sidebar link (preserves in-memory JWT)
    await page.getByRole('link', { name: /Catalogue & Pricing/i }).click();
    await expect(page).toHaveURL(/\/catalogue$/);
    await expect(page.getByText(productName)).toBeVisible();
    await expect(page.getByText(barcode)).toBeVisible();

    // 4. Provision a new Terminal (captures shown-once terminal_secret)
    const termCode = `T${uniqueSuffix.slice(-2)}`;
    const terminalRes = await api.request<{
      terminal_id: string;
      terminal_code: string;
      terminal_secret: string;
    }>('POST', '/api/v1/terminals/register', {
      body: {
        branch_id: primaryBranch.id,
        register_id: primaryRegister.id,
        terminal_code: termCode,
        device_name: `Pilot Till ${termCode}`,
      },
    });
    expect(terminalRes.status).toBe(201);
    expect(terminalRes.json.data?.terminal_secret).toBeTruthy();

    const provisionedTerminalId = terminalRes.json.data!.terminal_id;
    const provisionedTerminalSecret = terminalRes.json.data!.terminal_secret;

    // 5. Create Cashier with 4-digit PIN
    const cashierPin = '2580';
    const cashierEmail = `cashier-${uniqueSuffix}@pilot-gh.esisama.test`;
    const cashierRes = await api.request<{ user_id: string }>('POST', '/api/v1/users', {
      body: {
        email: cashierEmail,
        full_name: `Efua Cashier ${uniqueSuffix}`,
        password: `CashierPass#${uniqueSuffix}`,
        role: 'cashier',
        branch_id: primaryBranch.id,
        pin: cashierPin,
      },
    });
    expect([200, 201]).toContain(cashierRes.status);
    const cashierId = cashierRes.json.data!.user_id;

    // Verify Organisation & Staff page renders the provisioned terminal and cashier via SPA link
    await page.getByRole('link', { name: /Branches & Staff/i }).click();
    await expect(page).toHaveURL(/\/organisation$/);
    await expect(page.getByText(`${primaryBranch.code}-${termCode}`)).toBeVisible();
    await expect(page.getByText(`Efua Cashier ${uniqueSuffix}`)).toBeVisible();

    // Resolve existing terminals list if pre-configured terminal credentials were supplied via env
    const terminalsListRes = await api.request<Array<{ id: string; code: string }>>(
      'GET',
      '/api/v1/terminals',
    );
    const activeTerminalId = E2E_ENV.terminalId || provisionedTerminalId;
    const activeTerminalSecret = E2E_ENV.terminalSecret || provisionedTerminalSecret;
    const activeTerminalCode =
      terminalsListRes.json.data?.find((t) => t.id === activeTerminalId)?.code ?? termCode;

    writeSharedE2EState({
      tenantId: loginData.tenant.id,
      branchId: primaryBranch.id,
      branchCode: primaryBranch.code,
      registerId: primaryRegister.id,
      terminalId: activeTerminalId,
      terminalCode: activeTerminalCode,
      terminalSecret: activeTerminalSecret,
      provisionedTerminalId,
      provisionedTerminalSecret,
      productId,
      variantId,
      productName,
      sku,
      barcode,
      cashierId,
      cashierPin,
      adminUserId: loginData.user.id,
    });
  });
});
