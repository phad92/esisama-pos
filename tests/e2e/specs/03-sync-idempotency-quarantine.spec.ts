import { expect, test } from '@playwright/test';
import { EsisamaApiClient } from '../helpers/api-client.js';
import { E2E_ENV, generateUuidV7, sha256Hex } from '../helpers/env.js';
import { readSharedE2EState } from '../helpers/state.js';

test.describe('03. Reconnect Sync, Idempotent Replay & Quarantine Manual Retry', () => {
  test('Queued offline sales sync cleanly, duplicate replay produces zero duplicates, and 422 quarantine retry preserves attempt history', async () => {
    const state = readSharedE2EState();
    test.skip(!state.terminalId || !state.terminalSecret, 'Requires provisioned terminal state');

    const terminalApi = new EsisamaApiClient();
    const targetTerminalId = state.provisionedTerminalId ?? state.terminalId!;
    const targetTerminalSecret = state.provisionedTerminalSecret ?? state.terminalSecret!;
    terminalApi.setTerminalCredentials(targetTerminalId, targetTerminalSecret);

    const offlineSaleId = generateUuidV7();
    const opId = generateUuidV7();
    const receiptNumber = `${state.branchCode}-T99-${new Date().toISOString().slice(0, 10).replace(/-/g, '')}-0001`;

    const validSaleOperation = {
      operation_id: opId,
      idempotency_key: opId,
      event_type: 'SALE_COMPLETED',
      event_schema_version: 1,
      occurred_at_utc: new Date().toISOString(),
      payload: {
        sale_id: offlineSaleId,
        branch_id: state.branchId,
        register_id: state.registerId,
        shift_id: state.shiftId ?? generateUuidV7(),
        cashier_id: state.cashierId ?? state.adminUserId,
        receipt_number: receiptNumber,
        terminal_seq: 901,
        prev_hash: '0'.repeat(64),
        row_hash: sha256Hex(`${offlineSaleId}:${receiptNumber}:6000`),
        currency: 'GHS',
        tax_configuration_id: state.taxConfigurationId,
        prices_include_tax: true,
        subtotal_minor: 6000,
        discount_minor: 0,
        net_minor: 5000,
        nhil_minor: 125,
        getfund_minor: 125,
        vat_minor: 750,
        total_minor: 6000,
        items: [
          {
            variant_id: state.variantId,
            quantity: 1,
            unit_price_minor: 6000,
            line_discount_minor: 0,
            tax_class: 'standard',
          },
        ],
        payments: [
          {
            payment_id: generateUuidV7(),
            method: 'CASH',
            amount_minor: 6000,
            received_minor: 6000,
            change_minor: 0,
          },
        ],
      },
    };

    // 1. First sync push -> ACCEPTED
    const push1 = await terminalApi.request<{
      results: Array<{ operation_id: string; status: string; already_existed?: boolean }>;
    }>('POST', '/api/v1/sync/push', {
      useTerminalAuth: true,
      idempotencyKey: generateUuidV7(),
      body: {
        terminal_id: targetTerminalId,
        client_time_utc: new Date().toISOString(),
        operations: [validSaleOperation],
      },
    });
    expect(push1.status).toBe(200);
    expect(push1.json.data!.results[0].status).toBe('ACCEPTED');

    // 2. Idempotent replay of exact same operation -> DUPLICATE (already_existed: true), zero duplicates
    const pushReplay = await terminalApi.request<{
      results: Array<{ operation_id: string; status: string; already_existed?: boolean }>;
    }>('POST', '/api/v1/sync/push', {
      useTerminalAuth: true,
      idempotencyKey: generateUuidV7(),
      body: {
        terminal_id: targetTerminalId,
        client_time_utc: new Date().toISOString(),
        operations: [validSaleOperation],
      },
    });
    expect(pushReplay.status).toBe(200);
    expect(pushReplay.json.data!.results[0].status).toBe('DUPLICATE');
    expect(pushReplay.json.data!.results[0].already_existed).toBe(true);

    // Confirm sale exists exactly once in Cloud
    const adminApi = new EsisamaApiClient();
    await adminApi.login(E2E_ENV.adminEmail, E2E_ENV.adminPassword);
    const salesList = await adminApi.request<Array<{ id: string }>>('GET', '/api/v1/sales?limit=200');
    expect(salesList.status).toBe(200);
    const matchingSales = salesList.json.data!.filter((s) => s.id === offlineSaleId);
    expect(matchingSales).toHaveLength(1);

    // 3. Poison-pill invalid payload -> QUARANTINED without blocking healthy operations in same batch
    const badOpId = generateUuidV7();
    const healthyOpId = generateUuidV7();
    const mixedPush = await terminalApi.request<{
      results: Array<{ operation_id: string; status: string }>;
    }>('POST', '/api/v1/sync/push', {
      useTerminalAuth: true,
      idempotencyKey: generateUuidV7(),
      body: {
        terminal_id: targetTerminalId,
        client_time_utc: new Date().toISOString(),
        operations: [
          {
            operation_id: badOpId,
            idempotency_key: badOpId,
            event_type: 'SALE_COMPLETED',
            event_schema_version: 1,
            occurred_at_utc: new Date().toISOString(),
            payload: { invalid_missing_required_fields: true },
          },
          {
            operation_id: healthyOpId,
            idempotency_key: healthyOpId,
            event_type: 'AUDIT_EVENT_RECORDED',
            event_schema_version: 1,
            occurred_at_utc: new Date().toISOString(),
            payload: {
              action: 'CASHIER_DRAWER_OPENED',
              actor_user_id: state.cashierId ?? state.adminUserId,
              occurred_at_utc: new Date().toISOString(),
            },
          },
        ],
      },
    });
    expect(mixedPush.status).toBe(200);
    const badResult = mixedPush.json.data!.results.find((r) => r.operation_id === badOpId);
    const healthyResult = mixedPush.json.data!.results.find((r) => r.operation_id === healthyOpId);
    expect(badResult?.status).toBe('QUARANTINED');
    expect(healthyResult?.status).toBe('ACCEPTED');

    // 4. Inspect Quarantine & Trigger Manual Retry preserving attempt history
    const quarantineList = await adminApi.request<
      Array<{
        operation_id: string;
        attempt_count: number;
        attempt_history: Array<{ attempt_no: number; status: string }>;
        status: string;
      }>
    >('GET', '/api/v1/sync/quarantine');
    expect(quarantineList.status).toBe(200);
    const quarantinedItem = quarantineList.json.data!.find((i) => i.operation_id === badOpId);
    expect(quarantinedItem).toBeTruthy();
    const initialAttempts = quarantinedItem!.attempt_count;

    const retryRes = await adminApi.request<{
      operation_id: string;
      status: string;
      attempt_count: number;
      attempt_history: Array<{ attempt_no: number; status: string }>;
    }>('POST', `/api/v1/sync/quarantine/${badOpId}/retry`);
    expect(retryRes.status).toBe(200);
    expect(retryRes.json.data!.attempt_count).toBeGreaterThan(initialAttempts);
    expect(retryRes.json.data!.attempt_history.length).toBe(retryRes.json.data!.attempt_count);
  });
});
