import type { DatabaseSync } from 'node:sqlite';
import {
  ESCPOS_COMMANDS,
  RECEIPT_CURRENCY_LABEL,
  type DrawerPin,
  type MomoPaymentStatus,
} from '@esisama/shared-types';
import { calculateBasketTax } from '@esisama/tax-engine';
import type {
  SaleLineDraftInput,
  SqlitePosRepository,
} from '../../local-db/sqlite-repository.js';
import type {
  CashMovementType,
  EsisamaLocalSaleItemRecord,
  EsisamaLocalSaleRecord,
  LocalCashMovementRecord,
  LocalProductRecord,
  LocalReturnRecord,
} from '../../local-db/types.js';
import { generateUuidv7 } from '../../local-db/uuidv7.js';
import {
  buildDrawerKickBuffer,
  buildEscPosReceipt,
  buildNativeQrEscPos,
  buildRasterQrFallback,
  type PrinterSettings,
} from '../printing/escpos-receipt.js';
import type { RawPrinterTransport } from '../printing/windows-spooler.js';
import type { EntitlementService } from '../security/entitlement-verifier.js';
import type { GraFiscalService } from '../sync/gra-evat.js';

export interface CartItemInput {
  variantId: string;
  quantity: number;
  discountMinor?: number;
  // Untrusted caller fields (ignored during authoritative resolution):
  sku?: string;
  name?: string;
  unitPriceMinor?: number;
  taxClass?: string;
}

export interface CompleteSaleInput {
  terminalId: string;
  cashierId: string;
  shiftId: string;
  pricesIncludeTax: boolean;
  items: CartItemInput[];
  orderDiscountMinor?: number;
  receivedMinor: number;
  buyerName?: string;
  buyerTin?: string;
  paymentMethod?: 'CASH' | 'MOMO';
  paymentProvider?: string;
  paymentReference?: string;
  paymentId?: string;
  momoStatus?: MomoPaymentStatus;
  phoneMasked?: string;
  goodsReleasedOverride?: boolean;
  overrideBy?: string;
  overrideReason?: string;
  discountReason?: string;
  discountAuthorizedBy?: string;
}

export interface CompleteSaleResult {
  sale: EsisamaLocalSaleRecord;
  items: EsisamaLocalSaleItemRecord[];
  changeMinor: number;
  paymentMethod: 'CASH' | 'MOMO';
  paymentProvider?: string | null;
  paymentReference?: string | null;
  momoStatus: MomoPaymentStatus;
  goodsReleasedOverride: boolean;
  oversellWarnings: Array<{ variantId: string; name: string; previousQty: number; newQty: number }>;
  printStatus: 'PRINTED' | 'FAILED';
  printError?: string;
}

export interface ShiftZReport {
  shiftId: string;
  cashierId: string;
  openingFloatMinor: number;
  cashPaidInMinor: number;
  cashSalesMinor: number;
  momoSalesMinor: number;
  cashPaidOutMinor: number;
  cashDroppedMinor: number;
  expectedCashMinor: number;
  closingCashMinor: number;
  varianceMinor: number;
  saleCount: number;
}

export type HardwareTestAction = 'test-print' | 'test-qr' | 'test-cut' | 'test-drawer' | 'open-drawer';

export class EntitlementBlockedError extends Error {
  constructor(message: string) {
    super(message);
    this.name = 'EntitlementBlockedError';
  }
}

export class MomoConfirmationRequiredError extends Error {
  constructor(message: string) {
    super(message);
    this.name = 'MomoConfirmationRequiredError';
  }
}

export class PosController {
  constructor(
    private readonly db: DatabaseSync,
    private readonly repo: SqlitePosRepository,
    private readonly graFiscal: GraFiscalService,
    private readonly printer: RawPrinterTransport,
    private readonly getPrinterSettings: () => PrinterSettings,
    private readonly entitlements?: EntitlementService,
    private readonly nowFn: () => number = () => Date.now(),
  ) {}

  searchProducts(query: string): LocalProductRecord[] {
    return this.repo.searchProducts(query);
  }

  findByBarcode(barcode: string): LocalProductRecord | null {
    return this.repo.findProductByBarcode(barcode);
  }

  private assertSellingAllowed(): void {
    if (!this.entitlements) return;
    const ent = this.entitlements.evaluateState(this.nowFn());
    if (!ent.canSell || !ent.canOpenShift) {
      throw new EntitlementBlockedError(
        ent.reason ?? 'Terminal is in read-only export mode. Renew subscription or fix system clock.',
      );
    }
  }

  openShift(terminalId: string, cashierId: string, openingFloatMinor: number): string {
    this.assertSellingAllowed();
    if (!Number.isInteger(openingFloatMinor) || openingFloatMinor < 0) {
      throw new RangeError('Opening float must be a non-negative integer in minor units');
    }

    const identity = this.repo.getTerminalIdentity();
    const shiftId = generateUuidv7();
    const openedAt = new Date().toISOString();

    this.db.exec('BEGIN IMMEDIATE');
    try {
      const existing = this.db
        .prepare('SELECT id FROM local_shifts WHERE terminal_id = ? AND closed_at IS NULL LIMIT 1')
        .get(terminalId) as { id: string } | undefined;
      if (existing) {
        throw new Error(`Terminal ${terminalId} already has an open shift (${existing.id})`);
      }

      this.db
        .prepare(
          `INSERT INTO local_shifts (
            id, tenant_id, branch_id, register_id, terminal_id, cashier_id,
            opening_float_minor, cash_paid_in_minor, cash_paid_out_minor, cash_dropped_minor,
            opened_at, sync_status
          ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, 0, 0, ?, 'PENDING')`,
        )
        .run(
          shiftId,
          identity.tenantId,
          identity.branchId,
          identity.registerId,
          terminalId,
          cashierId,
          openingFloatMinor,
          openedAt,
        );

      this.repo.enqueueOutboxInTx(
        'SHIFT_OPENED',
        shiftId,
        {
          shift_id: shiftId,
          branch_id: identity.branchId,
          register_id: identity.registerId,
          terminal_id: terminalId,
          cashier_id: cashierId,
          opening_float_minor: openingFloatMinor,
          opened_at_utc: openedAt,
        },
        openedAt,
      );
      this.db
        .prepare(
          `INSERT INTO local_audit_logs (id, actor_id, action, payload, created_at, sync_status)
           VALUES (?, ?, 'SHIFT_OPEN', ?, ?, 'PENDING')`,
        )
        .run(generateUuidv7(), cashierId, JSON.stringify({ shiftId, openingFloatMinor }), openedAt);
      this.db.exec('COMMIT');
      return shiftId;
    } catch (err) {
      this.db.exec('ROLLBACK');
      throw err;
    }
  }

  recordCashMovement(input: {
    shiftId: string;
    movementType: CashMovementType;
    amountMinor: number;
    reason: string;
    actorId: string;
    supervisorId?: string | null;
  }): LocalCashMovementRecord {
    return this.repo.recordCashMovement(input);
  }

  recordCashPaidOut(
    shiftId: string,
    actorId: string,
    amountMinor: number,
    reference: string,
    supervisorId?: string,
  ): LocalCashMovementRecord {
    return this.repo.recordCashMovement({
      shiftId,
      movementType: 'PAID_OUT',
      amountMinor,
      reason: reference,
      actorId,
      supervisorId: supervisorId ?? null,
    });
  }

  closeShift(shiftId: string, cashierId: string, closingCashMinor: number): ShiftZReport {
    if (!Number.isInteger(closingCashMinor) || closingCashMinor < 0) {
      throw new RangeError('Closing cash must be a non-negative integer in minor units');
    }

    this.db.exec('BEGIN IMMEDIATE');
    try {
      const shift = this.db
        .prepare('SELECT * FROM local_shifts WHERE id = ?')
        .get(shiftId) as Record<string, unknown> | undefined;

      if (!shift) {
        throw new Error(`Shift ${shiftId} not found`);
      }
      if (shift.closed_at !== null) {
        throw new Error(`Shift ${shiftId} is already closed`);
      }

      const salesAgg = this.db
        .prepare(
          `SELECT
             COUNT(DISTINCT s.id) AS cnt,
             COALESCE(SUM(CASE WHEN p.method = 'CASH' THEN p.amount_minor ELSE 0 END), 0) AS total_cash,
             COALESCE(SUM(CASE WHEN p.method = 'MOMO' THEN p.amount_minor ELSE 0 END), 0) AS total_momo
           FROM local_sales s
           JOIN local_payments p ON p.sale_id = s.id
           WHERE s.shift_id = ? AND s.status != 'VOIDED'`,
        )
        .get(shiftId) as { cnt: number; total_cash: number; total_momo: number };

      const openingFloatMinor = Number(shift.opening_float_minor);
      const cashPaidInMinor = Number(shift.cash_paid_in_minor ?? 0);
      const cashPaidOutMinor = Number(shift.cash_paid_out_minor ?? 0);
      const cashDroppedMinor = Number(shift.cash_dropped_minor ?? 0);
      const cashSalesMinor = Number(salesAgg.total_cash);
      const momoSalesMinor = Number(salesAgg.total_momo);
      const expectedCashMinor =
        openingFloatMinor + cashPaidInMinor + cashSalesMinor - cashPaidOutMinor - cashDroppedMinor;
      const varianceMinor = closingCashMinor - expectedCashMinor;
      const closedAt = new Date().toISOString();

      const updateRes = this.db
        .prepare(
          `UPDATE local_shifts
           SET expected_cash_minor = ?, closing_cash_minor = ?, variance_minor = ?, closed_at = ?, sync_status = 'PENDING'
           WHERE id = ? AND closed_at IS NULL`,
        )
        .run(expectedCashMinor, closingCashMinor, varianceMinor, closedAt, shiftId);

      if (updateRes.changes !== 1) {
        throw new Error(`Shift ${shiftId} is already closed`);
      }

      this.db
        .prepare(
          `INSERT INTO local_audit_logs (id, actor_id, action, payload, created_at, sync_status)
           VALUES (?, ?, 'SHIFT_CLOSE', ?, ?, 'PENDING')`,
        )
        .run(
          generateUuidv7(),
          cashierId,
          JSON.stringify({ shiftId, expectedCashMinor, closingCashMinor, varianceMinor }),
          closedAt,
        );

      this.repo.enqueueOutboxInTx(
        'SHIFT_CLOSED',
        shiftId,
        {
          shift_id: shiftId,
          terminal_id: String(shift.terminal_id),
          cashier_id: String(shift.cashier_id),
          opening_float_minor: openingFloatMinor,
          cash_paid_in_minor: cashPaidInMinor,
          cash_paid_out_minor: cashPaidOutMinor,
          cash_dropped_minor: cashDroppedMinor,
          expected_cash_minor: expectedCashMinor,
          closing_cash_minor: closingCashMinor,
          variance_minor: varianceMinor,
          opened_at_utc: String(shift.opened_at),
          closed_at_utc: closedAt,
        },
        closedAt,
      );

      this.db.exec('COMMIT');
      return {
        shiftId,
        cashierId: String(shift.cashier_id),
        openingFloatMinor,
        cashPaidInMinor,
        cashSalesMinor,
        momoSalesMinor,
        cashPaidOutMinor,
        cashDroppedMinor,
        expectedCashMinor,
        closingCashMinor,
        varianceMinor,
        saleCount: Number(salesAgg.cnt),
      };
    } catch (err) {
      this.db.exec('ROLLBACK');
      throw err;
    }
  }

  async completeSale(input: CompleteSaleInput): Promise<CompleteSaleResult> {
    this.assertSellingAllowed();
    if (input.items.length === 0) {
      throw new Error('Cannot complete sale with empty cart');
    }

    const shiftRow = this.db
      .prepare('SELECT id, terminal_id, cashier_id, closed_at FROM local_shifts WHERE id = ?')
      .get(input.shiftId) as
      | { id: string; terminal_id: string; cashier_id: string; closed_at: string | null }
      | undefined;
    if (!shiftRow || shiftRow.closed_at !== null) {
      throw new Error('Active open shift is required to complete a sale');
    }
    if (shiftRow.cashier_id !== input.cashierId || shiftRow.terminal_id !== input.terminalId) {
      throw new Error('Shift does not belong to the authenticated cashier/terminal');
    }

    // Resolve authoritative product attributes from local_products (never trust client price/taxClass).
    const resolvedItems = input.items.map((item) => {
      if (!Number.isInteger(item.quantity) || item.quantity <= 0) {
        throw new RangeError(`Invalid item quantity: ${item.quantity}`);
      }
      const discountMinor = item.discountMinor ?? 0;
      if (!Number.isInteger(discountMinor) || discountMinor < 0) {
        throw new RangeError(`Invalid discountMinor: ${discountMinor}`);
      }

      const prod = this.repo.getProductByVariantId(item.variantId);
      if (!prod) {
        throw new Error(`Product variant (${item.variantId}) not found in local catalogue`);
      }
      if (prod.status !== 'active') {
        throw new Error(`Product "${prod.name}" is not sellable (status: ${prod.status})`);
      }

      return {
        prod,
        quantity: item.quantity,
        discountMinor,
      };
    });

    const nowIso = new Date().toISOString();
    const { id: taxConfigId, config: taxConfig } = this.repo.getActiveTaxConfig(nowIso);
    const orderDiscountMinor = input.orderDiscountMinor ?? 0;
    if (!Number.isInteger(orderDiscountMinor) || orderDiscountMinor < 0) {
      throw new RangeError('orderDiscountMinor must be a non-negative integer');
    }

    const basket = calculateBasketTax(
      resolvedItems.map((item) => ({
        unitPriceMinor: item.prod.unitPriceMinor,
        quantity: item.quantity,
        discountMinor: item.discountMinor,
        taxClass: item.prod.taxClass,
      })),
      input.pricesIncludeTax,
      { orderDiscountMinor, taxConfig },
    );

    const paymentMethod: 'CASH' | 'MOMO' = input.paymentMethod === 'MOMO' ? 'MOMO' : 'CASH';
    const paymentProvider =
      typeof input.paymentProvider === 'string' && input.paymentProvider.trim()
        ? input.paymentProvider.trim().slice(0, 64)
        : paymentMethod === 'MOMO'
          ? 'simulator'
          : null;
    const paymentReference =
      typeof input.paymentReference === 'string' && input.paymentReference.trim()
        ? input.paymentReference.trim().slice(0, 64)
        : null;

    let momoStatus: MomoPaymentStatus = 'confirmed';
    let goodsReleasedOverride = false;
    let overrideBy: string | null = null;
    let overrideReason: string | null = null;

    if (paymentMethod === 'MOMO') {
      if (!paymentReference) {
        throw new RangeError('Mobile Money transaction reference is required.');
      }
      const requestedStatus: MomoPaymentStatus = input.momoStatus ?? 'pending';
      if (requestedStatus === 'confirmed') {
        momoStatus = 'confirmed';
      } else if (input.goodsReleasedOverride) {
        const cleanReason = typeof input.overrideReason === 'string' ? input.overrideReason.trim() : '';
        if (!input.overrideBy || !cleanReason) {
          throw new MomoConfirmationRequiredError(
            'Supervisor override requires supervisor authorization and a non-empty override reason.',
          );
        }
        momoStatus = requestedStatus;
        goodsReleasedOverride = true;
        overrideBy = input.overrideBy;
        overrideReason = cleanReason;
      } else {
        throw new MomoConfirmationRequiredError(
          `Mobile Money payment is ${requestedStatus}. Strict confirmation is required before releasing goods, or authorize a Supervisor Override.`,
        );
      }
    }

    const effectiveReceivedMinor = paymentMethod === 'MOMO' ? basket.totalMinor : input.receivedMinor;
    if (
      paymentMethod === 'CASH' &&
      (!Number.isInteger(effectiveReceivedMinor) || effectiveReceivedMinor < basket.totalMinor)
    ) {
      throw new Error(
        `Insufficient cash tender: received ${effectiveReceivedMinor}, total ${basket.totalMinor}`,
      );
    }

    const changeMinor = paymentMethod === 'CASH' ? effectiveReceivedMinor - basket.totalMinor : 0;

    const lineDrafts: SaleLineDraftInput[] = resolvedItems.map((item, idx) => {
      const taxLine = basket.lines[idx]!;
      const lineDisc = item.discountMinor;
      const apportionedOrderDisc = Math.max(0, taxLine.discountMinor - lineDisc);
      return {
        lineIndex: idx,
        productId: item.prod.productId,
        variantId: item.prod.variantId,
        skuSnapshot: item.prod.sku,
        nameSnapshot: item.prod.name,
        taxClass: item.prod.taxClass,
        quantity: item.quantity,
        unitPriceMinor: item.prod.unitPriceMinor,
        subtotalMinor: taxLine.subtotalMinor,
        lineDiscountMinor: lineDisc,
        apportionedOrderDiscountMinor: apportionedOrderDisc,
        netMinor: taxLine.netMinor,
        nhilMinor: taxLine.nhilMinor,
        getfundMinor: taxLine.getfundMinor,
        vatMinor: taxLine.vatMinor,
        lineTotalMinor: taxLine.lineTotalMinor,
        trackInventory: item.prod.trackInventory,
      };
    });

    const saved = this.repo.saveSaleAtomically(
      {
        shiftId: input.shiftId,
        cashierId: input.cashierId,
        currency: RECEIPT_CURRENCY_LABEL,
        taxConfigurationId: taxConfigId,
        pricesIncludeTax: input.pricesIncludeTax,
        subtotalMinor: basket.subtotalMinor,
        discountMinor: basket.discountMinor,
        netMinor: basket.netMinor,
        nhilMinor: basket.nhilMinor,
        getfundMinor: basket.getfundMinor,
        vatMinor: basket.vatMinor,
        totalMinor: basket.totalMinor,
        buyerName: input.buyerName ?? null,
        buyerTin: input.buyerTin ?? null,
        createdAt: nowIso,
      },
      lineDrafts,
      {
        id: input.paymentId,
        method: paymentMethod,
        provider: paymentProvider,
        providerRef: paymentReference,
        status: momoStatus,
        amountMinor: basket.totalMinor,
        receivedMinor: effectiveReceivedMinor,
        changeMinor,
        phoneMasked: input.phoneMasked ?? null,
        goodsReleasedOverride,
        overrideBy,
        overrideReason,
        idempotencyKey: generateUuidv7(),
        initiatedAtUtc: nowIso,
        confirmedAtUtc: momoStatus === 'confirmed' ? nowIso : null,
      },
    );

    if (basket.discountMinor > 0) {
      this.repo.appendAuditLog(input.cashierId, 'DISCOUNT_APPLIED', {
        saleId: saved.sale.id,
        receiptNumber: saved.sale.receiptNumber,
        discountMinor: basket.discountMinor,
        reason: input.discountReason ?? null,
        authorizedBy: input.discountAuthorizedBy ?? input.cashierId,
      });
    }

    const fiscalItems = saved.items.map((it) => ({
      sale_item_id: it.id,
      line_index: it.lineIndex,
      product_id: it.productId,
      variant_id: it.variantId,
      sku_snapshot: it.skuSnapshot,
      name_snapshot: it.nameSnapshot,
      tax_class: it.taxClass,
      quantity: it.quantity,
      unit_price_minor: it.unitPriceMinor,
      subtotal_minor: it.subtotalMinor,
      line_discount_minor: it.lineDiscountMinor,
      apportioned_order_discount_minor: it.apportionedOrderDiscountMinor,
      net_minor: it.netMinor,
      nhil_minor: it.nhilMinor,
      getfund_minor: it.getfundMinor,
      vat_minor: it.vatMinor,
      line_total_minor: it.lineTotalMinor,
    }));

    const fiscalizedSale = await this.graFiscal.fiscalizeSale(
      saved.sale,
      fiscalItems,
      input.buyerName,
      input.buyerTin,
    );

    const settings = this.getPrinterSettings();
    let printStatus: 'PRINTED' | 'FAILED' = 'PRINTED';
    let printError: string | undefined;
    try {
      const escpos = buildEscPosReceipt(settings, {
        sale: fiscalizedSale,
        items: saved.items,
        receivedMinor: effectiveReceivedMinor,
        changeMinor,
        buyerName: input.buyerName,
        buyerTin: input.buyerTin,
        paymentMethod,
        paymentProvider,
        paymentReference,
        paymentStatus: momoStatus,
        goodsReleasedOverride,
        overrideReason,
        isReprint: false,
        kickDrawer: paymentMethod === 'CASH',
      });
      await this.printer.sendRaw(settings.printerName, escpos);
    } catch (err) {
      printStatus = 'FAILED';
      printError = err instanceof Error ? err.message : 'Printer error';
      this.repo.appendAuditLog(input.cashierId, 'PRINT_FAILED', {
        saleId: fiscalizedSale.id,
        receiptNumber: fiscalizedSale.receiptNumber,
        error: printError,
      });
    }

    return {
      sale: fiscalizedSale,
      items: saved.items,
      changeMinor,
      paymentMethod,
      paymentProvider,
      paymentReference,
      momoStatus,
      goodsReleasedOverride,
      oversellWarnings: saved.oversellWarnings,
      printStatus,
      printError,
    };
  }

  voidSale(input: {
    saleId: string;
    reason: string;
    actorId: string;
    approvedBy: string;
  }): { voidId: string; receiptNumber: string } {
    return this.repo.voidSaleAtomically(input);
  }

  async createReturn(input: {
    saleId: string;
    reason: string;
    actorId: string;
    approvedBy: string | null;
    items: Array<{ saleItemId: string; quantity: number }>;
    restock: boolean;
  }): Promise<LocalReturnRecord> {
    const ret = this.repo.createReturnAtomically(input);
    try {
      const res = await this.graFiscal.submitCreditNoteIdempotent({
        returnId: ret.id,
        saleId: ret.saleId,
        creditNoteNumber: ret.creditNoteNumber,
        amountMinor: ret.totalRefundMinor,
        reason: ret.reason,
        createdAt: ret.createdAtUtc,
      });
      return {
        ...ret,
        fiscalStatus: 'SIGNED',
        fiscalSdcId: res.sdcId,
        fiscalQr: res.qrPayload,
      };
    } catch {
      // Queue GRA_CREDIT_NOTE in outbox when GRA E-VAT is offline
      this.repo.enqueueOutboxInTx('GRA_CREDIT_NOTE', ret.id, {
        returnId: ret.id,
        saleId: ret.saleId,
        creditNoteNumber: ret.creditNoteNumber,
        amountMinor: ret.totalRefundMinor,
        reason: ret.reason,
        createdAt: ret.createdAtUtc,
      });
      return ret;
    }
  }

  async reprintReceipt(saleId: string, actorId: string): Promise<void> {
    const sale = this.repo.listSales().find((s) => s.id === saleId);
    if (!sale) {
      throw new Error(`Sale ${saleId} not found`);
    }

    const itemRows = this.db
      .prepare('SELECT * FROM local_sale_items WHERE sale_id = ? ORDER BY line_index ASC')
      .all(saleId) as Array<Record<string, unknown>>;

    const items: EsisamaLocalSaleItemRecord[] = itemRows.map((r) => ({
      id: String(r.id),
      saleId: String(r.sale_id),
      lineIndex: Number(r.line_index),
      productId: String(r.product_id),
      variantId: String(r.variant_id),
      skuSnapshot: String(r.sku_snapshot),
      nameSnapshot: String(r.name_snapshot),
      taxClass: String(r.tax_class) as EsisamaLocalSaleItemRecord['taxClass'],
      quantity: Number(r.quantity),
      unitPriceMinor: Number(r.unit_price_minor),
      subtotalMinor: Number(r.subtotal_minor),
      lineDiscountMinor: Number(r.line_discount_minor ?? 0),
      apportionedOrderDiscountMinor: Number(r.apportioned_order_discount_minor ?? 0),
      netMinor: Number(r.net_minor),
      nhilMinor: Number(r.nhil_minor),
      getfundMinor: Number(r.getfund_minor),
      vatMinor: Number(r.vat_minor),
      lineTotalMinor: Number(r.line_total_minor),
    }));

    const payment = this.db
      .prepare(
        'SELECT method, received_minor, change_minor, provider, provider_ref, status, goods_released_override, override_reason FROM local_payments WHERE sale_id = ? LIMIT 1',
      )
      .get(saleId) as
      | {
          method: string;
          received_minor: number;
          change_minor: number;
          provider: string | null;
          provider_ref: string | null;
          status: string;
          goods_released_override: number;
          override_reason: string | null;
        }
      | undefined;

    const settings = this.getPrinterSettings();
    const escpos = buildEscPosReceipt(settings, {
      sale,
      items,
      receivedMinor: payment?.received_minor ?? sale.totalMinor,
      changeMinor: payment?.change_minor ?? 0,
      buyerName: sale.buyerName,
      buyerTin: sale.buyerTin,
      paymentMethod: payment?.method === 'MOMO' ? 'MOMO' : 'CASH',
      paymentProvider: payment?.provider ?? null,
      paymentReference: payment?.provider_ref ?? null,
      paymentStatus: payment?.status ?? null,
      goodsReleasedOverride: Number(payment?.goods_released_override ?? 0) === 1,
      overrideReason: payment?.override_reason ?? null,
      isReprint: true,
      kickDrawer: false,
    });

    await this.printer.sendRaw(settings.printerName, escpos);
    this.repo.appendAuditLog(actorId, 'RECEIPT_REPRINT', { saleId, receiptNumber: sale.receiptNumber });
  }

  async runHardwareTest(
    action: HardwareTestAction,
    actorId: string,
    overridePin?: DrawerPin,
  ): Promise<void> {
    const settings = this.getPrinterSettings();
    const pin = overridePin ?? settings.drawerPin;

    if (action === 'test-drawer' || action === 'open-drawer') {
      await this.printer.sendRaw(settings.printerName, buildDrawerKickBuffer(pin));
      if (action === 'open-drawer') {
        this.repo.appendAuditLog(actorId, 'MANUAL_DRAWER_OPEN', { pin });
      }
      return;
    }

    if (action === 'test-cut') {
      const buf = Buffer.concat([
        Buffer.from(ESCPOS_COMMANDS.INIT, 'binary'),
        Buffer.from('Esisama POS Auto-Cut Test\n\n\n', 'ascii'),
        Buffer.from(ESCPOS_COMMANDS.FEED_AND_CUT, 'binary'),
      ]);
      await this.printer.sendRaw(settings.printerName, buf);
      return;
    }

    if (action === 'test-qr') {
      const payload = 'https://evat.gra.gov.gh/verify?sdc=TEST-12345';
      const width = settings.paperWidth === '58mm' ? 32 : 48;
      const qr =
        settings.qrMode === 'native'
          ? buildNativeQrEscPos(payload)
          : buildRasterQrFallback(payload, width);
      const buf = Buffer.concat([
        Buffer.from(ESCPOS_COMMANDS.INIT, 'binary'),
        Buffer.from('Esisama GRA QR Test\n', 'ascii'),
        qr,
        Buffer.from('\n\n\n', 'ascii'),
        settings.autoCut ? Buffer.from(ESCPOS_COMMANDS.FEED_AND_CUT, 'binary') : Buffer.alloc(0),
      ]);
      await this.printer.sendRaw(settings.printerName, buf);
      return;
    }

    const identity = this.repo.getTerminalIdentity();
    const sampleSale: EsisamaLocalSaleRecord = {
      id: generateUuidv7(),
      tenantId: identity.tenantId,
      branchId: identity.branchId,
      registerId: identity.registerId,
      terminalId: identity.terminalId,
      shiftId: generateUuidv7(),
      cashierId: actorId,
      receiptSeq: 0,
      receiptNumber: `${identity.branchCode}-${identity.terminalCode}-20261211-0000`,
      prevHash: '0'.repeat(64),
      rowHash: '0'.repeat(64),
      status: 'COMPLETED',
      currency: RECEIPT_CURRENCY_LABEL,
      taxConfigurationId: 'default',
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
      fiscalSdcId: 'SDC-TEST-001',
      fiscalQr: 'https://evat.gra.gov.gh/verify?sdc=SDC-TEST-001&mode=SIMULATION',
      isSimulation: true,
      syncStatus: 'SYNCED',
      createdAt: new Date().toISOString(),
    };
    const buf = buildEscPosReceipt(settings, {
      sale: sampleSale,
      items: [
        {
          nameSnapshot: 'Sample Act 1151 Item',
          quantity: 1,
          unitPriceMinor: 12000,
          lineTotalMinor: 12000,
        },
      ],
      receivedMinor: 12000,
      changeMinor: 0,
      isReprint: false,
      kickDrawer: false,
    });
    await this.printer.sendRaw(settings.printerName, buf);
  }
}
