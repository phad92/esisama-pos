import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import { calculateLineTax } from '@esisama/tax-engine';
import { verifySaleHashChain, GENESIS_HASH } from '../local-db/hash-chain.js';
import {
  canApplyDesktopUpdate,
  CORE_MIGRATIONS,
  DEFAULT_TAX_CONFIG_ID,
  MigrationFailedError,
  openPosDatabase,
  rollbackFromPreMigrationBackup,
} from '../local-db/schema.js';
import { SqlitePosRepository } from '../local-db/sqlite-repository.js';
import { generateUuidv7, isValidUuidv7 } from '../local-db/uuidv7.js';

function makeTempDir(): string {
  return fs.mkdtempSync(path.join(os.tmpdir(), 'esisama-db-'));
}

describe('SQLite WAL, UUIDv7, Migrations, Stock Projection & Recovery', () => {
  it('enables WAL mode and synchronous=FULL with versioned migrations', () => {
    const dir = makeTempDir();
    const db = openPosDatabase(path.join(dir, 'pos.sqlite'));
    const journal = db.prepare('PRAGMA journal_mode;').get() as { journal_mode: string };
    const sync = db.prepare('PRAGMA synchronous;').get() as { synchronous: number };
    const migs = db.prepare('SELECT version, name FROM schema_migrations ORDER BY version ASC').all() as Array<{
      version: number;
      name: string;
    }>;

    assert.equal(journal.journal_mode.toLowerCase(), 'wal');
    assert.equal(sync.synchronous, 2);
    assert.ok(migs.length >= 2);
    assert.equal(migs[0]!.version, 1);
    db.close();
  });

  it('generates monotonic RFC 9562 UUIDv7 IDs across 2,000 rapid iterations', () => {
    const ids: string[] = [];
    for (let i = 0; i < 2000; i++) {
      const id = generateUuidv7();
      assert.equal(isValidUuidv7(id), true);
      if (i > 0) {
        assert.ok(id > ids[i - 1]!, `Expected ${id} > ${ids[i - 1]}`);
      }
      ids.push(id);
    }
  });

  it('takes automatic pre-migration backup and rolls back cleanly on migration failure', () => {
    const dir = makeTempDir();
    const dbPath = path.join(dir, 'pos.sqlite');
    const backupDir = path.join(dir, 'pre-mig');
    const db = openPosDatabase(dbPath);
    const repo = new SqlitePosRepository(db);
    repo.setSetting('sentinel_key', 'original-value');
    db.close();

    const failingMigrations = [
      ...CORE_MIGRATIONS,
      {
        version: 99,
        name: '099_deliberate_failure',
        up: (migDb: DatabaseSync) => {
          migDb.exec("UPDATE local_settings SET value = 'mutated' WHERE key = 'sentinel_key';");
          throw new Error('Simulated DDL failure');
        },
      },
    ];

    let capturedBackup: string | null = null;
    assert.throws(
      () => openPosDatabase(dbPath, { migrations: failingMigrations, backupDir }),
      (err: unknown) => {
        assert.ok(err instanceof MigrationFailedError);
        capturedBackup = err.backupPath;
        return true;
      },
    );

    assert.ok(capturedBackup && fs.existsSync(capturedBackup));
    rollbackFromPreMigrationBackup(dbPath, capturedBackup!);

    const recovered = openPosDatabase(dbPath);
    const recRepo = new SqlitePosRepository(recovered);
    assert.equal(recRepo.getSetting('sentinel_key'), 'original-value');
    recovered.close();
  });

  it('blocks updates when a shift is open or unsynchronised sales exist', () => {
    const dir = makeTempDir();
    const db = openPosDatabase(path.join(dir, 'pos.sqlite'));
    const repo = new SqlitePosRepository(db);

    assert.equal(canApplyDesktopUpdate(db).allowed, true);

    const shiftId = generateUuidv7();
    db.prepare(
      `INSERT INTO local_shifts (id, terminal_id, cashier_id, opening_float_minor, opened_at)
       VALUES (?, 'term-1', 'cashier-1', 0, ?)`,
    ).run(shiftId, new Date().toISOString());

    const gateOpenShift = canApplyDesktopUpdate(db);
    assert.equal(gateOpenShift.allowed, false);
    assert.equal(gateOpenShift.openShiftCount, 1);

    db.prepare('UPDATE local_shifts SET closed_at = ? WHERE id = ?').run(new Date().toISOString(), shiftId);
    repo.enqueueOutboxInTx('SHIFT_OPENED', shiftId, { shift_id: shiftId });

    const gatePendingOutbox = canApplyDesktopUpdate(db);
    assert.equal(gatePendingOutbox.allowed, false);
    assert.equal(gatePendingOutbox.pendingOutboxCount, 1);

    db.prepare("UPDATE outbox_events SET status = 'COMPLETED'").run();
    assert.equal(canApplyDesktopUpdate(db).allowed, true);
    db.close();
  });

  it('commits sales with <BRANCH>-<TERM>-<YYYYMMDD>-<SEQ> numbering, hash chain, and negative-stock allowance', () => {
    const dir = makeTempDir();
    const db = openPosDatabase(path.join(dir, 'pos.sqlite'));
    const repo = new SqlitePosRepository(db);

    const variantId = generateUuidv7();
    const productId = generateUuidv7();
    repo.upsertProducts([
      {
        product_id: productId,
        variant_id: variantId,
        sku: 'MALT-01',
        barcodes: ['6031234567890', 'ALT-603123'],
        name: 'Malta Guinness',
        category: 'Beverages',
        unit_price_minor: 12000,
        tax_class: 'standard',
        track_inventory: true,
        quantity_on_hand: 1,
        status: 'active',
        version: 1,
        updated_at_utc: '2026-12-11T10:00:00.000Z',
      },
    ]);

    assert.ok(repo.findProductByBarcode('ALT-603123'));

    const tax = calculateLineTax({ unitPriceMinor: 12000, quantity: 2, taxClass: 'standard' }, true);
    const saved = repo.saveSaleAtomically(
      {
        shiftId: generateUuidv7(),
        cashierId: generateUuidv7(),
        currency: 'GHS',
        taxConfigurationId: DEFAULT_TAX_CONFIG_ID,
        pricesIncludeTax: true,
        subtotalMinor: tax.subtotalMinor,
        discountMinor: tax.discountMinor,
        netMinor: tax.netMinor,
        nhilMinor: tax.nhilMinor,
        getfundMinor: tax.getfundMinor,
        vatMinor: tax.vatMinor,
        totalMinor: tax.lineTotalMinor,
        createdAt: '2026-12-11T12:00:00.000Z',
      },
      [
        {
          lineIndex: 0,
          productId,
          variantId,
          skuSnapshot: 'MALT-01',
          nameSnapshot: 'Malta Guinness',
          taxClass: 'standard',
          quantity: 2,
          unitPriceMinor: 12000,
          subtotalMinor: tax.subtotalMinor,
          lineDiscountMinor: 0,
          apportionedOrderDiscountMinor: 0,
          netMinor: tax.netMinor,
          nhilMinor: tax.nhilMinor,
          getfundMinor: tax.getfundMinor,
          vatMinor: tax.vatMinor,
          lineTotalMinor: tax.lineTotalMinor,
          trackInventory: true,
        },
      ],
      {
        method: 'CASH',
        status: 'confirmed',
        amountMinor: tax.lineTotalMinor,
        receivedMinor: 25000,
        changeMinor: 1000,
      },
    );

    assert.equal(saved.sale.receiptNumber, 'ACC01-T01-20261211-0001');
    assert.equal(saved.sale.prevHash, GENESIS_HASH);
    assert.equal(saved.sale.oversellWarning, true);
    assert.equal(saved.oversellWarnings.length, 1);
    assert.equal(saved.oversellWarnings[0]!.newQty, -1);

    const prodAfter = repo.getProductByVariantId(variantId);
    assert.equal(prodAfter?.quantityOnHand, -1);
    assert.equal(prodAfter?.negativeFlag, true);
    assert.equal(repo.listNegativeStockAlerts().length, 1);

    const sales = repo.listSales();
    assert.equal(verifySaleHashChain(sales).valid, true);
    const tampered = [{ ...sales[0]!, totalMinor: 100 }];
    assert.equal(verifySaleHashChain(tampered).valid, false);
    db.close();
  });

  it('recovers durably from simulated interrupted-write / power loss without losing committed sales', () => {
    const dir = makeTempDir();
    const dbPath = path.join(dir, 'powerloss.sqlite');
    const db1 = openPosDatabase(dbPath);
    const repo1 = new SqlitePosRepository(db1);

    const variantId = generateUuidv7();
    const productId = generateUuidv7();
    repo1.upsertProducts([
      {
        product_id: productId,
        variant_id: variantId,
        sku: 'RICE-5KG',
        barcodes: ['888001'],
        name: 'Jasmine Rice 5kg',
        unit_price_minor: 10000,
        tax_class: 'standard',
        track_inventory: false,
        quantity_on_hand: null,
        status: 'active',
        version: 1,
        updated_at_utc: '2026-12-11T08:00:00.000Z',
      },
    ]);

    const tax = calculateLineTax({ unitPriceMinor: 10000, quantity: 1, taxClass: 'standard' }, true);
    const committed = repo1.saveSaleAtomically(
      {
        shiftId: generateUuidv7(),
        cashierId: generateUuidv7(),
        currency: 'GHS',
        taxConfigurationId: DEFAULT_TAX_CONFIG_ID,
        pricesIncludeTax: true,
        subtotalMinor: tax.subtotalMinor,
        discountMinor: 0,
        netMinor: tax.netMinor,
        nhilMinor: tax.nhilMinor,
        getfundMinor: tax.getfundMinor,
        vatMinor: tax.vatMinor,
        totalMinor: tax.lineTotalMinor,
        createdAt: '2026-12-11T09:00:00.000Z',
      },
      [
        {
          lineIndex: 0,
          productId,
          variantId,
          skuSnapshot: 'RICE-5KG',
          nameSnapshot: 'Jasmine Rice 5kg',
          taxClass: 'standard',
          quantity: 1,
          unitPriceMinor: 10000,
          subtotalMinor: tax.subtotalMinor,
          lineDiscountMinor: 0,
          apportionedOrderDiscountMinor: 0,
          netMinor: tax.netMinor,
          nhilMinor: tax.nhilMinor,
          getfundMinor: tax.getfundMinor,
          vatMinor: tax.vatMinor,
          lineTotalMinor: tax.lineTotalMinor,
          trackInventory: false,
        },
      ],
      { method: 'CASH', status: 'confirmed', amountMinor: 10000, receivedMinor: 10000, changeMinor: 0 },
    );

    // Begin an uncommitted write simulating mid-transaction power loss, then close abruptly.
    db1.exec('BEGIN IMMEDIATE');
    db1.prepare("INSERT INTO local_settings (key, value) VALUES ('partial_write', 'should_rollback')").run();
    db1.close();

    const db2 = openPosDatabase(dbPath);
    const repo2 = new SqlitePosRepository(db2);
    const integrity = db2.prepare('PRAGMA integrity_check(1)').get() as { integrity_check: string };
    assert.equal(integrity.integrity_check, 'ok');
    assert.equal(repo2.getSetting('partial_write'), null);
    assert.equal(repo2.listSales().length, 1);
    assert.equal(repo2.listSales()[0]!.id, committed.sale.id);
    assert.equal(repo2.getPendingOutboxCount(), 1);
    db2.close();
  });
});
