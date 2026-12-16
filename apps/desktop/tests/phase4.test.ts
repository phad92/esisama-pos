import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import os from 'node:os';
import path from 'node:path';
import type { SyncPushRequest } from '@esisama/contracts';
import { openPosDatabase } from '../local-db/schema.js';
import { DEFAULT_TERMINAL_IDENTITY, SqlitePosRepository } from '../local-db/sqlite-repository.js';
import { generateUuidv7 } from '../local-db/uuidv7.js';
import { PosController } from '../electron/ipc/pos-controller.js';
import type { PrinterSettings } from '../electron/printing/escpos-receipt.js';
import { MemoryPrinterTransport } from '../electron/printing/windows-spooler.js';
import {
  applyPendingRestoreIfPresent,
  createEncryptedSqliteBackupBuffer,
  decryptSqliteBackupBuffer,
  verifyAndStageSqliteRestore,
} from '../electron/security/sqlite-backup.js';
import { EsisamaSyncClient } from '../electron/sync/connector-client.js';
import { GraFiscalService, StubGraEvatClient } from '../electron/sync/gra-evat.js';
import { MAX_OUTBOX_ATTEMPTS, OutboxWorker } from '../electron/sync/outbox-worker.js';

function makeTempDir(): string {
  return fs.mkdtempSync(path.join(os.tmpdir(), 'esisama-p4-'));
}

const DEFAULT_SETTINGS: PrinterSettings = {
  printerName: 'Generic / Text Only',
  paperWidth: '80mm',
  drawerPin: 'pin2',
  qrMode: 'native',
  autoCut: true,
  shopName: 'Accra Test Shop',
};

describe('Phase 4: Durable Outbox, Idempotent Sync, Quarantine & Encrypted Backups', () => {
  it('pushes offline sales idempotently without duplicates on retry, quarantines poison pills, and preserves attempt history on manual retry', async () => {
    const dir = makeTempDir();
    const db = openPosDatabase(path.join(dir, 'pos.sqlite'));
    const repo = new SqlitePosRepository(db);
    const printer = new MemoryPrinterTransport();
    const graClient = new StubGraEvatClient(false);
    const gra = new GraFiscalService(db, graClient);
    const ctrl = new PosController(db, repo, gra, printer, () => DEFAULT_SETTINGS);

    const productId = generateUuidv7();
    const variantId = generateUuidv7();
    repo.upsertProducts([
      {
        product_id: productId,
        variant_id: variantId,
        sku: 'PIG-01',
        barcodes: ['6031234567890'],
        name: 'Piggy',
        unit_price_minor: 12000,
        tax_class: 'standard',
        track_inventory: true,
        quantity_on_hand: 10,
        status: 'active',
        version: 1,
        updated_at_utc: '2026-12-11T17:00:00.000Z',
      },
    ]);

    const cashierId = generateUuidv7();
    const shiftId = ctrl.openShift(DEFAULT_TERMINAL_IDENTITY.terminalId, cashierId, 0);
    const { sale } = await ctrl.completeSale({
      terminalId: DEFAULT_TERMINAL_IDENTITY.terminalId,
      cashierId,
      shiftId,
      pricesIncludeTax: true,
      receivedMinor: 12000,
      items: [{ variantId, quantity: 1 }],
    });

    // Add a poison-pill event that triggers semantic QUARANTINED from server until fixed
    const poisonId = repo.enqueueOutboxInTx('AUDIT_EVENT_RECORDED', generateUuidv7(), { poison: true });
    let rejectPoison = true;
    const seenOperationKeys = new Map<string, number>();
    let failFirstPushWith503 = true;

    const server = http.createServer((req, res) => {
      const url = new URL(req.url ?? '/', 'http://127.0.0.1');
      if (req.method === 'POST' && url.pathname === '/api/v1/sync/push') {
        let raw = '';
        req.on('data', (c) => (raw += c));
        req.on('end', () => {
          if (failFirstPushWith503) {
            failFirstPushWith503 = false;
            res.writeHead(503, { 'Content-Type': 'application/json' });
            res.end(JSON.stringify({ ok: false, error: { code: 'DB_BUSY', message: 'Temporary outage', request_id: 'r0' } }));
            return;
          }

          const body = JSON.parse(raw) as SyncPushRequest;
          const results = body.operations.map((op) => {
            if (op.operation_id === poisonId && rejectPoison) {
              return {
                operation_id: op.operation_id,
                status: 'QUARANTINED' as const,
                already_existed: false,
                error_code: 'SCHEMA_INVALID',
                error_message: 'Invalid audit payload',
              };
            }
            const count = (seenOperationKeys.get(op.idempotency_key) ?? 0) + 1;
            seenOperationKeys.set(op.idempotency_key, count);
            return {
              operation_id: op.operation_id,
              status: count > 1 ? ('DUPLICATE' as const) : ('ACCEPTED' as const),
              already_existed: count > 1,
            };
          });
          res.writeHead(200, { 'Content-Type': 'application/json' });
          res.end(
            JSON.stringify({
              ok: true,
              meta: { request_id: 'r-push', server_time_utc: new Date().toISOString() },
              data: { results },
            }),
          );
        });
        return;
      }
      res.writeHead(404);
      res.end('{}');
    });

    await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', () => resolve()));
    const addr = server.address();
    assert.ok(addr && typeof addr === 'object');

    try {
      const client = new EsisamaSyncClient({
        baseUrl: `http://127.0.0.1:${addr.port}`,
        terminalId: DEFAULT_TERMINAL_IDENTITY.terminalId,
        terminalSecret: 'sec',
      });
      const worker = new OutboxWorker(db, repo, client, graClient, undefined, () => 0);

      // Run 1: 503 failure -> transitions ops to FAILED with exponential backoff
      const t0 = Date.now() + 1_000;
      const r1 = await worker.runOnce(t0);
      assert.equal(r1.failed, 3); // SHIFT_OPENED, SALE_COMPLETED, AUDIT_EVENT_RECORDED

      // Run 2 after backoff (2s+): SHIFT_OPENED & SALE_COMPLETED succeed; poison event is QUARANTINED
      const r2 = await worker.runOnce(t0 + 10_000);
      assert.equal(r2.synced, 2);
      assert.equal(r2.quarantined, 1);

      const syncedSale = repo.listSales().find((s) => s.id === sale.id);
      assert.equal(syncedSale?.syncStatus, 'SYNCED');

      // Simulate duplicate delivery of same SALE_COMPLETED idempotency_key -> DUPLICATE -> COMPLETED cleanly
      const saleOutbox = repo.listOutboxEvents().find((e) => e.aggregateId === sale.id)!;
      db.prepare("UPDATE outbox_events SET status = 'PENDING', next_attempt_at = ? WHERE id = ?").run(
        new Date(t0).toISOString(),
        saleOutbox.id,
      );
      const rDup = await worker.runOnce(t0 + 20_000);
      assert.equal(rDup.synced, 1);
      assert.equal(seenOperationKeys.get(saleOutbox.idempotencyKey), 2);

      // Verify poison event is QUARANTINED with 2 preserved attempts (1 FAILED + 1 QUARANTINED)
      const qEvents = repo.listOutboxEvents().filter((e) => e.status === 'QUARANTINED');
      assert.equal(qEvents.length, 1);
      assert.equal(repo.listOutboxAttempts(poisonId).length, 2);

      // Manual retry returns operation to PENDING preserving attempt history, then completes
      rejectPoison = false;
      assert.equal(repo.retryQuarantinedOperation(poisonId, cashierId), true);
      const r3 = await worker.runOnce(t0 + 30_000);
      assert.equal(r3.synced, 1);
      const finalAttempts = repo.listOutboxAttempts(poisonId);
      assert.equal(finalAttempts.length, 3);
      assert.equal(finalAttempts[0]!.status, 'FAILED');
      assert.equal(finalAttempts[1]!.status, 'QUARANTINED');
      assert.equal(finalAttempts[2]!.status, 'COMPLETED');
      assert.equal(repo.getPendingOutboxCount(), 0);
      assert.ok(MAX_OUTBOX_ATTEMPTS === 8);
    } finally {
      server.closeAllConnections?.();
      await new Promise<void>((resolve) => server.close(() => resolve()));
      db.close();
    }
  });

  it('round-trips AES-256-GCM .esisamabak encrypted backup, integrity verification, and atomic .pending-restore', () => {
    const dir = makeTempDir();
    const dbPath = path.join(dir, 'esisama.sqlite');
    const db = openPosDatabase(dbPath);
    const repo = new SqlitePosRepository(db);
    repo.setSetting('backup_marker', 'keep-me-safe');

    const { fileName, buffer } = createEncryptedSqliteBackupBuffer(db, 'StrongPass!2026');
    assert.ok(fileName.endsWith('.esisamabak'));
    assert.throws(() => decryptSqliteBackupBuffer(buffer, 'WrongPass!2026'));

    // Mutate live DB after backup
    repo.setSetting('backup_marker', 'overwritten');
    db.close();

    // Stage restore (verifies PRAGMA integrity_check(1)) and apply atomically
    const staged = verifyAndStageSqliteRestore(buffer, 'StrongPass!2026', dbPath);
    assert.equal(staged.integrityOk, true);
    assert.equal(fs.existsSync(staged.pendingRestorePath), true);

    assert.equal(applyPendingRestoreIfPresent(dbPath), true);
    const restoredDb = openPosDatabase(dbPath);
    const restoredRepo = new SqlitePosRepository(restoredDb);
    assert.equal(restoredRepo.getSetting('backup_marker'), 'keep-me-safe');
    restoredDb.close();
  });
});
