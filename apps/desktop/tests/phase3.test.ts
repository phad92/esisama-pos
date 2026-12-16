import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { ESCPOS_COMMANDS } from '@esisama/shared-types';
import { DEFAULT_TAX_CONFIG_ID, openPosDatabase } from '../local-db/schema.js';
import { DEFAULT_TERMINAL_IDENTITY, SqlitePosRepository } from '../local-db/sqlite-repository.js';
import { generateUuidv7 } from '../local-db/uuidv7.js';
import { buildEscPosReceipt, type PrinterSettings } from '../electron/printing/escpos-receipt.js';
import {
  MemoryPrinterTransport,
  RetryingPrinterTransport,
  type RawPrinterTransport,
} from '../electron/printing/windows-spooler.js';
import { KeyboardWedgeInterceptor } from '../electron/scanner/barcode-scanner.js';
import { GraFiscalService, MockGraEvatClient, StubGraEvatClient } from '../electron/sync/gra-evat.js';
import { MomoConfirmationRequiredError, PosController } from '../electron/ipc/pos-controller.js';

function makeTempDbPath(): string {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'esisama-p3-'));
  return path.join(dir, 'pos.sqlite');
}

const DEFAULT_SETTINGS: PrinterSettings = {
  printerName: 'Generic / Text Only',
  paperWidth: '80mm',
  drawerPin: 'pin2',
  qrMode: 'native',
  autoCut: true,
  shopName: 'Accra Test Shop',
  shopTin: 'C0001234567',
  branchCode: 'ACC01',
  terminalCode: 'T01',
};

describe('Phase 3: Hardware, GRA E-VAT, Sales, Returns & Voids', () => {
  it('formats 80mm ESC/POS receipt with GHS, Act 1151 lines, QR, cut, and Pin 2 kick', () => {
    const buf = buildEscPosReceipt(DEFAULT_SETTINGS, {
      sale: {
        id: generateUuidv7(),
        tenantId: DEFAULT_TERMINAL_IDENTITY.tenantId,
        branchId: DEFAULT_TERMINAL_IDENTITY.branchId,
        registerId: DEFAULT_TERMINAL_IDENTITY.registerId,
        terminalId: DEFAULT_TERMINAL_IDENTITY.terminalId,
        shiftId: generateUuidv7(),
        cashierId: generateUuidv7(),
        receiptSeq: 1,
        receiptNumber: 'ACC01-T01-20261211-0001',
        prevHash: '0'.repeat(64),
        rowHash: 'a'.repeat(64),
        status: 'COMPLETED',
        currency: 'GHS',
        taxConfigurationId: DEFAULT_TAX_CONFIG_ID,
        pricesIncludeTax: true,
        subtotalMinor: 12000,
        discountMinor: 0,
        netMinor: 10000,
        nhilMinor: 250,
        getfundMinor: 250,
        vatMinor: 1500,
        totalMinor: 12000,
        oversellWarning: false,
        buyerName: null,
        buyerTin: null,
        fiscalStatus: 'SIGNED',
        fiscalSdcId: 'SDC-123',
        fiscalQr: 'https://evat.gra.gov.gh/verify?sdc=SDC-123&mode=SIMULATION',
        isSimulation: true,
        syncStatus: 'PENDING',
        createdAt: '2026-12-11T17:00:00.000Z',
      },
      items: [
        {
          nameSnapshot: 'Wood piggy bank',
          quantity: 1,
          unitPriceMinor: 12000,
          lineTotalMinor: 12000,
        },
      ],
      receivedMinor: 15000,
      changeMinor: 3000,
      kickDrawer: true,
    });

    const text = buf.toString('latin1');
    assert.ok(text.includes('ACC01-T01-20261211-0001'));
    assert.ok(text.includes('GHS 120.00'));
    assert.ok(text.includes('NHIL (2.5%)'));
    assert.ok(text.includes('GETFund (2.5%)'));
    assert.ok(text.includes('VAT (15%)'));
    assert.ok(text.includes('GRA SDC ID: SDC-123'));
    assert.ok(text.includes('SIMULATION / NON-FISCAL'));
    assert.ok(!text.includes('₵'));
    assert.ok(buf.includes(Buffer.from(ESCPOS_COMMANDS.FEED_AND_CUT, 'binary')));
    assert.ok(buf.includes(Buffer.from(ESCPOS_COMMANDS.DRAWER_PIN_2, 'binary')));
  });

  it('retries transient printer disconnects via RetryingPrinterTransport', async () => {
    let attempts = 0;
    const flakyTransport: RawPrinterTransport = {
      async sendRaw() {
        attempts++;
        if (attempts < 3) throw new Error('Printer temporarily offline');
      },
    };
    const retrying = new RetryingPrinterTransport(flakyTransport, 3, 5);
    await retrying.sendRaw('Generic', Buffer.from('TEST'));
    assert.equal(attempts, 3);
  });

  it('intercepts rapid keyboard-wedge barcode bursts and ignores slow human typing', () => {
    const scanner = new KeyboardWedgeInterceptor({ maxInterKeyMs: 25, prefix: '$' });
    const events: string[] = [];
    scanner.onScan((ev) => events.push(ev.barcode));

    let t = 1000;
    for (const ch of '$6031234567890') {
      scanner.handleKey(ch, (t += 10));
    }
    assert.equal(scanner.handleKey('Enter', (t += 10)), true);
    assert.deepEqual(events, ['6031234567890']);

    t = 5000;
    for (const ch of '12345') {
      scanner.handleKey(ch, (t += 100));
    }
    assert.equal(scanner.handleKey('Enter', (t += 100)), false);
    assert.equal(events.length, 1);
  });

  it('completes cash sale, prevents unconfirmed MoMo without override, supports partial return & void', async () => {
    const db = openPosDatabase(makeTempDbPath());
    const repo = new SqlitePosRepository(db);
    const printer = new MemoryPrinterTransport();
    const gra = new GraFiscalService(db, new MockGraEvatClient('accepted'));
    const ctrl = new PosController(db, repo, gra, printer, () => DEFAULT_SETTINGS);

    const productId = generateUuidv7();
    const variantId = generateUuidv7();
    repo.upsertProducts([
      {
        product_id: productId,
        variant_id: variantId,
        sku: 'PIG-01',
        barcodes: ['6031234567890'],
        name: 'Wood piggy bank',
        unit_price_minor: 12000,
        tax_class: 'standard',
        track_inventory: true,
        quantity_on_hand: 5,
        status: 'active',
        version: 1,
        updated_at_utc: '2026-12-11T17:00:00.000Z',
      },
    ]);

    const cashierId = generateUuidv7();
    const supervisorId = generateUuidv7();
    const shiftId = ctrl.openShift(DEFAULT_TERMINAL_IDENTITY.terminalId, cashierId, 50000);

    // Unconfirmed MoMo without supervisor override must be blocked
    await assert.rejects(
      () =>
        ctrl.completeSale({
          terminalId: DEFAULT_TERMINAL_IDENTITY.terminalId,
          cashierId,
          shiftId,
          pricesIncludeTax: true,
          receivedMinor: 0,
          paymentMethod: 'MOMO',
          paymentProvider: 'simulator',
          paymentReference: 'MOMO-PENDING-1',
          momoStatus: 'pending',
          items: [{ variantId, quantity: 1 }],
        }),
      (err: unknown) => err instanceof MomoConfirmationRequiredError,
    );

    // Complete Cash sale (2 units -> stock 5 -> 3)
    const saleRes = await ctrl.completeSale({
      terminalId: DEFAULT_TERMINAL_IDENTITY.terminalId,
      cashierId,
      shiftId,
      pricesIncludeTax: true,
      receivedMinor: 30000,
      items: [{ variantId, quantity: 2 }],
    });
    assert.equal(saleRes.sale.totalMinor, 24000);
    assert.equal(saleRes.changeMinor, 6000);
    assert.equal(saleRes.sale.fiscalStatus, 'SIGNED');
    assert.equal(saleRes.sale.isSimulation, true);
    assert.equal(repo.getProductByVariantId(variantId)?.quantityOnHand, 3);

    // Reprint must never kick drawer
    await ctrl.reprintReceipt(saleRes.sale.id, cashierId);
    assert.equal(printer.jobs.length, 2);
    assert.ok(printer.jobs[0]!.payload.includes(Buffer.from(ESCPOS_COMMANDS.DRAWER_PIN_2, 'binary')));
    assert.ok(!printer.jobs[1]!.payload.includes(Buffer.from(ESCPOS_COMMANDS.DRAWER_PIN_2, 'binary')));

    // Partial return (1 of 2 units) issues CN-... credit note & restocks 3 -> 4
    const ret = await ctrl.createReturn({
      saleId: saleRes.sale.id,
      reason: 'Customer changed mind',
      actorId: supervisorId,
      approvedBy: supervisorId,
      items: [{ saleItemId: saleRes.items[0]!.id, quantity: 1 }],
      restock: true,
    });
    assert.ok(ret.creditNoteNumber.startsWith('CN-ACC01-T01-'));
    assert.equal(ret.totalRefundMinor, 12000);
    assert.equal(ret.fiscalStatus, 'SIGNED');
    assert.equal(repo.getProductByVariantId(variantId)?.quantityOnHand, 4);

    // Complete another sale and Void it (restores stock)
    const sale2 = await ctrl.completeSale({
      terminalId: DEFAULT_TERMINAL_IDENTITY.terminalId,
      cashierId,
      shiftId,
      pricesIncludeTax: true,
      receivedMinor: 12000,
      items: [{ variantId, quantity: 1 }],
    });
    assert.equal(repo.getProductByVariantId(variantId)?.quantityOnHand, 3);

    ctrl.voidSale({
      saleId: sale2.sale.id,
      reason: 'Duplicate entry',
      actorId: supervisorId,
      approvedBy: supervisorId,
    });
    assert.equal(repo.getProductByVariantId(variantId)?.quantityOnHand, 4);

    const z = ctrl.closeShift(shiftId, cashierId, 74000);
    assert.equal(z.expectedCashMinor, 50000 + 24000);
    assert.equal(z.varianceMinor, 0);
    db.close();
  });

  it('queues GRA_INVOICE in outbox when GRA E-VAT is offline', async () => {
    const db = openPosDatabase(makeTempDbPath());
    const repo = new SqlitePosRepository(db);
    const printer = new MemoryPrinterTransport();
    const gra = new GraFiscalService(db, new StubGraEvatClient(true));
    const ctrl = new PosController(db, repo, gra, printer, () => DEFAULT_SETTINGS);

    const productId = generateUuidv7();
    const variantId = generateUuidv7();
    repo.upsertProducts([
      {
        product_id: productId,
        variant_id: variantId,
        sku: 'PIG-01',
        barcodes: ['6031234567890'],
        name: 'Wood piggy bank',
        unit_price_minor: 12000,
        tax_class: 'standard',
        track_inventory: false,
        quantity_on_hand: null,
        status: 'active',
        version: 1,
        updated_at_utc: '2026-12-11T17:00:00.000Z',
      },
    ]);

    const cashierId = generateUuidv7();
    const shiftId = ctrl.openShift(DEFAULT_TERMINAL_IDENTITY.terminalId, cashierId, 0);
    const res = await ctrl.completeSale({
      terminalId: DEFAULT_TERMINAL_IDENTITY.terminalId,
      cashierId,
      shiftId,
      pricesIncludeTax: true,
      receivedMinor: 12000,
      items: [{ variantId, quantity: 1 }],
    });

    assert.equal(res.sale.fiscalStatus, 'PENDING');
    const graOutbox = repo.listOutboxEvents().filter((e) => e.eventType === 'GRA_INVOICE');
    assert.equal(graOutbox.length, 1);
    db.close();
  });
});
