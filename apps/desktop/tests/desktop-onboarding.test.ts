import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import crypto from 'node:crypto';
import fs from 'node:fs';
import http from 'node:http';
import os from 'node:os';
import path from 'node:path';
import type { AddressInfo } from 'node:net';
import { openPosDatabase } from '../local-db/schema.js';
import { SqlitePosRepository } from '../local-db/sqlite-repository.js';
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
import { CatalogueSyncService } from '../electron/sync/catalogue-sync.js';
import { EsisamaSyncClient, pairTerminalWithCode } from '../electron/sync/connector-client.js';
import { GraFiscalService, StubGraEvatClient } from '../electron/sync/gra-evat.js';
import { createPosUiServer, type DesktopOnboardingReadiness } from '../electron/ui-server.js';

function makeTempDir(): string {
  return fs.mkdtempSync(path.join(os.tmpdir(), 'esisama-onb-'));
}

async function listenServer(srv: http.Server): Promise<string> {
  await new Promise<void>((resolve) => srv.listen(0, '127.0.0.1', () => resolve()));
  const addr = srv.address() as AddressInfo;
  return `http://127.0.0.1:${addr.port}`;
}

describe('Desktop POS Terminal Activation Wizard & Offline Readiness', () => {
  it('pairs via single-use code without leaking secret, syncs catalogue/staff, runs local hardware test without creating sales, and stays offline-ready across restart', async () => {
    const dir = makeTempDir();
    const dbPath = path.join(dir, 'terminal.sqlite');
    const uiDir = path.resolve(process.cwd(), 'src/ui');

    const db = openPosDatabase(dbPath);
    const repo = new SqlitePosRepository(db);
    const protector = new InMemoryTestProtector();
    const printer = new MemoryPrinterTransport();
    const clockGuard = new MonotonicClockGuard(repo, protector);
    const gra = new GraFiscalService(db, new StubGraEvatClient(false));
    const entitlements = new EntitlementService(db, repo, clockGuard, protector, {
      requireSnapshotForSelling: true,
    });

    const { publicKey, privateKey } = crypto.generateKeyPairSync('ed25519');
    const pubPem = publicKey.export({ type: 'spki', format: 'pem' }).toString();
    const privPem = privateKey.export({ type: 'pkcs8', format: 'pem' }).toString();

    const tenantId = generateUuidv7();
    const branchId = generateUuidv7();
    const registerId = generateUuidv7();
    const terminalId = generateUuidv7();
    const cashierId = generateUuidv7();
    const mintedSecret = 'est_super_secret_terminal_token_do_not_expose';

    const cloudServer = http.createServer((req, res) => {
      const url = new URL(req.url ?? '/', 'http://127.0.0.1');
      if (req.method === 'POST' && url.pathname === '/api/v1/terminals/pair') {
        let raw = '';
        req.on('data', (c) => (raw += c));
        req.on('end', () => {
          const parsed = JSON.parse(raw) as { pairing_code: string };
          if (parsed.pairing_code !== 'ESI-ABCD-1234') {
            res.writeHead(400, { 'Content-Type': 'application/json' });
            res.end(
              JSON.stringify({
                ok: false,
                error: { code: 'INVALID_PAIRING_CODE', message: 'Invalid code' },
              }),
            );
            return;
          }
          res.writeHead(200, { 'Content-Type': 'application/json' });
          res.end(
            JSON.stringify({
              ok: true,
              data: {
                tenant_id: tenantId,
                tenant_name: 'Kofi Retail Ghana',
                branch_id: branchId,
                branch_code: 'KUM01',
                register_id: registerId,
                terminal_id: terminalId,
                terminal_code: 'T01',
                terminal_secret: mintedSecret,
                key_prefix: mintedSecret.slice(0, 12),
                entitlement_public_key_pem: pubPem,
                paired_at_utc: '2026-12-16T12:00:00.000Z',
              },
              meta: { request_id: generateUuidv7(), server_time_utc: '2026-12-16T12:00:00.000Z' },
            }),
          );
        });
        return;
      }

      if (req.method === 'GET' && url.pathname === '/api/v1/sync/bootstrap') {
        assert.equal(req.headers['x-esisama-terminal-id'], terminalId);
        assert.equal(req.headers['x-esisama-terminal-secret'], mintedSecret);
        const nowIso = new Date().toISOString();
        const graceIso = new Date(Date.now() + 7 * 86_400_000).toISOString();
        const snapshot = signEntitlementPayloadForTest(
          {
            tenant_id: tenantId,
            terminal_id: terminalId,
            subscription_status: 'trialing',
            plan_code: 'retail-trial-gh',
            limits: { max_branches: 1, max_terminals: 2, max_users: 10 },
            features: { gra_evat_enabled: true, momo_enabled: true, woocommerce_sync: false },
            monotonic_seq: 1,
            issued_at_utc: nowIso,
            grace_expires_at_utc: graceIso,
            revoked_user_ids: [],
          },
          privPem,
        );
        res.writeHead(200, { 'Content-Type': 'application/json' });
        res.end(
          JSON.stringify({
            ok: true,
            data: {
              tenant: {
                id: tenantId,
                name: 'Kofi Retail Ghana',
                currency_code: 'GHS',
                prices_include_tax: true,
              },
              branch: {
                id: branchId,
                code: 'KUM01',
                register_id: registerId,
                terminal_id: terminalId,
                terminal_code: 'T01',
              },
              tax_configurations: [],
              products: [
                {
                  product_id: generateUuidv7(),
                  variant_id: generateUuidv7(),
                  sku: 'RICE-5KG',
                  barcodes: ['6031112223334'],
                  name: 'Jasmine Rice 5kg',
                  unit_price_minor: 14500,
                  tax_class: 'standard',
                  track_inventory: true,
                  quantity_on_hand: 25,
                  status: 'active',
                  version: 1,
                  updated_at_utc: nowIso,
                },
              ],
              cashiers: [
                {
                  user_id: cashierId,
                  name: 'Ama Cashier',
                  role: 'cashier',
                  status: 'active',
                  offline_verifier: deriveOfflinePinVerifier('2468', 'salt-ama'),
                  salt: 'salt-ama',
                  pin_version: 1,
                  expires_at_utc: graceIso,
                },
              ],
              entitlement_snapshot: snapshot,
              pagination: { next_cursor: 'cur-1', has_more: false },
              server_time_utc: nowIso,
            },
            meta: { request_id: generateUuidv7(), server_time_utc: nowIso },
          }),
        );
        return;
      }

      res.writeHead(404);
      res.end();
    });

    const cloudUrl = await listenServer(cloudServer);

    let activeTerminalId = '0193b6e0-1111-7000-8000-000000000001';
    let activeTerminalSecret = 'local-dev-terminal-secret';
    let activeApiUrl: string | null = null;
    let syncClient: EsisamaSyncClient | null = null;
    let catalogueSync: CatalogueSyncService | null = null;
    let printerSettings: PrinterSettings = {
      printerName: 'Generic / Text Only',
      paperWidth: '80mm',
      drawerPin: 'pin2',
      qrMode: 'native',
      autoCut: true,
      shopName: 'Unpaired Shop',
    };

    const getReadiness = (): DesktopOnboardingReadiness => {
      const paired = Boolean(repo.getSetting('esisama_terminal_paired_at'));
      const completed = repo.getSetting('esisama_onboarding_completed') === 'true';
      const syncedCatalogueCount = repo.countProducts('');
      const syncedCashierCount = repo.listCashiers().length;
      const ent = entitlements.evaluateState(Date.now());
      const offlineReady =
        paired &&
        syncedCashierCount > 0 &&
        ent.canSell &&
        Boolean(repo.getSetting('esisama_terminal_secret_enc'));
      return {
        needsOnboarding: !completed && !paired,
        paired,
        apiUrl: activeApiUrl,
        terminalIdentity: repo.getTerminalIdentity(),
        syncedCatalogueCount,
        syncedCashierCount,
        entitlementValid: ent.canSell,
        entitlementMode: ent.mode,
        hardwareTested: Boolean(repo.getSetting('onboarding_hardware_tested_at')),
        offlineReady,
        completed,
      };
    };

    const controller = new PosController(
      db,
      repo,
      gra,
      printer,
      () => printerSettings,
      entitlements,
    );
    const uiServer = createPosUiServer({
      db,
      repo,
      controller,
      authService: new OfflineAuthService(db, clockGuard, () => activeTerminalSecret),
      entitlements,
      getTerminalId: () => activeTerminalId,
      getTerminalSecret: () => activeTerminalSecret,
      uiDir,
      getPrinterSettings: () => printerSettings,
      updatePrinterSettings: (next) => {
        printerSettings = { ...printerSettings, ...next };
      },
      getConnectorSettings: () => ({
        apiUrl: activeApiUrl,
        hasTerminalSecret: Boolean(activeTerminalSecret),
      }),
      getOnboardingReadiness: getReadiness,
      onPairTerminal: async ({ apiUrl, pairingCode, deviceName }) => {
        const pair = await pairTerminalWithCode(apiUrl, pairingCode, deviceName);
        activeApiUrl = apiUrl;
        activeTerminalId = pair.terminal_id;
        activeTerminalSecret = pair.terminal_secret;
        repo.setSetting('esisama_api_url', apiUrl);
        repo.setSetting('esisama_terminal_secret_enc', protector.protect(pair.terminal_secret));
        repo.setSetting('esisama_terminal_id', pair.terminal_id);
        repo.setSetting('esisama_terminal_paired_at', pair.paired_at_utc);
        repo.setSetting('esisama_entitlement_public_key_pem', pair.entitlement_public_key_pem);
        repo.setTerminalIdentity({
          tenantId: pair.tenant_id,
          branchId: pair.branch_id,
          branchCode: pair.branch_code,
          registerId: pair.register_id,
          terminalId: pair.terminal_id,
          terminalCode: pair.terminal_code,
          registeredAtUtc: pair.paired_at_utc,
        });
        entitlements.registerPublicKey(
          'esisama-entitlement-ed25519-v1',
          pair.entitlement_public_key_pem,
        );
        syncClient = new EsisamaSyncClient({
          baseUrl: apiUrl,
          terminalId: pair.terminal_id,
          terminalSecret: pair.terminal_secret,
        });
        catalogueSync = new CatalogueSyncService(syncClient, repo, clockGuard, db, entitlements);
        repo.appendAuditLog('system', 'TERMINAL_PAIRED', {
          terminalId: pair.terminal_id,
          keyPrefix: pair.key_prefix,
        });
        return {
          tenantName: pair.tenant_name,
          branchCode: pair.branch_code,
          terminalCode: pair.terminal_code,
          terminalId: pair.terminal_id,
          pairedAtUtc: pair.paired_at_utc,
        };
      },
      onOnboardingSync: async () => {
        assert.ok(catalogueSync);
        await catalogueSync.syncOnce();
        const r = getReadiness();
        return {
          productsCount: r.syncedCatalogueCount,
          cashiersCount: r.syncedCashierCount,
          entitlementMode: r.entitlementMode,
        };
      },
      onCompleteOnboarding: () => {
        repo.setSetting('esisama_onboarding_completed', 'true');
        return getReadiness();
      },
    });

    const uiUrl = await listenServer(uiServer);
    try {
      // 1. Initial GET /api/state obtains CSRF cookie + needsOnboarding=true
      const initRes = await fetch(`${uiUrl}/api/state`);
      const cookie = (initRes.headers.get('set-cookie') || '').split(';')[0]!;
      const initJson = (await initRes.json()) as { needsOnboarding: boolean; csrfToken: string };
      assert.equal(initJson.needsOnboarding, true);

      const postHeaders = {
        'Content-Type': 'application/json',
        Origin: uiUrl,
        Cookie: cookie,
        'X-CSRF-Token': initJson.csrfToken,
      };

      // 2. Completing before pairing/syncing must return 409
      const premature = await fetch(`${uiUrl}/api/onboarding/complete`, {
        method: 'POST',
        headers: postHeaders,
        body: '{}',
      });
      assert.equal(premature.status, 409);

      // 3. Pair terminal & assert secret is encrypted locally and never returned in HTTP response or audit logs
      const pairRes = await fetch(`${uiUrl}/api/onboarding/pair`, {
        method: 'POST',
        headers: postHeaders,
        body: JSON.stringify({
          apiUrl: cloudUrl,
          pairingCode: 'esi-abcd-1234',
          deviceName: 'Till 01',
        }),
      });
      assert.equal(pairRes.status, 200);
      const pairText = await pairRes.text();
      assert.equal(pairText.includes(mintedSecret), false);
      const encStored = repo.getSetting('esisama_terminal_secret_enc');
      assert.ok(encStored);
      assert.notEqual(encStored, mintedSecret);
      assert.equal(protector.unprotect(encStored), mintedSecret);

      const auditRows = db.prepare('SELECT payload FROM local_audit_logs').all() as Array<{
        payload: string | null;
      }>;
      assert.equal(
        auditRows.some((r) => (r.payload ?? '').includes(mintedSecret)),
        false,
      );

      // 4. Sync catalogue, cashiers & signed entitlement
      const syncRes = await fetch(`${uiUrl}/api/onboarding/sync`, {
        method: 'POST',
        headers: postHeaders,
        body: '{}',
      });
      assert.equal(syncRes.status, 200);
      const syncBody = (await syncRes.json()) as { productsCount: number; cashiersCount: number };
      assert.equal(syncBody.productsCount, 1);
      assert.equal(syncBody.cashiersCount, 1);

      // 5. Local hardware test sends receipt bytes without touching local_sales
      const hwRes = await fetch(`${uiUrl}/api/onboarding/hardware-test`, {
        method: 'POST',
        headers: postHeaders,
        body: JSON.stringify({ action: 'test-print', printerName: 'ReceiptPrinter-1' }),
      });
      assert.equal(hwRes.status, 200);
      assert.equal(printer.jobs.length, 1);
      const salesCount = (db.prepare('SELECT COUNT(*) AS cnt FROM local_sales').get() as { cnt: number }).cnt;
      assert.equal(salesCount, 0);

      // 6. Complete onboarding succeeds now that paired + synced + entitled
      const doneRes = await fetch(`${uiUrl}/api/onboarding/complete`, {
        method: 'POST',
        headers: postHeaders,
        body: '{}',
      });
      assert.equal(doneRes.status, 200);

      // 7. Simulate restart with cloud offline -> secret, identity, and entitlement survive
      db.close();
      const reopenedDb = openPosDatabase(dbPath);
      try {
        const reopenedRepo = new SqlitePosRepository(reopenedDb);
        const reopenedClock = new MonotonicClockGuard(reopenedRepo, protector);
        const reopenedEnt = new EntitlementService(reopenedDb, reopenedRepo, reopenedClock, protector, {
          publicKeysById: {
            'esisama-entitlement-ed25519-v1': reopenedRepo.getSetting('esisama_entitlement_public_key_pem')!,
          },
          requireSnapshotForSelling: true,
        });
        assert.equal(reopenedRepo.getTerminalIdentity().branchCode, 'KUM01');
        assert.equal(
          protector.unprotect(reopenedRepo.getSetting('esisama_terminal_secret_enc')!),
          mintedSecret,
        );
        assert.equal(reopenedEnt.evaluateState(Date.now()).canSell, true);
        assert.equal(reopenedRepo.getSetting('esisama_onboarding_completed'), 'true');
      } finally {
        reopenedDb.close();
      }
    } finally {
      uiServer.close();
      cloudServer.close();
      try {
        fs.rmSync(dir, { recursive: true, force: true, maxRetries: 5, retryDelay: 50 });
      } catch {
        // Ignore transient Windows SQLite WAL handle release timing in temp dir cleanup
      }
    }
  });
});
