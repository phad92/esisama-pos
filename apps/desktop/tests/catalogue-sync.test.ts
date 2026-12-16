import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import crypto from 'node:crypto';
import fs from 'node:fs';
import http from 'node:http';
import os from 'node:os';
import path from 'node:path';
import type { EntitlementPayload } from '@esisama/contracts';
import { openPosDatabase } from '../local-db/schema.js';
import { SqlitePosRepository } from '../local-db/sqlite-repository.js';
import { generateUuidv7 } from '../local-db/uuidv7.js';
import { InMemoryTestProtector } from '../electron/security/dpapi.js';
import {
  EntitlementService,
  signEntitlementPayloadForTest,
} from '../electron/security/entitlement-verifier.js';
import { MonotonicClockGuard } from '../electron/security/monotonic-clock.js';
import { deriveOfflinePinVerifier } from '../electron/security/offline-auth.js';
import { CatalogueSyncService } from '../electron/sync/catalogue-sync.js';
import { EsisamaSyncClient } from '../electron/sync/connector-client.js';

function makeTempDbPath(): string {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'esisama-sync-'));
  return path.join(dir, 'pos.sqlite');
}

describe('EsisamaSyncClient & CatalogueSyncService (/api/v1)', () => {
  it('runs bootstrap then incremental /api/v1 delta sync with Ed25519 entitlement & cashier revocation', async () => {
    const terminalSecret = 'term-secret-v1';
    const seenRequests: string[] = [];
    const seenAckBodies: Array<Record<string, unknown>> = [];
    const productId = generateUuidv7();
    const variantId = generateUuidv7();
    const cashierId = generateUuidv7();
    const cloudTenantId = generateUuidv7();
    const cloudBranchId = generateUuidv7();
    const cloudRegisterId = generateUuidv7();
    const cloudTerminalId = generateUuidv7();
    const cloudTaxConfigId = generateUuidv7();

    const { publicKey, privateKey } = crypto.generateKeyPairSync('ed25519', {
      publicKeyEncoding: { type: 'spki', format: 'pem' },
      privateKeyEncoding: { type: 'pkcs8', format: 'pem' },
    });

    const entPayload: EntitlementPayload = {
      tenant_id: cloudTenantId,
      terminal_id: cloudTerminalId,
      subscription_status: 'active',
      plan_code: 'retail-pro-gh',
      limits: { max_branches: 1, max_terminals: 2, max_users: 10 },
      features: { gra_evat_enabled: true, momo_enabled: true, woocommerce_sync: false },
      monotonic_seq: 1,
      issued_at_utc: '2026-12-11T17:00:00.000Z',
      grace_expires_at_utc: '2026-12-18T17:00:00.000Z',
      revoked_user_ids: [],
    };

    const server = http.createServer((req, res) => {
      const url = new URL(req.url ?? '/', 'http://127.0.0.1');
      if (req.headers['x-esisama-terminal-secret'] !== terminalSecret) {
        res.writeHead(401, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify({ ok: false, error: { code: 'UNAUTHORIZED', message: 'Bad terminal secret', request_id: 'r1' } }));
        return;
      }

      seenRequests.push(`${req.method} ${url.pathname}`);

      if (url.pathname === '/api/v1/sync/bootstrap') {
        res.writeHead(200, { 'Content-Type': 'application/json' });
        res.end(
          JSON.stringify({
            ok: true,
            meta: { request_id: 'req-1', server_time_utc: '2026-12-11T17:00:00.000Z' },
            data: {
              tenant: {
                id: cloudTenantId,
                name: 'Esisama Accra Store',
                currency_code: 'GHS',
                tin: 'C0001234567',
                prices_include_tax: false,
              },
              branch: {
                id: cloudBranchId,
                code: 'KUM02',
                register_id: cloudRegisterId,
                terminal_id: cloudTerminalId,
                terminal_code: 'T07',
              },
              tax_configurations: [
                {
                  id: cloudTaxConfigId,
                  jurisdiction: 'GH',
                  code: 'GH_ACT_1151_2026',
                  name: 'Ghana Act 1151 Cloud Config',
                  vat_rate_bps: 1500,
                  nhil_rate_bps: 250,
                  getfund_rate_bps: 250,
                  effective_from_utc: '2026-01-01T00:00:00.000Z',
                  effective_to_utc: null,
                },
              ],
              products: [
                {
                  product_id: productId,
                  variant_id: variantId,
                  sku: 'PIG-01',
                  barcodes: ['111222333'],
                  name: 'Wood piggy bank',
                  unit_price_minor: 11000,
                  tax_class: 'standard',
                  track_inventory: true,
                  quantity_on_hand: '10.000',
                  status: 'active',
                  version: 1,
                  updated_at_utc: '2026-12-11T17:00:00.000Z',
                },
              ],
              cashiers: [
                {
                  user_id: cashierId,
                  name: 'Kofi Mensah',
                  role: 'cashier',
                  status: 'active',
                  offline_verifier: deriveOfflinePinVerifier('1234', 's1', ''),
                  salt: 's1',
                  pin_version: 1,
                },
              ],
              entitlement_snapshot: signEntitlementPayloadForTest(entPayload, privateKey),
              pagination: { cursor: null, next_cursor: 'cur-1', has_more: false, limit: 200 },
              server_time_utc: '2026-12-11T17:00:00.000Z',
            },
          }),
        );
        return;
      }

      if (url.pathname === '/api/v1/sync/changes') {
        res.writeHead(200, { 'Content-Type': 'application/json' });
        res.end(
          JSON.stringify({
            ok: true,
            meta: { request_id: 'req-2', server_time_utc: '2026-12-11T17:05:00.000Z' },
            data: {
              products: [
                {
                  product_id: productId,
                  variant_id: variantId,
                  sku: 'PIG-01',
                  barcodes: ['111222333', '999000111'],
                  name: 'Wood piggy bank (Updated)',
                  unit_price_minor: 12000,
                  tax_class: 'standard',
                  track_inventory: true,
                  quantity_on_hand: 9,
                  status: 'active',
                  version: 2,
                  updated_at_utc: '2026-12-11T17:05:00.000Z',
                },
              ],
              cashiers: [],
              revoked_user_ids: [cashierId],
              pagination: { cursor: 'cur-1', next_cursor: 'cur-2', has_more: false, limit: 200 },
              server_time_utc: '2026-12-11T17:05:00.000Z',
            },
          }),
        );
        return;
      }

      if (url.pathname === '/api/v1/sync/ack' && req.method === 'POST') {
        let raw = '';
        req.on('data', (chunk) => (raw += chunk));
        req.on('end', () => {
          seenAckBodies.push(JSON.parse(raw) as Record<string, unknown>);
          res.writeHead(200, { 'Content-Type': 'application/json' });
          res.end(
            JSON.stringify({
              ok: true,
              meta: { request_id: 'req-3', server_time_utc: '2026-12-11T17:05:01.000Z' },
              data: { acknowledged: true },
            }),
          );
        });
        return;
      }

      res.writeHead(404);
      res.end('{}');
    });

    await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', () => resolve()));
    const address = server.address();
    assert.ok(address && typeof address === 'object');
    const baseUrl = `http://127.0.0.1:${address.port}`;

    const revokedCalls: string[] = [];
    try {
      const db = openPosDatabase(makeTempDbPath());
      const repo = new SqlitePosRepository(db);
      const protector = new InMemoryTestProtector();
      const clock = new MonotonicClockGuard(repo, protector);
      const ent = new EntitlementService(db, repo, clock, protector, {
        publicKeysById: { 'esisama-entitlement-ed25519-v1': publicKey },
      });
      const client = new EsisamaSyncClient({
        baseUrl,
        terminalId: cloudTerminalId,
        terminalSecret,
      });
      const sync = new CatalogueSyncService(client, repo, clock, db, ent, (ids) =>
        revokedCalls.push(...ids),
      );

      const first = await sync.syncOnce();
      assert.equal(first.mode, 'bootstrap');
      assert.equal(first.productsUpserted, 1);
      const syncedIdentity = repo.getTerminalIdentity();
      assert.equal(syncedIdentity.tenantId, cloudTenantId);
      assert.equal(syncedIdentity.branchId, cloudBranchId);
      assert.equal(syncedIdentity.branchCode, 'KUM02');
      assert.equal(syncedIdentity.registerId, cloudRegisterId);
      assert.equal(syncedIdentity.terminalId, cloudTerminalId);
      assert.equal(syncedIdentity.terminalCode, 'T07');
      assert.equal(repo.getActiveTaxConfig('2026-12-11T17:00:00.000Z').id, cloudTaxConfigId);
      const bootstrapped = repo.findProductByBarcode('111222333');
      assert.equal(bootstrapped?.unitPriceMinor, 11000);
      assert.equal(bootstrapped?.quantityOnHand, 10);
      assert.equal(repo.getSetting('store_currency'), 'GHS');
      assert.equal(repo.getSetting('prices_include_tax'), 'false');

      const second = await sync.syncOnce();
      assert.equal(second.mode, 'incremental');
      assert.equal(second.productsUpserted, 1);
      assert.equal(repo.findProductByBarcode('999000111')?.unitPriceMinor, 12000);
      assert.deepEqual(second.revokedCashiers, [cashierId]);
      assert.deepEqual(revokedCalls, [cashierId]);
      assert.equal(repo.listCashiers()[0]!.status, 'revoked');

      await client.ackCursor('changes', 'cur-2');
      assert.deepEqual(seenAckBodies, [{ stream: 'changes', cursor: 'cur-2' }]);
      assert.deepEqual(seenRequests, [
        'GET /api/v1/sync/bootstrap',
        'GET /api/v1/sync/changes',
        'POST /api/v1/sync/ack',
      ]);

      db.close();
    } finally {
      server.closeAllConnections?.();
      await new Promise<void>((resolve) => server.close(() => resolve()));
    }
  });
});
