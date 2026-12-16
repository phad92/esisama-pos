import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import crypto from 'node:crypto';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import type { EntitlementPayload } from '@esisama/contracts';
import { openPosDatabase } from '../local-db/schema.js';
import { DEFAULT_TERMINAL_IDENTITY, SqlitePosRepository } from '../local-db/sqlite-repository.js';
import { generateUuidv7 } from '../local-db/uuidv7.js';
import { PosController } from '../electron/ipc/pos-controller.js';
import type { PrinterSettings } from '../electron/printing/escpos-receipt.js';
import { MemoryPrinterTransport } from '../electron/printing/windows-spooler.js';
import { InMemoryTestProtector } from '../electron/security/dpapi.js';
import {
  EntitlementService,
  signEntitlementPayloadForTest,
} from '../electron/security/entitlement-verifier.js';
import { MonotonicClockGuard } from '../electron/security/monotonic-clock.js';
import { deriveOfflinePinVerifier, OfflineAuthService } from '../electron/security/offline-auth.js';
import { GraFiscalService, MockGraEvatClient } from '../electron/sync/gra-evat.js';
import { createPosUiServer } from '../electron/ui-server.js';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const UI_DIR = path.resolve(__dirname, '../../src/ui');

function makeTempDir(): string {
  return fs.mkdtempSync(path.join(os.tmpdir(), 'esisama-ui-'));
}

const DEFAULT_SETTINGS: PrinterSettings = {
  printerName: 'Generic / Text Only',
  paperWidth: '80mm',
  drawerPin: 'pin2',
  qrMode: 'native',
  autoCut: true,
  shopName: 'Esisama Accra Flagship',
  branchCode: 'ACC01',
  terminalCode: 'T01',
};

async function loginSession(base: string, cashierId: string, pin: string) {
  const stateRes = await fetch(`${base}/api/state`);
  assert.equal(stateRes.status, 200);
  const preCookie = stateRes.headers.get('set-cookie')?.split(';')[0] ?? '';
  const preState = (await stateRes.json()) as { csrfToken: string };

  const loginRes = await fetch(`${base}/api/auth/login`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Origin: base,
      Cookie: preCookie,
      'X-CSRF-Token': preState.csrfToken,
    },
    body: JSON.stringify({ cashierId, pin }),
  });
  assert.equal(loginRes.status, 200);
  const cookie = loginRes.headers.get('set-cookie')?.split(';')[0] ?? '';
  const body = (await loginRes.json()) as { csrfToken: string };
  return { cookie, csrfToken: body.csrfToken, preCookie, preCsrfToken: preState.csrfToken };
}

describe('Esisama UI Server: Security Guards, MoMo Override, Negative Stock & Read-Only Grace', () => {
  it('enforces Origin/CSRF/RBAC, blocks unconfirmed MoMo offline, allows audited Supervisor Override, and supports negative stock', async () => {
    const dir = makeTempDir();
    const dbPath = path.join(dir, 'pos.sqlite');
    const db = openPosDatabase(dbPath);
    const repo = new SqlitePosRepository(db);
    const printer = new MemoryPrinterTransport();
    const gra = new GraFiscalService(db, new MockGraEvatClient('accepted'));
    const protector = new InMemoryTestProtector();
    const clock = new MonotonicClockGuard(repo, protector);
    const secret = 'ui-test-secret';
    const authService = new OfflineAuthService(db, clock, secret);

    const { publicKey, privateKey } = crypto.generateKeyPairSync('ed25519', {
      publicKeyEncoding: { type: 'spki', format: 'pem' },
      privateKeyEncoding: { type: 'pkcs8', format: 'pem' },
    });
    let fakeNow = Date.parse('2026-12-11T12:00:00.000Z');
    const ent = new EntitlementService(db, repo, clock, protector, {
      publicKeysById: { 'esisama-entitlement-ed25519-v1': publicKey },
      requireSnapshotForSelling: true,
    });

    const cashierId = generateUuidv7(fakeNow);
    const supervisorId = generateUuidv7(fakeNow + 1);
    const productId = generateUuidv7(fakeNow + 2);
    const variantId = generateUuidv7(fakeNow + 3);

    repo.upsertCashiers(
      [
        {
          user_id: cashierId,
          name: 'Ama Mensah',
          role: 'cashier',
          status: 'active',
          offline_verifier: deriveOfflinePinVerifier('1234', 's1', secret),
          salt: 's1',
          pin_version: 1,
          expires_at_utc: new Date(fakeNow + 168 * 3600 * 1000).toISOString(),
        },
        {
          user_id: supervisorId,
          name: 'Kwame Boateng',
          role: 'supervisor',
          status: 'active',
          offline_verifier: deriveOfflinePinVerifier('9999', 's2', secret),
          salt: 's2',
          pin_version: 1,
          expires_at_utc: new Date(fakeNow + 168 * 3600 * 1000).toISOString(),
        },
      ],
      new Date(fakeNow).toISOString(),
    );

    repo.upsertProducts([
      {
        product_id: productId,
        variant_id: variantId,
        sku: 'MALT-330',
        barcodes: ['6031234567890'],
        name: 'Malta Guinness',
        unit_price_minor: 1200,
        tax_class: 'standard',
        track_inventory: true,
        quantity_on_hand: 1,
        status: 'active',
        version: 1,
        updated_at_utc: new Date(fakeNow).toISOString(),
      },
    ]);

    const entPayload: EntitlementPayload = {
      tenant_id: DEFAULT_TERMINAL_IDENTITY.tenantId,
      terminal_id: DEFAULT_TERMINAL_IDENTITY.terminalId,
      subscription_status: 'active',
      plan_code: 'retail-pro-gh',
      limits: { max_branches: 1, max_terminals: 2, max_users: 10 },
      features: { gra_evat_enabled: true, momo_enabled: true, woocommerce_sync: false },
      monotonic_seq: 1,
      issued_at_utc: new Date(fakeNow).toISOString(),
      grace_expires_at_utc: new Date(fakeNow + 7 * 24 * 3600 * 1000).toISOString(),
      revoked_user_ids: [],
    };
    ent.applySnapshot(signEntitlementPayloadForTest(entPayload, privateKey), fakeNow);

    const ctrl = new PosController(db, repo, gra, printer, () => DEFAULT_SETTINGS, ent, () => fakeNow);
    const server = createPosUiServer({
      db,
      repo,
      controller: ctrl,
      authService,
      entitlements: ent,
      terminalSecret: secret,
      terminalId: DEFAULT_TERMINAL_IDENTITY.terminalId,
      now: () => fakeNow,
      uiDir: UI_DIR,
      dbPath,
      getPrinterSettings: () => DEFAULT_SETTINGS,
      updatePrinterSettings: () => {},
    });

    await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', () => resolve()));
    const addr = server.address();
    assert.ok(addr && typeof addr === 'object');
    const base = `http://127.0.0.1:${addr.port}`;

    try {
      // Unauthenticated request rejected
      const unauth = await fetch(`${base}/api/sales`);
      assert.equal(unauth.status, 401);

      // Cashier login + missing Origin rejected
      const cashierSession = await loginSession(base, cashierId, '1234');
      const noOrigin = await fetch(`${base}/api/shifts/open`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Cookie: cashierSession.cookie,
          'X-CSRF-Token': cashierSession.csrfToken,
        },
        body: JSON.stringify({ openingFloatMinor: 0 }),
      });
      assert.equal(noOrigin.status, 403);

      // Cashier cannot access supervisor-only /api/users
      const rbacDeny = await fetch(`${base}/api/users`, {
        headers: { Cookie: cashierSession.cookie },
      });
      assert.equal(rbacDeny.status, 403);

      // Open shift
      const shiftRes = await fetch(`${base}/api/shifts/open`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Origin: base,
          Cookie: cashierSession.cookie,
          'X-CSRF-Token': cashierSession.csrfToken,
        },
        body: JSON.stringify({ openingFloatMinor: 10000 }),
      });
      assert.equal(shiftRes.status, 201);

      // Offline MoMo without supervisor override is blocked with 409 MOMO_CONFIRMATION_REQUIRED
      const momoBlocked = await fetch(`${base}/api/sales`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Origin: base,
          Cookie: cashierSession.cookie,
          'X-CSRF-Token': cashierSession.csrfToken,
        },
        body: JSON.stringify({
          items: [{ variantId, quantity: 2 }],
          paymentMethod: 'MOMO',
          paymentProvider: 'hubtel',
          paymentReference: 'MOMO-OFF-1',
        }),
      });
      assert.equal(momoBlocked.status, 409);

      // Audited Supervisor Override allows offline MoMo release AND allows negative stock (1 -> -1)
      const momoOverride = await fetch(`${base}/api/sales`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Origin: base,
          Cookie: cashierSession.cookie,
          'X-CSRF-Token': cashierSession.csrfToken,
        },
        body: JSON.stringify({
          items: [{ variantId, quantity: 2 }],
          paymentMethod: 'MOMO',
          paymentProvider: 'hubtel',
          paymentReference: 'MOMO-OFF-1',
          goodsReleasedOverride: true,
          overrideReason: 'Verified customer telco SMS TXN 88123',
          supervisorId,
          supervisorPin: '9999',
        }),
      });
      assert.equal(momoOverride.status, 201);
      const saleBody = (await momoOverride.json()) as {
        goodsReleasedOverride: boolean;
        oversellWarnings: Array<{ newQty: number }>;
      };
      assert.equal(saleBody.goodsReleasedOverride, true);
      assert.equal(saleBody.oversellWarnings.length, 1);
      assert.equal(saleBody.oversellWarnings[0]!.newQty, -1);

      // Advance clock past 7-day grace -> READ_ONLY_EXPORT blocks new sales (403), preserves data & allows encrypted backup export!
      fakeNow += 8 * 24 * 3600 * 1000;
      const expiredSale = await fetch(`${base}/api/sales`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Origin: base,
          Cookie: cashierSession.cookie,
          'X-CSRF-Token': cashierSession.csrfToken,
        },
        body: JSON.stringify({
          items: [{ variantId, quantity: 1 }],
          receivedMinor: 1200,
        }),
      });
      assert.equal(expiredSale.status, 403);

      // Supervisor can still read sales and export encrypted .esisamabak backup!
      const supSession = await loginSession(base, supervisorId, '9999');
      const salesList = await fetch(`${base}/api/sales`, {
        headers: { Cookie: supSession.cookie },
      });
      assert.equal(salesList.status, 200);
      const salesJson = (await salesList.json()) as { sales: unknown[] };
      assert.equal(salesJson.sales.length, 1);

      const exportRes = await fetch(`${base}/api/backups/export`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Origin: base,
          Cookie: supSession.cookie,
          'X-CSRF-Token': supSession.csrfToken,
        },
        body: JSON.stringify({ passphrase: 'ExportPass!2026' }),
      });
      assert.equal(exportRes.status, 200);
      assert.ok((await exportRes.arrayBuffer()).byteLength > 64);
    } finally {
      server.closeAllConnections?.();
      await new Promise<void>((resolve) => server.close(() => resolve()));
      db.close();
    }
  });
});
