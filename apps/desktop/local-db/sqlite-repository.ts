import type { DatabaseSync } from 'node:sqlite';
import type {
  EsisamaProductVariantDto,
  EsisamaSaleItemPayload,
  EsisamaSalePayload,
  EsisamaStockMovementPayload,
  OutboxAttemptRecord,
  SyncCashierCredentialDto,
  SyncOutboxEventType,
  TaxConfigurationDto,
} from '@esisama/contracts';
import type {
  FiscalStatus,
  MomoPaymentStatus,
  OutboxStatus,
  PaymentMethod,
  StockMovementType,
  SyncStatus,
  TaxClass,
} from '@esisama/shared-types';
import {
  calculateReturnBasketTax,
  GH_ACT_1151_DEFAULT_CONFIG,
  selectEffectiveTaxConfig,
  type TaxConfig,
} from '@esisama/tax-engine';
import { computeSaleRowHash, GENESIS_HASH } from './hash-chain.js';
import { DEFAULT_TAX_CONFIG_ID } from './schema.js';
import type {
  CashMovementType,
  EsisamaLocalPaymentRecord,
  EsisamaLocalSaleItemRecord,
  EsisamaLocalSaleRecord,
  LocalCashierRecord,
  LocalCashMovementRecord,
  LocalProductRecord,
  LocalReturnRecord,
  LocalShiftRecord,
  LocalStockMovementRecord,
  LocalTaxConfigRecord,
  OutboxEventRecord,
  TerminalIdentity,
} from './types.js';
import { generateUuidv7 } from './uuidv7.js';

export const DEFAULT_TERMINAL_IDENTITY: TerminalIdentity = {
  tenantId: '0193b6b0-0001-7000-8000-000000000001',
  branchId: '0193b6d0-0001-7000-8000-000000000001',
  branchCode: 'ACC01',
  registerId: '0193b6d1-0001-7000-8000-000000000001',
  terminalId: '0193b6e0-1111-7000-8000-000000000001',
  terminalCode: 'T01',
  registeredAtUtc: '2026-01-01T00:00:00.000Z',
};

export interface LocalPaymentInput {
  id?: string;
  method: PaymentMethod;
  provider?: string | null;
  providerRef?: string | null;
  status: MomoPaymentStatus;
  amountMinor: number;
  receivedMinor: number;
  changeMinor: number;
  phoneMasked?: string | null;
  goodsReleasedOverride?: boolean;
  overrideBy?: string | null;
  overrideReason?: string | null;
  idempotencyKey?: string;
  initiatedAtUtc?: string;
  confirmedAtUtc?: string | null;
}

export interface SaleDraftInput {
  id?: string;
  shiftId: string;
  cashierId: string;
  currency: string;
  taxConfigurationId: string;
  pricesIncludeTax: boolean;
  subtotalMinor: number;
  discountMinor: number;
  netMinor: number;
  nhilMinor: number;
  getfundMinor: number;
  vatMinor: number;
  totalMinor: number;
  buyerName?: string | null;
  buyerTin?: string | null;
  createdAt?: string;
}

export interface SaleLineDraftInput {
  lineIndex: number;
  productId: string;
  variantId: string;
  skuSnapshot: string;
  nameSnapshot: string;
  taxClass: TaxClass;
  quantity: number;
  unitPriceMinor: number;
  subtotalMinor: number;
  lineDiscountMinor: number;
  apportionedOrderDiscountMinor: number;
  netMinor: number;
  nhilMinor: number;
  getfundMinor: number;
  vatMinor: number;
  lineTotalMinor: number;
  trackInventory: boolean;
}

export interface SaveSaleResult {
  sale: EsisamaLocalSaleRecord;
  items: EsisamaLocalSaleItemRecord[];
  payment: EsisamaLocalPaymentRecord;
  stockMovements: LocalStockMovementRecord[];
  oversellWarnings: Array<{ variantId: string; name: string; previousQty: number; newQty: number }>;
  outboxEventId: string;
}

export interface ReturnItemRequest {
  saleItemId: string;
  quantity: number;
}

function sanitizeCode(raw: string, fallback: string): string {
  const cleaned = raw.toUpperCase().replace(/[^A-Z0-9]/g, '').slice(0, 8);
  return cleaned.length >= 2 ? cleaned : fallback;
}

function utcYmd(iso: string): string {
  return iso.slice(0, 10).replace(/-/g, '');
}

/**
 * SQLite-backed Esisama local repository implementing atomic WAL transactions,
 * UUIDv7 offline record generation, derived stock projections (negative stock allowed),
 * `<BRANCH>-<TERM>-<YYYYMMDD>-<SEQ>` receipt numbering, and durable outbox + attempts.
 */
export class SqlitePosRepository {
  constructor(private readonly db: DatabaseSync) {}

  getTerminalIdentity(): TerminalIdentity {
    const row = this.db
      .prepare('SELECT * FROM terminal_identity WHERE singleton_id = 1')
      .get() as Record<string, unknown> | undefined;
    if (!row) {
      return { ...DEFAULT_TERMINAL_IDENTITY };
    }
    return {
      tenantId: String(row.tenant_id),
      branchId: String(row.branch_id),
      branchCode: String(row.branch_code),
      registerId: String(row.register_id),
      terminalId: String(row.terminal_id),
      terminalCode: String(row.terminal_code),
      registeredAtUtc: String(row.registered_at_utc),
    };
  }

  hasRegisteredIdentity(): boolean {
    const row = this.db.prepare('SELECT 1 FROM terminal_identity WHERE singleton_id = 1').get();
    return Boolean(row);
  }

  setTerminalIdentity(identity: TerminalIdentity): void {
    this.db
      .prepare(
        `INSERT INTO terminal_identity (
          singleton_id, tenant_id, branch_id, branch_code, register_id, terminal_id, terminal_code, registered_at_utc
        ) VALUES (1, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(singleton_id) DO UPDATE SET
          tenant_id = excluded.tenant_id,
          branch_id = excluded.branch_id,
          branch_code = excluded.branch_code,
          register_id = excluded.register_id,
          terminal_id = excluded.terminal_id,
          terminal_code = excluded.terminal_code,
          registered_at_utc = excluded.registered_at_utc`,
      )
      .run(
        identity.tenantId,
        identity.branchId,
        sanitizeCode(identity.branchCode, 'ACC01'),
        identity.registerId,
        identity.terminalId,
        sanitizeCode(identity.terminalCode, 'T01'),
        identity.registeredAtUtc,
      );
  }

  upsertTaxConfigurations(configs: TaxConfigurationDto[]): void {
    if (configs.length === 0) return;
    const stmt = this.db.prepare(
      `INSERT INTO local_tax_configurations (
        id, jurisdiction, code, name, vat_rate_bps, nhil_rate_bps, getfund_rate_bps,
        effective_from_utc, effective_to_utc, is_active
      ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
      ON CONFLICT(id) DO UPDATE SET
        jurisdiction = excluded.jurisdiction,
        code = excluded.code,
        name = excluded.name,
        vat_rate_bps = excluded.vat_rate_bps,
        nhil_rate_bps = excluded.nhil_rate_bps,
        getfund_rate_bps = excluded.getfund_rate_bps,
        effective_from_utc = excluded.effective_from_utc,
        effective_to_utc = excluded.effective_to_utc,
        is_active = 1`,
    );
    this.db.exec('BEGIN IMMEDIATE');
    try {
      for (const c of configs) {
        stmt.run(
          c.id,
          c.jurisdiction,
          c.code,
          c.name,
          c.vat_rate_bps,
          c.nhil_rate_bps,
          c.getfund_rate_bps,
          c.effective_from_utc,
          c.effective_to_utc,
        );
      }
      if (configs.every((c) => c.id !== DEFAULT_TAX_CONFIG_ID)) {
        this.db.prepare('UPDATE local_tax_configurations SET is_active = 0 WHERE id = ?').run(DEFAULT_TAX_CONFIG_ID);
      }
      this.db.exec('COMMIT');
    } catch (err) {
      this.db.exec('ROLLBACK');
      throw err;
    }
  }

  getActiveTaxConfig(atUtc: string = new Date().toISOString()): { id: string; config: TaxConfig } {
    const rows = this.db
      .prepare('SELECT * FROM local_tax_configurations WHERE is_active = 1')
      .all() as Array<Record<string, unknown>>;
    if (rows.length === 0) {
      return { id: DEFAULT_TAX_CONFIG_ID, config: GH_ACT_1151_DEFAULT_CONFIG };
    }
    const mapped: Array<LocalTaxConfigRecord> = rows.map((r) => ({
      id: String(r.id),
      jurisdiction: String(r.jurisdiction),
      code: String(r.code),
      name: String(r.name),
      vatRateBps: Number(r.vat_rate_bps),
      nhilRateBps: Number(r.nhil_rate_bps),
      getfundRateBps: Number(r.getfund_rate_bps),
      effectiveFromUtc: String(r.effective_from_utc),
      effectiveToUtc: r.effective_to_utc ? String(r.effective_to_utc) : null,
      isActive: Number(r.is_active) === 1,
    }));

    try {
      const selected = selectEffectiveTaxConfig(
        mapped.map((m) => ({
          code: m.code,
          vatBps: m.vatRateBps,
          nhilBps: m.nhilRateBps,
          getfundBps: m.getfundRateBps,
          effectiveFromUtc: m.effectiveFromUtc,
          effectiveToUtc: m.effectiveToUtc,
        })),
        atUtc,
      );
      const match = mapped.find((m) => m.code === selected.code);
      return { id: match?.id ?? DEFAULT_TAX_CONFIG_ID, config: selected };
    } catch {
      const first = mapped[0]!;
      return {
        id: first.id,
        config: {
          code: first.code,
          vatBps: first.vatRateBps,
          nhilBps: first.nhilRateBps,
          getfundBps: first.getfundRateBps,
          effectiveFromUtc: first.effectiveFromUtc,
          effectiveToUtc: first.effectiveToUtc,
        },
      };
    }
  }

  getLastSaleHash(): { receiptSeq: number; rowHash: string } | null {
    const row = this.db
      .prepare('SELECT receipt_seq, row_hash FROM local_sales ORDER BY receipt_seq DESC LIMIT 1')
      .get() as { receipt_seq: number; row_hash: string } | undefined;
    return row ? { receiptSeq: Number(row.receipt_seq), rowHash: String(row.row_hash) } : null;
  }

  private allocateSequenceInTx(sequenceKey: string): number {
    const existing = this.db
      .prepare('SELECT current_value FROM local_sequences WHERE sequence_key = ?')
      .get(sequenceKey) as { current_value: number } | undefined;
    const nextVal = existing ? Number(existing.current_value) + 1 : 1;
    this.db
      .prepare(
        `INSERT INTO local_sequences (sequence_key, current_value) VALUES (?, ?)
         ON CONFLICT(sequence_key) DO UPDATE SET current_value = excluded.current_value`,
      )
      .run(sequenceKey, nextVal);
    return nextVal;
  }

  private formatReceiptNumber(identity: TerminalIdentity, isoUtc: string, seq: number, creditNote = false): string {
    const branch = sanitizeCode(identity.branchCode, 'ACC01');
    const term = sanitizeCode(identity.terminalCode, 'T01');
    const ymd = utcYmd(isoUtc);
    const padded = String(seq).padStart(4, '0');
    return creditNote ? `CN-${branch}-${term}-${ymd}-${padded}` : `${branch}-${term}-${ymd}-${padded}`;
  }

  saveSaleAtomically(
    draft: SaleDraftInput,
    items: SaleLineDraftInput[],
    paymentInput: LocalPaymentInput,
  ): SaveSaleResult {
    const identity = this.getTerminalIdentity();
    const saleId = draft.id ?? generateUuidv7();
    const createdAt = draft.createdAt ?? new Date().toISOString();
    const ymd = utcYmd(createdAt);
    const receiptSeqKey = `RECEIPT:${ymd}`;

    this.db.exec('BEGIN IMMEDIATE');
    try {
      const last = this.db
        .prepare('SELECT receipt_seq, row_hash FROM local_sales ORDER BY receipt_seq DESC LIMIT 1')
        .get() as { receipt_seq: number; row_hash: string } | undefined;

      const receiptSeq = last ? Number(last.receipt_seq) + 1 : 1;
      const prevHash = last ? String(last.row_hash) : GENESIS_HASH;
      const dailySeq = this.allocateSequenceInTx(receiptSeqKey);
      const receiptNumber = this.formatReceiptNumber(identity, createdAt, dailySeq, false);

      const rowHash = computeSaleRowHash({
        id: saleId,
        shiftId: draft.shiftId,
        cashierId: draft.cashierId,
        receiptSeq,
        receiptNumber,
        prevHash,
        currency: draft.currency,
        netMinor: draft.netMinor,
        nhilMinor: draft.nhilMinor,
        getfundMinor: draft.getfundMinor,
        vatMinor: draft.vatMinor,
        discountMinor: draft.discountMinor,
        totalMinor: draft.totalMinor,
        createdAt,
      });

      const oversellWarnings: Array<{ variantId: string; name: string; previousQty: number; newQty: number }> = [];
      const stockMovements: LocalStockMovementRecord[] = [];

      const selectBalance = this.db.prepare(
        'SELECT quantity_on_hand FROM local_stock_balances WHERE variant_id = ?',
      );
      const upsertBalance = this.db.prepare(
        `INSERT INTO local_stock_balances (variant_id, quantity_on_hand, negative_flag, updated_at_utc)
         VALUES (?, ?, ?, ?)
         ON CONFLICT(variant_id) DO UPDATE SET
           quantity_on_hand = excluded.quantity_on_hand,
           negative_flag = excluded.negative_flag,
           updated_at_utc = excluded.updated_at_utc`,
      );
      const insertMovement = this.db.prepare(
        `INSERT INTO local_stock_movements (
          id, branch_id, variant_id, movement_type, quantity_delta, previous_qty, new_qty,
          reference_type, reference_id, oversell_flag, reason, actor_id, occurred_at_utc, sync_status
        ) VALUES (?, ?, ?, 'SALE_DEDUCTION', ?, ?, ?, 'SALE', ?, ?, ?, ?, ?, 'PENDING')`,
      );

      for (const item of items) {
        if (!item.trackInventory) continue;
        const balRow = selectBalance.get(item.variantId) as { quantity_on_hand: number } | undefined;
        const previousQty = balRow ? Number(balRow.quantity_on_hand) : 0;
        const quantityDelta = -item.quantity;
        const newQty = previousQty + quantityDelta;
        const oversellFlag = newQty < 0;

        upsertBalance.run(item.variantId, newQty, oversellFlag ? 1 : 0, createdAt);
        const movementId = generateUuidv7();
        const reason = `Sale ${receiptNumber}`;
        insertMovement.run(
          movementId,
          identity.branchId,
          item.variantId,
          quantityDelta,
          previousQty,
          newQty,
          saleId,
          oversellFlag ? 1 : 0,
          reason,
          draft.cashierId,
          createdAt,
        );
        stockMovements.push({
          id: movementId,
          branchId: identity.branchId,
          variantId: item.variantId,
          productName: item.nameSnapshot,
          sku: item.skuSnapshot,
          movementType: 'SALE_DEDUCTION',
          quantityDelta,
          previousQty,
          newQty,
          referenceType: 'SALE',
          referenceId: saleId,
          oversellFlag,
          reason,
          actorId: draft.cashierId,
          occurredAtUtc: createdAt,
          syncStatus: 'PENDING',
        });

        if (oversellFlag) {
          oversellWarnings.push({
            variantId: item.variantId,
            name: item.nameSnapshot,
            previousQty,
            newQty,
          });
        }
      }

      const oversellWarning = oversellWarnings.length > 0;
      const sale: EsisamaLocalSaleRecord = {
        id: saleId,
        tenantId: identity.tenantId,
        branchId: identity.branchId,
        registerId: identity.registerId,
        terminalId: identity.terminalId,
        shiftId: draft.shiftId,
        cashierId: draft.cashierId,
        receiptSeq,
        receiptNumber,
        prevHash,
        rowHash,
        status: 'COMPLETED',
        currency: draft.currency,
        taxConfigurationId: draft.taxConfigurationId,
        pricesIncludeTax: draft.pricesIncludeTax,
        subtotalMinor: draft.subtotalMinor,
        discountMinor: draft.discountMinor,
        netMinor: draft.netMinor,
        nhilMinor: draft.nhilMinor,
        getfundMinor: draft.getfundMinor,
        vatMinor: draft.vatMinor,
        totalMinor: draft.totalMinor,
        oversellWarning,
        buyerName: draft.buyerName ?? null,
        buyerTin: draft.buyerTin ?? null,
        fiscalStatus: 'PENDING',
        fiscalSdcId: null,
        fiscalQr: null,
        isSimulation: false,
        syncStatus: 'PENDING',
        createdAt,
      };

      this.db
        .prepare(
          `INSERT INTO local_sales (
            id, tenant_id, branch_id, register_id, terminal_id, shift_id, cashier_id,
            receipt_seq, receipt_number, prev_hash, row_hash, status, currency,
            tax_configuration_id, prices_include_tax, subtotal_minor, discount_minor,
            net_minor, nhil_minor, getfund_minor, vat_minor, total_minor, oversell_warning,
            buyer_name, buyer_tin, fiscal_status, fiscal_sdc_id, fiscal_qr, is_simulation,
            sync_status, created_at
          ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'COMPLETED', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING', NULL, NULL, 0, 'PENDING', ?)`,
        )
        .run(
          sale.id,
          sale.tenantId,
          sale.branchId,
          sale.registerId,
          sale.terminalId,
          sale.shiftId,
          sale.cashierId,
          sale.receiptSeq,
          sale.receiptNumber,
          sale.prevHash,
          sale.rowHash,
          sale.currency,
          sale.taxConfigurationId,
          sale.pricesIncludeTax ? 1 : 0,
          sale.subtotalMinor,
          sale.discountMinor,
          sale.netMinor,
          sale.nhilMinor,
          sale.getfundMinor,
          sale.vatMinor,
          sale.totalMinor,
          sale.oversellWarning ? 1 : 0,
          sale.buyerName,
          sale.buyerTin,
          sale.createdAt,
        );

      const savedItems: EsisamaLocalSaleItemRecord[] = [];
      const insertItem = this.db.prepare(
        `INSERT INTO local_sale_items (
          id, sale_id, line_index, product_id, variant_id, sku_snapshot, name_snapshot,
          tax_class, quantity, unit_price_minor, subtotal_minor, line_discount_minor,
          apportioned_order_discount_minor, net_minor, nhil_minor, getfund_minor, vat_minor, line_total_minor
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
      );
      for (const item of items) {
        const saleItemId = generateUuidv7();
        insertItem.run(
          saleItemId,
          saleId,
          item.lineIndex,
          item.productId,
          item.variantId,
          item.skuSnapshot,
          item.nameSnapshot,
          item.taxClass,
          item.quantity,
          item.unitPriceMinor,
          item.subtotalMinor,
          item.lineDiscountMinor,
          item.apportionedOrderDiscountMinor,
          item.netMinor,
          item.nhilMinor,
          item.getfundMinor,
          item.vatMinor,
          item.lineTotalMinor,
        );
        savedItems.push({
          id: saleItemId,
          saleId,
          lineIndex: item.lineIndex,
          productId: item.productId,
          variantId: item.variantId,
          skuSnapshot: item.skuSnapshot,
          nameSnapshot: item.nameSnapshot,
          taxClass: item.taxClass,
          quantity: item.quantity,
          unitPriceMinor: item.unitPriceMinor,
          subtotalMinor: item.subtotalMinor,
          lineDiscountMinor: item.lineDiscountMinor,
          apportionedOrderDiscountMinor: item.apportionedOrderDiscountMinor,
          netMinor: item.netMinor,
          nhilMinor: item.nhilMinor,
          getfundMinor: item.getfundMinor,
          vatMinor: item.vatMinor,
          lineTotalMinor: item.lineTotalMinor,
        });
      }

      const payment: EsisamaLocalPaymentRecord = {
        id: paymentInput.id ?? generateUuidv7(),
        saleId,
        method: paymentInput.method,
        provider: paymentInput.provider ?? null,
        providerRef: paymentInput.providerRef ?? null,
        status: paymentInput.status,
        amountMinor: paymentInput.amountMinor,
        receivedMinor: paymentInput.receivedMinor,
        changeMinor: paymentInput.changeMinor,
        phoneMasked: paymentInput.phoneMasked ?? null,
        goodsReleasedOverride: Boolean(paymentInput.goodsReleasedOverride),
        overrideBy: paymentInput.overrideBy ?? null,
        overrideReason: paymentInput.overrideReason ?? null,
        idempotencyKey: paymentInput.idempotencyKey ?? generateUuidv7(),
        initiatedAtUtc: paymentInput.initiatedAtUtc ?? createdAt,
        confirmedAtUtc:
          paymentInput.confirmedAtUtc !== undefined
            ? paymentInput.confirmedAtUtc
            : paymentInput.status === 'confirmed'
              ? createdAt
              : null,
      };

      this.db
        .prepare(
          `INSERT INTO local_payments (
            id, sale_id, method, provider, provider_ref, status, amount_minor, received_minor,
            change_minor, phone_masked, goods_released_override, override_by, override_reason,
            idempotency_key, initiated_at_utc, confirmed_at_utc
          ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
        )
        .run(
          payment.id,
          payment.saleId,
          payment.method,
          payment.provider,
          payment.providerRef,
          payment.status,
          payment.amountMinor,
          payment.receivedMinor,
          payment.changeMinor,
          payment.phoneMasked,
          payment.goodsReleasedOverride ? 1 : 0,
          payment.overrideBy,
          payment.overrideReason,
          payment.idempotencyKey,
          payment.initiatedAtUtc,
          payment.confirmedAtUtc,
        );

      const canonicalItems: EsisamaSaleItemPayload[] = savedItems.map((it) => ({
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

      const canonicalMovements: EsisamaStockMovementPayload[] = stockMovements.map((m) => ({
        movement_id: m.id,
        branch_id: m.branchId,
        variant_id: m.variantId,
        movement_type: m.movementType,
        quantity_delta: m.quantityDelta,
        reference_type: m.referenceType,
        reference_id: m.referenceId,
        oversell_flag: m.oversellFlag,
        reason: m.reason,
        actor_id: m.actorId,
        occurred_at_utc: m.occurredAtUtc,
      }));

      const outboxPayload: EsisamaSalePayload = {
        sale_id: sale.id,
        branch_id: sale.branchId,
        register_id: sale.registerId,
        terminal_id: sale.terminalId,
        shift_id: sale.shiftId,
        cashier_id: sale.cashierId,
        customer_id: null,
        receipt_number: sale.receiptNumber,
        terminal_seq: sale.receiptSeq,
        prev_hash: sale.prevHash,
        row_hash: sale.rowHash,
        currency: sale.currency,
        tax_configuration_id: sale.taxConfigurationId,
        prices_include_tax: sale.pricesIncludeTax,
        subtotal_minor: sale.subtotalMinor,
        discount_minor: sale.discountMinor,
        net_minor: sale.netMinor,
        nhil_minor: sale.nhilMinor,
        getfund_minor: sale.getfundMinor,
        vat_minor: sale.vatMinor,
        total_minor: sale.totalMinor,
        oversell_warning: sale.oversellWarning,
        buyer_name: sale.buyerName,
        buyer_tin: sale.buyerTin,
        fiscal_status: sale.fiscalStatus,
        fiscal_sdc_id: sale.fiscalSdcId,
        fiscal_qr: sale.fiscalQr,
        is_simulation: sale.isSimulation,
        completed_at_utc: sale.createdAt,
        items: canonicalItems,
        payments: [
          {
            payment_id: payment.id,
            method: payment.method,
            provider: payment.provider as EsisamaSalePayload['payments'][number]['provider'],
            provider_ref: payment.providerRef,
            status: payment.status,
            amount_minor: payment.amountMinor,
            received_minor: payment.receivedMinor,
            change_minor: payment.changeMinor,
            phone_masked: payment.phoneMasked,
            goods_released_override: payment.goodsReleasedOverride,
            override_by: payment.overrideBy,
            override_reason: payment.overrideReason,
            idempotency_key: payment.idempotencyKey,
            initiated_at_utc: payment.initiatedAtUtc,
            confirmed_at_utc: payment.confirmedAtUtc,
          },
        ],
        stock_movements: canonicalMovements,
      };

      const outboxEventId = this.enqueueOutboxInTx(
        'SALE_COMPLETED',
        sale.id,
        outboxPayload as unknown as Record<string, unknown>,
        createdAt,
      );

      if (oversellWarning) {
        this.appendAuditLogInTx(draft.cashierId, 'OVERSELL_WARNING', {
          saleId: sale.id,
          receiptNumber: sale.receiptNumber,
          oversellWarnings,
        }, createdAt, false);
      }

      if (payment.goodsReleasedOverride && payment.overrideBy) {
        this.appendAuditLogInTx(
          payment.overrideBy,
          'MOMO_SUPERVISOR_OVERRIDE',
          {
            saleId: sale.id,
            paymentId: payment.id,
            receiptNumber: sale.receiptNumber,
            provider: payment.provider,
            providerRef: payment.providerRef,
            overrideReason: payment.overrideReason,
            amountMinor: payment.amountMinor,
          },
          createdAt,
          true,
        );
      }

      this.db.exec('COMMIT');
      return {
        sale,
        items: savedItems,
        payment,
        stockMovements,
        oversellWarnings,
        outboxEventId,
      };
    } catch (err) {
      this.db.exec('ROLLBACK');
      throw err;
    }
  }

  voidSaleAtomically(input: {
    saleId: string;
    reason: string;
    actorId: string;
    approvedBy: string;
  }): { voidId: string; receiptNumber: string } {
    const reason = input.reason.trim();
    if (!reason) {
      throw new RangeError('Void reason is required.');
    }
    const nowIso = new Date().toISOString();
    const identity = this.getTerminalIdentity();

    this.db.exec('BEGIN IMMEDIATE');
    try {
      const saleRow = this.db
        .prepare('SELECT id, receipt_number, status FROM local_sales WHERE id = ?')
        .get(input.saleId) as { id: string; receipt_number: string; status: string } | undefined;
      if (!saleRow) {
        throw new Error(`Sale ${input.saleId} not found.`);
      }
      if (saleRow.status !== 'COMPLETED') {
        throw new RangeError(`Cannot void sale ${saleRow.receipt_number} with status ${saleRow.status}.`);
      }

      const voidId = generateUuidv7();
      this.db
        .prepare("UPDATE local_sales SET status = 'VOIDED' WHERE id = ? AND status = 'COMPLETED'")
        .run(input.saleId);
      this.db
        .prepare(
          `INSERT INTO local_voids (id, sale_id, reason, actor_id, approved_by, created_at_utc, sync_status)
           VALUES (?, ?, ?, ?, ?, ?, 'PENDING')`,
        )
        .run(voidId, input.saleId, reason, input.actorId, input.approvedBy, nowIso);

      const saleItems = this.db
        .prepare(
          `SELECT si.variant_id, si.quantity, p.track_inventory
           FROM local_sale_items si
           LEFT JOIN local_products p ON p.variant_id = si.variant_id
           WHERE si.sale_id = ?`,
        )
        .all(input.saleId) as Array<{ variant_id: string; quantity: number; track_inventory: number | null }>;

      const reversedMovements: EsisamaStockMovementPayload[] = [];
      for (const item of saleItems) {
        if (item.track_inventory === 0) continue;
        const bal = this.db
          .prepare('SELECT quantity_on_hand FROM local_stock_balances WHERE variant_id = ?')
          .get(item.variant_id) as { quantity_on_hand: number } | undefined;
        const previousQty = bal ? Number(bal.quantity_on_hand) : 0;
        const newQty = previousQty + Number(item.quantity);
        this.db
          .prepare(
            `INSERT INTO local_stock_balances (variant_id, quantity_on_hand, negative_flag, updated_at_utc)
             VALUES (?, ?, ?, ?)
             ON CONFLICT(variant_id) DO UPDATE SET
               quantity_on_hand = excluded.quantity_on_hand,
               negative_flag = excluded.negative_flag,
               updated_at_utc = excluded.updated_at_utc`,
          )
          .run(item.variant_id, newQty, newQty < 0 ? 1 : 0, nowIso);

        const movementId = generateUuidv7();
        this.db
          .prepare(
            `INSERT INTO local_stock_movements (
              id, branch_id, variant_id, movement_type, quantity_delta, previous_qty, new_qty,
              reference_type, reference_id, oversell_flag, reason, actor_id, occurred_at_utc, sync_status
            ) VALUES (?, ?, ?, 'VOID_REVERSAL', ?, ?, ?, 'VOID', ?, ?, ?, ?, ?, 'PENDING')`,
          )
          .run(
            movementId,
            identity.branchId,
            item.variant_id,
            Number(item.quantity),
            previousQty,
            newQty,
            voidId,
            newQty < 0 ? 1 : 0,
            `Void ${saleRow.receipt_number}: ${reason}`,
            input.approvedBy,
            nowIso,
          );
        reversedMovements.push({
          movement_id: movementId,
          branch_id: identity.branchId,
          variant_id: item.variant_id,
          movement_type: 'VOID_REVERSAL',
          quantity_delta: Number(item.quantity),
          reference_type: 'VOID',
          reference_id: voidId,
          oversell_flag: newQty < 0,
          reason: `Void ${saleRow.receipt_number}: ${reason}`,
          actor_id: input.approvedBy,
          occurred_at_utc: nowIso,
        });
      }

      this.enqueueOutboxInTx(
        'SALE_VOIDED',
        input.saleId,
        {
          void_id: voidId,
          sale_id: input.saleId,
          receipt_number: saleRow.receipt_number,
          reason,
          actor_id: input.actorId,
          approved_by: input.approvedBy,
          voided_at_utc: nowIso,
          stock_movements: reversedMovements,
        },
        nowIso,
      );
      this.appendAuditLogInTx(
        input.approvedBy,
        'SALE_VOIDED',
        { voidId, saleId: input.saleId, receiptNumber: saleRow.receipt_number, reason, actorId: input.actorId },
        nowIso,
        false,
      );

      this.db.exec('COMMIT');
      return { voidId, receiptNumber: saleRow.receipt_number };
    } catch (err) {
      this.db.exec('ROLLBACK');
      throw err;
    }
  }

  createReturnAtomically(input: {
    saleId: string;
    reason: string;
    actorId: string;
    approvedBy: string | null;
    items: ReturnItemRequest[];
    restock: boolean;
  }): LocalReturnRecord {
    const reason = input.reason.trim();
    if (!reason) {
      throw new RangeError('Return reason is required.');
    }
    if (input.items.length === 0) {
      throw new RangeError('At least one return item is required.');
    }
    const nowIso = new Date().toISOString();
    const identity = this.getTerminalIdentity();

    this.db.exec('BEGIN IMMEDIATE');
    try {
      const saleRow = this.db
        .prepare('SELECT * FROM local_sales WHERE id = ?')
        .get(input.saleId) as Record<string, unknown> | undefined;
      if (!saleRow) {
        throw new Error(`Sale ${input.saleId} not found.`);
      }
      const saleStatus = String(saleRow.status);
      if (saleStatus === 'VOIDED' || saleStatus === 'RETURNED') {
        throw new RangeError(`Cannot create return for sale ${String(saleRow.receipt_number)} (${saleStatus}).`);
      }

      const saleItemRows = this.db
        .prepare('SELECT * FROM local_sale_items WHERE sale_id = ?')
        .all(input.saleId) as Array<Record<string, unknown>>;
      const saleItemMap = new Map(saleItemRows.map((r) => [String(r.id), r]));

      const alreadyReturnedRows = this.db
        .prepare(
          `SELECT ri.sale_item_id, COALESCE(SUM(ri.quantity), 0) AS returned_qty
           FROM local_return_items ri
           JOIN local_returns ret ON ret.id = ri.return_id
           WHERE ret.sale_id = ?
           GROUP BY ri.sale_item_id`,
        )
        .all(input.saleId) as Array<{ sale_item_id: string; returned_qty: number }>;
      const returnedQtyMap = new Map(alreadyReturnedRows.map((r) => [r.sale_item_id, Number(r.returned_qty)]));

      const returnInputs = input.items.map((reqItem) => {
        if (!Number.isInteger(reqItem.quantity) || reqItem.quantity <= 0) {
          throw new RangeError(`Return quantity must be a positive integer.`);
        }
        const orig = saleItemMap.get(reqItem.saleItemId);
        if (!orig) {
          throw new RangeError(`Sale item ${reqItem.saleItemId} does not belong to sale ${input.saleId}.`);
        }
        const origQty = Number(orig.quantity);
        const alreadyReturned = returnedQtyMap.get(reqItem.saleItemId) ?? 0;
        const remaining = origQty - alreadyReturned;
        if (reqItem.quantity > remaining) {
          throw new RangeError(
            `Cannot return ${reqItem.quantity} of "${String(orig.name_snapshot)}"; only ${remaining} remaining.`,
          );
        }
        return {
          orig,
          reqQty: reqItem.quantity,
          taxInput: {
            unitPriceMinor: Number(orig.unit_price_minor),
            originalQuantity: origQty,
            returnQuantity: reqItem.quantity,
            originalDiscountMinor:
              Number(orig.line_discount_minor ?? 0) + Number(orig.apportioned_order_discount_minor ?? 0),
            taxClass: String(orig.tax_class) as TaxClass,
          },
        };
      });

      const taxRow = this.db
        .prepare('SELECT * FROM local_tax_configurations WHERE id = ?')
        .get(String(saleRow.tax_configuration_id)) as Record<string, unknown> | undefined;
      const taxConfig: TaxConfig = taxRow
        ? {
            code: String(taxRow.code),
            vatBps: Number(taxRow.vat_rate_bps),
            nhilBps: Number(taxRow.nhil_rate_bps),
            getfundBps: Number(taxRow.getfund_rate_bps),
          }
        : GH_ACT_1151_DEFAULT_CONFIG;

      const basket = calculateReturnBasketTax(
        returnInputs.map((r) => r.taxInput),
        Number(saleRow.prices_include_tax) === 1,
        taxConfig,
      );

      const cnSeq = this.allocateSequenceInTx(`CREDIT_NOTE:${utcYmd(nowIso)}`);
      const creditNoteNumber = this.formatReceiptNumber(identity, nowIso, cnSeq, true);
      const returnId = generateUuidv7();

      this.db
        .prepare(
          `INSERT INTO local_returns (
            id, sale_id, branch_id, terminal_id, credit_note_number, reason, actor_id, approved_by,
            net_minor, nhil_minor, getfund_minor, vat_minor, total_refund_minor, restock,
            fiscal_status, created_at_utc, sync_status
          ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING', ?, 'PENDING')`,
        )
        .run(
          returnId,
          input.saleId,
          identity.branchId,
          identity.terminalId,
          creditNoteNumber,
          reason,
          input.actorId,
          input.approvedBy,
          basket.netMinor,
          basket.nhilMinor,
          basket.getfundMinor,
          basket.vatMinor,
          basket.totalMinor,
          input.restock ? 1 : 0,
          nowIso,
        );

      const insertReturnItem = this.db.prepare(
        `INSERT INTO local_return_items (
          id, return_id, sale_item_id, variant_id, quantity,
          net_minor, nhil_minor, getfund_minor, vat_minor, line_total_minor, restock
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
      );
      const restockMovements: EsisamaStockMovementPayload[] = [];

      returnInputs.forEach((entry, idx) => {
        const lineTax = basket.lines[idx]!;
        const variantId = String(entry.orig.variant_id);
        const saleItemId = String(entry.orig.id);
        insertReturnItem.run(
          generateUuidv7(),
          returnId,
          saleItemId,
          variantId,
          entry.reqQty,
          lineTax.netMinor,
          lineTax.nhilMinor,
          lineTax.getfundMinor,
          lineTax.vatMinor,
          lineTax.lineTotalMinor,
          input.restock ? 1 : 0,
        );
        returnedQtyMap.set(saleItemId, (returnedQtyMap.get(saleItemId) ?? 0) + entry.reqQty);

        if (input.restock) {
          const prod = this.db
            .prepare('SELECT track_inventory FROM local_products WHERE variant_id = ?')
            .get(variantId) as { track_inventory: number } | undefined;
          if (!prod || prod.track_inventory === 1) {
            const bal = this.db
              .prepare('SELECT quantity_on_hand FROM local_stock_balances WHERE variant_id = ?')
              .get(variantId) as { quantity_on_hand: number } | undefined;
            const previousQty = bal ? Number(bal.quantity_on_hand) : 0;
            const newQty = previousQty + entry.reqQty;
            this.db
              .prepare(
                `INSERT INTO local_stock_balances (variant_id, quantity_on_hand, negative_flag, updated_at_utc)
                 VALUES (?, ?, ?, ?)
                 ON CONFLICT(variant_id) DO UPDATE SET
                   quantity_on_hand = excluded.quantity_on_hand,
                   negative_flag = excluded.negative_flag,
                   updated_at_utc = excluded.updated_at_utc`,
              )
              .run(variantId, newQty, newQty < 0 ? 1 : 0, nowIso);
            const movId = generateUuidv7();
            this.db
              .prepare(
                `INSERT INTO local_stock_movements (
                  id, branch_id, variant_id, movement_type, quantity_delta, previous_qty, new_qty,
                  reference_type, reference_id, oversell_flag, reason, actor_id, occurred_at_utc, sync_status
                ) VALUES (?, ?, ?, 'RETURN_RESTOCK', ?, ?, ?, 'RETURN', ?, ?, ?, ?, ?, 'PENDING')`,
              )
              .run(
                movId,
                identity.branchId,
                variantId,
                entry.reqQty,
                previousQty,
                newQty,
                returnId,
                newQty < 0 ? 1 : 0,
                `Return ${creditNoteNumber}: ${reason}`,
                input.actorId,
                nowIso,
              );
            restockMovements.push({
              movement_id: movId,
              branch_id: identity.branchId,
              variant_id: variantId,
              movement_type: 'RETURN_RESTOCK',
              quantity_delta: entry.reqQty,
              reference_type: 'RETURN',
              reference_id: returnId,
              oversell_flag: newQty < 0,
              reason: `Return ${creditNoteNumber}: ${reason}`,
              actor_id: input.actorId,
              occurred_at_utc: nowIso,
            });
          }
        }
      });

      const allFullyReturned = saleItemRows.every(
        (orig) => (returnedQtyMap.get(String(orig.id)) ?? 0) >= Number(orig.quantity),
      );
      const nextSaleStatus = allFullyReturned ? 'RETURNED' : 'PARTIALLY_RETURNED';
      this.db.prepare('UPDATE local_sales SET status = ? WHERE id = ?').run(nextSaleStatus, input.saleId);

      this.enqueueOutboxInTx(
        'RETURN_CREATED',
        returnId,
        {
          return_id: returnId,
          sale_id: input.saleId,
          branch_id: identity.branchId,
          terminal_id: identity.terminalId,
          credit_note_number: creditNoteNumber,
          reason,
          actor_id: input.actorId,
          approved_by: input.approvedBy,
          net_minor: basket.netMinor,
          nhil_minor: basket.nhilMinor,
          getfund_minor: basket.getfundMinor,
          vat_minor: basket.vatMinor,
          total_refund_minor: basket.totalMinor,
          restock: input.restock,
          created_at_utc: nowIso,
          stock_movements: restockMovements,
          items: returnInputs.map((r, idx) => ({
            sale_item_id: String(r.orig.id),
            variant_id: String(r.orig.variant_id),
            quantity: r.reqQty,
            net_minor: basket.lines[idx]!.netMinor,
            nhil_minor: basket.lines[idx]!.nhilMinor,
            getfund_minor: basket.lines[idx]!.getfundMinor,
            vat_minor: basket.lines[idx]!.vatMinor,
            line_total_minor: basket.lines[idx]!.lineTotalMinor,
          })),
        },
        nowIso,
      );
      this.appendAuditLogInTx(
        input.approvedBy ?? input.actorId,
        'RETURN_CREATED',
        {
          returnId,
          saleId: input.saleId,
          creditNoteNumber,
          totalRefundMinor: basket.totalMinor,
          reason,
        },
        nowIso,
        false,
      );

      this.db.exec('COMMIT');
      return {
        id: returnId,
        saleId: input.saleId,
        branchId: identity.branchId,
        terminalId: identity.terminalId,
        creditNoteNumber,
        reason,
        actorId: input.actorId,
        approvedBy: input.approvedBy,
        netMinor: basket.netMinor,
        nhilMinor: basket.nhilMinor,
        getfundMinor: basket.getfundMinor,
        vatMinor: basket.vatMinor,
        totalRefundMinor: basket.totalMinor,
        restock: input.restock,
        fiscalStatus: 'PENDING',
        fiscalSdcId: null,
        fiscalQr: null,
        createdAtUtc: nowIso,
        syncStatus: 'PENDING',
      };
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
    const reason = input.reason.trim();
    if (!reason) {
      throw new RangeError('Reason is required for cash movements.');
    }
    if (!Number.isInteger(input.amountMinor) || input.amountMinor <= 0) {
      throw new RangeError('Cash movement amount must be a positive integer in minor units.');
    }
    const nowIso = new Date().toISOString();
    const id = generateUuidv7();

    this.db.exec('BEGIN IMMEDIATE');
    try {
      const shift = this.db
        .prepare(
          'SELECT opening_float_minor, cash_paid_in_minor, cash_paid_out_minor, cash_dropped_minor, closed_at FROM local_shifts WHERE id = ?',
        )
        .get(input.shiftId) as
        | {
            opening_float_minor: number;
            cash_paid_in_minor: number;
            cash_paid_out_minor: number;
            cash_dropped_minor: number;
            closed_at: string | null;
          }
        | undefined;
      if (!shift || shift.closed_at !== null) {
        throw new Error(`Cannot record cash movement: open shift ${input.shiftId} not found`);
      }

      if (input.movementType === 'PAID_OUT' || input.movementType === 'DROP') {
        const salesAgg = this.db
          .prepare(
            `SELECT COALESCE(SUM(p.amount_minor), 0) AS total_cash
             FROM local_sales s
             JOIN local_payments p ON p.sale_id = s.id
             WHERE s.shift_id = ? AND s.status != 'VOIDED' AND p.method = 'CASH'`,
          )
          .get(input.shiftId) as { total_cash: number };
        const availableCash =
          Number(shift.opening_float_minor) +
          Number(shift.cash_paid_in_minor) +
          Number(salesAgg.total_cash) -
          Number(shift.cash_paid_out_minor) -
          Number(shift.cash_dropped_minor);
        if (input.amountMinor > availableCash) {
          throw new RangeError(
            `Insufficient drawer cash: available GHS ${(availableCash / 100).toFixed(2)}, requested GHS ${(input.amountMinor / 100).toFixed(2)}`,
          );
        }
      }

      if (input.movementType === 'PAID_IN') {
        this.db
          .prepare('UPDATE local_shifts SET cash_paid_in_minor = cash_paid_in_minor + ? WHERE id = ?')
          .run(input.amountMinor, input.shiftId);
      } else if (input.movementType === 'PAID_OUT') {
        this.db
          .prepare('UPDATE local_shifts SET cash_paid_out_minor = cash_paid_out_minor + ? WHERE id = ?')
          .run(input.amountMinor, input.shiftId);
      } else {
        this.db
          .prepare('UPDATE local_shifts SET cash_dropped_minor = cash_dropped_minor + ? WHERE id = ?')
          .run(input.amountMinor, input.shiftId);
      }

      this.db
        .prepare(
          `INSERT INTO local_cash_movements (
            id, shift_id, movement_type, amount_minor, reason, actor_id, supervisor_id, occurred_at_utc, sync_status
          ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'PENDING')`,
        )
        .run(
          id,
          input.shiftId,
          input.movementType,
          input.amountMinor,
          reason,
          input.actorId,
          input.supervisorId ?? null,
          nowIso,
        );

      this.enqueueOutboxInTx(
        'CASH_MOVEMENT_RECORDED',
        id,
        {
          movement_id: id,
          shift_id: input.shiftId,
          movement_type: input.movementType,
          amount_minor: input.amountMinor,
          reason,
          actor_id: input.actorId,
          supervisor_id: input.supervisorId ?? null,
          occurred_at_utc: nowIso,
        },
        nowIso,
      );
      this.appendAuditLogInTx(
        input.actorId,
        `CASH_${input.movementType}`,
        {
          movementId: id,
          shiftId: input.shiftId,
          amountMinor: input.amountMinor,
          reason,
          ...(input.supervisorId ? { supervisorId: input.supervisorId } : {}),
        },
        nowIso,
        false,
      );

      this.db.exec('COMMIT');
      return {
        id,
        shiftId: input.shiftId,
        movementType: input.movementType,
        amountMinor: input.amountMinor,
        reason,
        actorId: input.actorId,
        supervisorId: input.supervisorId ?? null,
        occurredAtUtc: nowIso,
        syncStatus: 'PENDING',
      };
    } catch (err) {
      this.db.exec('ROLLBACK');
      throw err;
    }
  }

  enqueueOutboxInTx(
    eventType: SyncOutboxEventType | 'GRA_INVOICE' | 'GRA_CREDIT_NOTE',
    aggregateId: string,
    payload: Record<string, unknown>,
    nowIso: string = new Date().toISOString(),
    idempotencyKey?: string,
  ): string {
    const id = generateUuidv7();
    const idemKey = idempotencyKey ?? id;
    this.db
      .prepare(
        `INSERT INTO outbox_events (
          id, idempotency_key, event_type, event_schema_version, aggregate_id, payload, status, attempts, next_attempt_at, created_at
        ) VALUES (?, ?, ?, 1, ?, ?, 'PENDING', 0, ?, ?)`,
      )
      .run(id, idemKey, eventType, aggregateId, JSON.stringify(payload), nowIso, nowIso);
    return id;
  }

  recordOutboxAttempt(input: {
    outboxEventId: string;
    attemptNo: number;
    status: OutboxStatus;
    httpStatus?: number | null;
    errorCode?: string | null;
    errorMessage?: string | null;
    attemptedAtUtc?: string;
  }): void {
    this.db
      .prepare(
        `INSERT INTO outbox_attempts (
          id, outbox_event_id, attempt_no, status, http_status, error_code, error_message, attempted_at_utc
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)`,
      )
      .run(
        generateUuidv7(),
        input.outboxEventId,
        input.attemptNo,
        input.status,
        input.httpStatus ?? null,
        input.errorCode ?? null,
        input.errorMessage ?? null,
        input.attemptedAtUtc ?? new Date().toISOString(),
      );
  }

  listOutboxEvents(limit = 100): OutboxEventRecord[] {
    const rows = this.db
      .prepare('SELECT * FROM outbox_events ORDER BY created_at DESC LIMIT ?')
      .all(limit) as Array<Record<string, unknown>>;
    return rows.map((r) => ({
      id: String(r.id),
      idempotencyKey: String(r.idempotency_key),
      eventType: String(r.event_type),
      eventSchemaVersion: Number(r.event_schema_version ?? 1),
      aggregateId: String(r.aggregate_id),
      payload: String(r.payload),
      status: String(r.status) as OutboxStatus,
      attempts: Number(r.attempts),
      nextAttemptAt: String(r.next_attempt_at),
      lockedUntil: r.locked_until ? String(r.locked_until) : null,
      lastError: r.last_error ? String(r.last_error) : null,
      createdAt: String(r.created_at),
    }));
  }

  listOutboxAttempts(outboxEventId: string): OutboxAttemptRecord[] {
    const rows = this.db
      .prepare('SELECT * FROM outbox_attempts WHERE outbox_event_id = ? ORDER BY attempt_no ASC')
      .all(outboxEventId) as Array<Record<string, unknown>>;
    return rows.map((r) => ({
      id: String(r.id),
      outbox_event_id: String(r.outbox_event_id),
      attempt_no: Number(r.attempt_no),
      status: String(r.status) as OutboxStatus,
      http_status: r.http_status !== null && r.http_status !== undefined ? Number(r.http_status) : null,
      error_code: r.error_code ? String(r.error_code) : null,
      error_message: r.error_message ? String(r.error_message) : null,
      attempted_at_utc: String(r.attempted_at_utc),
    }));
  }

  retryQuarantinedOperation(operationId: string, actorId: string): boolean {
    const nowIso = new Date().toISOString();
    this.db.exec('BEGIN IMMEDIATE');
    try {
      const upd = this.db
        .prepare(
          `UPDATE outbox_events
           SET status = 'PENDING', next_attempt_at = ?, locked_until = NULL
           WHERE id = ? AND status = 'QUARANTINED'`,
        )
        .run(nowIso, operationId);
      const changed = Number(upd.changes ?? 0) > 0;
      if (changed) {
        this.appendAuditLogInTx(actorId, 'OUTBOX_MANUAL_RETRY_QUEUED', { operationId }, nowIso, false);
      }
      this.db.exec('COMMIT');
      return changed;
    } catch (err) {
      this.db.exec('ROLLBACK');
      throw err;
    }
  }

  retryAllQuarantined(actorId: string): number {
    const nowIso = new Date().toISOString();
    this.db.exec('BEGIN IMMEDIATE');
    try {
      const upd = this.db
        .prepare(
          `UPDATE outbox_events
           SET status = 'PENDING', next_attempt_at = ?, locked_until = NULL
           WHERE status = 'QUARANTINED'`,
        )
        .run(nowIso);
      const requeued = Number(upd.changes ?? 0);
      if (requeued > 0) {
        this.appendAuditLogInTx(actorId, 'OUTBOX_QUARANTINED_REQUEUED', { requeued }, nowIso, false);
      }
      this.db.exec('COMMIT');
      return requeued;
    } catch (err) {
      this.db.exec('ROLLBACK');
      throw err;
    }
  }

  markAggregateSynced(eventType: string, aggregateId: string, outboxEventId: string): void {
    this.db.exec('BEGIN IMMEDIATE');
    try {
      this.db
        .prepare("UPDATE outbox_events SET status = 'COMPLETED', locked_until = NULL, last_error = NULL WHERE id = ?")
        .run(outboxEventId);
      if (eventType === 'SALE_COMPLETED') {
        this.db.prepare("UPDATE local_sales SET sync_status = 'SYNCED' WHERE id = ?").run(aggregateId);
        this.db
          .prepare("UPDATE local_stock_movements SET sync_status = 'SYNCED' WHERE reference_type = 'SALE' AND reference_id = ?")
          .run(aggregateId);
      } else if (eventType === 'SHIFT_OPENED' || eventType === 'SHIFT_CLOSED') {
        this.db.prepare("UPDATE local_shifts SET sync_status = 'SYNCED' WHERE id = ?").run(aggregateId);
      } else if (eventType === 'CASH_MOVEMENT_RECORDED') {
        this.db.prepare("UPDATE local_cash_movements SET sync_status = 'SYNCED' WHERE id = ?").run(aggregateId);
      } else if (eventType === 'STOCK_MOVEMENT_RECORDED') {
        this.db.prepare("UPDATE local_stock_movements SET sync_status = 'SYNCED' WHERE id = ?").run(aggregateId);
      } else if (eventType === 'SALE_VOIDED') {
        this.db.prepare("UPDATE local_voids SET sync_status = 'SYNCED' WHERE sale_id = ?").run(aggregateId);
      } else if (eventType === 'RETURN_CREATED') {
        this.db.prepare("UPDATE local_returns SET sync_status = 'SYNCED' WHERE id = ?").run(aggregateId);
      } else if (eventType === 'AUDIT_EVENT_RECORDED') {
        this.db.prepare("UPDATE local_audit_logs SET sync_status = 'SYNCED' WHERE id = ?").run(aggregateId);
      }
      this.db.exec('COMMIT');
    } catch (err) {
      this.db.exec('ROLLBACK');
      throw err;
    }
  }

  getPendingOutboxCount(): number {
    const row = this.db
      .prepare("SELECT COUNT(*) AS cnt FROM outbox_events WHERE status IN ('PENDING', 'FAILED', 'PROCESSING')")
      .get() as { cnt: number };
    return Number(row?.cnt ?? 0);
  }

  getOutboxDiagnostics(): {
    pendingCount: number;
    failedCount: number;
    quarantinedCount: number;
    completedCount: number;
    oldestPendingAt: string | null;
    unresolvedFiscalCount: number;
  } {
    const row = this.db
      .prepare(
        `SELECT
           SUM(CASE WHEN status IN ('PENDING', 'PROCESSING') THEN 1 ELSE 0 END) AS pending_cnt,
           SUM(CASE WHEN status = 'FAILED' THEN 1 ELSE 0 END) AS failed_cnt,
           SUM(CASE WHEN status = 'QUARANTINED' THEN 1 ELSE 0 END) AS quarantined_cnt,
           SUM(CASE WHEN status = 'COMPLETED' THEN 1 ELSE 0 END) AS completed_cnt,
           MIN(CASE WHEN status IN ('PENDING', 'FAILED') THEN created_at ELSE NULL END) AS oldest_pending
         FROM outbox_events`,
      )
      .get() as Record<string, unknown>;
    const unresolvedFiscal = this.db
      .prepare(
        `SELECT COUNT(*) AS cnt FROM fiscal_submissions
         WHERE status IN ('UNKNOWN', 'FAILED', 'REQUIRES_RECONCILIATION')`,
      )
      .get() as { cnt: number };
    return {
      pendingCount: Number(row.pending_cnt ?? 0),
      failedCount: Number(row.failed_cnt ?? 0),
      quarantinedCount: Number(row.quarantined_cnt ?? 0),
      completedCount: Number(row.completed_cnt ?? 0),
      oldestPendingAt: row.oldest_pending ? String(row.oldest_pending) : null,
      unresolvedFiscalCount: Number(unresolvedFiscal?.cnt ?? 0),
    };
  }

  listSales(): EsisamaLocalSaleRecord[] {
    const rows = this.db
      .prepare('SELECT * FROM local_sales ORDER BY receipt_seq ASC')
      .all() as Array<Record<string, unknown>>;
    return rows.map((r) => ({
      id: String(r.id),
      tenantId: String(r.tenant_id),
      branchId: String(r.branch_id),
      registerId: String(r.register_id),
      terminalId: String(r.terminal_id),
      shiftId: String(r.shift_id),
      cashierId: String(r.cashier_id),
      receiptSeq: Number(r.receipt_seq),
      receiptNumber: String(r.receipt_number),
      prevHash: String(r.prev_hash),
      rowHash: String(r.row_hash),
      status: String(r.status) as EsisamaLocalSaleRecord['status'],
      currency: String(r.currency),
      taxConfigurationId: String(r.tax_configuration_id),
      pricesIncludeTax: Number(r.prices_include_tax) === 1,
      subtotalMinor: Number(r.subtotal_minor),
      discountMinor: Number(r.discount_minor),
      netMinor: Number(r.net_minor),
      nhilMinor: Number(r.nhil_minor),
      getfundMinor: Number(r.getfund_minor),
      vatMinor: Number(r.vat_minor),
      totalMinor: Number(r.total_minor),
      oversellWarning: Number(r.oversell_warning) === 1,
      buyerName: r.buyer_name ? String(r.buyer_name) : null,
      buyerTin: r.buyer_tin ? String(r.buyer_tin) : null,
      fiscalStatus: String(r.fiscal_status) as FiscalStatus,
      fiscalSdcId: r.fiscal_sdc_id ? String(r.fiscal_sdc_id) : null,
      fiscalQr: r.fiscal_qr ? String(r.fiscal_qr) : null,
      isSimulation: Number(r.is_simulation ?? 0) === 1,
      syncStatus: String(r.sync_status) as SyncStatus,
      createdAt: String(r.created_at),
    }));
  }

  listReturns(): LocalReturnRecord[] {
    const rows = this.db
      .prepare('SELECT * FROM local_returns ORDER BY created_at_utc DESC')
      .all() as Array<Record<string, unknown>>;
    return rows.map((r) => ({
      id: String(r.id),
      saleId: String(r.sale_id),
      branchId: String(r.branch_id),
      terminalId: String(r.terminal_id),
      creditNoteNumber: String(r.credit_note_number),
      reason: String(r.reason),
      actorId: String(r.actor_id),
      approvedBy: r.approved_by ? String(r.approved_by) : null,
      netMinor: Number(r.net_minor),
      nhilMinor: Number(r.nhil_minor),
      getfundMinor: Number(r.getfund_minor),
      vatMinor: Number(r.vat_minor),
      totalRefundMinor: Number(r.total_refund_minor),
      restock: Number(r.restock) === 1,
      fiscalStatus: String(r.fiscal_status) as FiscalStatus,
      fiscalSdcId: r.fiscal_sdc_id ? String(r.fiscal_sdc_id) : null,
      fiscalQr: r.fiscal_qr ? String(r.fiscal_qr) : null,
      createdAtUtc: String(r.created_at_utc),
      syncStatus: String(r.sync_status) as SyncStatus,
    }));
  }

  upsertProducts(products: EsisamaProductVariantDto[]): void {
    if (products.length === 0) return;

    // Preserve un-synced local stock movements when applying downstream cloud balance snapshots.
    const pendingDeltaByVariant = new Map<string, number>();
    const pendingMoves = this.db
      .prepare("SELECT variant_id, SUM(quantity_delta) AS net_delta FROM local_stock_movements WHERE sync_status != 'SYNCED' GROUP BY variant_id")
      .all() as Array<{ variant_id: string; net_delta: number }>;
    for (const m of pendingMoves) {
      pendingDeltaByVariant.set(m.variant_id, Number(m.net_delta ?? 0));
    }

    const upsertProd = this.db.prepare(
      `INSERT INTO local_products (
        variant_id, product_id, sku, barcode, name, category, image_url,
        unit_price_minor, tax_class, track_inventory, status, version, updated_at_utc
      ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
      ON CONFLICT(variant_id) DO UPDATE SET
        product_id = excluded.product_id,
        sku = excluded.sku,
        barcode = excluded.barcode,
        name = excluded.name,
        category = excluded.category,
        image_url = excluded.image_url,
        unit_price_minor = excluded.unit_price_minor,
        tax_class = excluded.tax_class,
        track_inventory = excluded.track_inventory,
        status = excluded.status,
        version = excluded.version,
        updated_at_utc = excluded.updated_at_utc
      WHERE excluded.version >= local_products.version`,
    );

    const deleteBarcodes = this.db.prepare('DELETE FROM local_product_barcodes WHERE variant_id = ?');
    const insertBarcode = this.db.prepare(
      `INSERT INTO local_product_barcodes (id, variant_id, barcode, is_primary)
       VALUES (?, ?, ?, ?)
       ON CONFLICT(barcode) DO UPDATE SET variant_id = excluded.variant_id, is_primary = excluded.is_primary`,
    );
    const upsertBal = this.db.prepare(
      `INSERT INTO local_stock_balances (variant_id, quantity_on_hand, negative_flag, updated_at_utc)
       VALUES (?, ?, ?, ?)
       ON CONFLICT(variant_id) DO UPDATE SET
         quantity_on_hand = excluded.quantity_on_hand,
         negative_flag = excluded.negative_flag,
         updated_at_utc = excluded.updated_at_utc`,
    );

    this.db.exec('BEGIN IMMEDIATE');
    try {
      for (const p of products) {
        const primaryBarcode = p.barcodes[0] ?? '';
        upsertProd.run(
          p.variant_id,
          p.product_id,
          p.sku,
          primaryBarcode,
          p.name,
          p.category ?? '',
          p.image_url ?? null,
          p.unit_price_minor,
          p.tax_class,
          p.track_inventory ? 1 : 0,
          p.status,
          p.version,
          p.updated_at_utc,
        );
        deleteBarcodes.run(p.variant_id);
        p.barcodes.forEach((bc, idx) => {
          const clean = bc.trim();
          if (clean) {
            insertBarcode.run(generateUuidv7(), p.variant_id, clean, idx === 0 ? 1 : 0);
          }
        });
        if (p.track_inventory && p.quantity_on_hand !== null && p.quantity_on_hand !== undefined) {
          const remoteQty = Number(p.quantity_on_hand);
          if (Number.isFinite(remoteQty)) {
            const localDelta = pendingDeltaByVariant.get(p.variant_id) ?? 0;
            const projected = remoteQty + localDelta;
            const negFlag = projected < 0 ? 1 : 0;
            upsertBal.run(p.variant_id, projected, negFlag, p.updated_at_utc);
            if (projected < 0) {
              this.appendAuditLogInTx(
                'system',
                'STOCK_RECONCILIATION_CONFLICT',
                { variantId: p.variant_id, remoteStock: remoteQty, localDelta, projected },
                p.updated_at_utc,
                false,
              );
            }
          }
        }
      }
      this.db.exec('COMMIT');
    } catch (err) {
      this.db.exec('ROLLBACK');
      throw err;
    }
  }

  findProductByBarcode(barcode: string): LocalProductRecord | null {
    const clean = barcode.trim();
    if (!clean) return null;
    const row = this.db
      .prepare(
        `SELECT p.*, b.quantity_on_hand, b.negative_flag
         FROM local_products p
         LEFT JOIN local_stock_balances b ON b.variant_id = p.variant_id
         LEFT JOIN local_product_barcodes pb ON pb.variant_id = p.variant_id
         WHERE p.status = 'active' AND (pb.barcode = ? OR p.barcode = ? OR p.sku = ?)
         LIMIT 1`,
      )
      .get(clean, clean, clean) as Record<string, unknown> | undefined;
    return row ? this.mapProductRow(row) : null;
  }

  getProductByVariantId(variantId: string): LocalProductRecord | null {
    const row = this.db
      .prepare(
        `SELECT p.*, b.quantity_on_hand, b.negative_flag
         FROM local_products p
         LEFT JOIN local_stock_balances b ON b.variant_id = p.variant_id
         WHERE p.variant_id = ?`,
      )
      .get(variantId) as Record<string, unknown> | undefined;
    return row ? this.mapProductRow(row) : null;
  }

  searchProducts(query: string, limit = 50, offset = 0): LocalProductRecord[] {
    const pattern = `%${query}%`;
    const rows = this.db
      .prepare(
        `SELECT DISTINCT p.*, b.quantity_on_hand, b.negative_flag
         FROM local_products p
         LEFT JOIN local_stock_balances b ON b.variant_id = p.variant_id
         LEFT JOIN local_product_barcodes pb ON pb.variant_id = p.variant_id
         WHERE p.status = 'active'
           AND (p.name LIKE ? OR p.sku LIKE ? OR p.barcode LIKE ? OR pb.barcode LIKE ?)
         ORDER BY p.name ASC
         LIMIT ? OFFSET ?`,
      )
      .all(pattern, pattern, pattern, pattern, limit, offset) as Array<Record<string, unknown>>;
    return rows.map((r) => this.mapProductRow(r));
  }

  countProducts(query: string): number {
    const pattern = `%${query}%`;
    const row = this.db
      .prepare(
        `SELECT COUNT(DISTINCT p.variant_id) AS cnt
         FROM local_products p
         LEFT JOIN local_product_barcodes pb ON pb.variant_id = p.variant_id
         WHERE p.status = 'active'
           AND (p.name LIKE ? OR p.sku LIKE ? OR p.barcode LIKE ? OR pb.barcode LIKE ?)`,
      )
      .get(pattern, pattern, pattern, pattern) as { cnt: number };
    return Number(row?.cnt ?? 0);
  }

  listNegativeStockAlerts(): LocalProductRecord[] {
    const rows = this.db
      .prepare(
        `SELECT p.*, b.quantity_on_hand, b.negative_flag
         FROM local_products p
         JOIN local_stock_balances b ON b.variant_id = p.variant_id
         WHERE p.track_inventory = 1 AND (b.negative_flag = 1 OR b.quantity_on_hand < 0)
         ORDER BY b.quantity_on_hand ASC`,
      )
      .all() as Array<Record<string, unknown>>;
    return rows.map((r) => this.mapProductRow(r));
  }

  adjustStock(input: {
    variantId: string;
    movementType: StockMovementType;
    deltaQty: number;
    reason: string;
    actorId: string;
  }): LocalStockMovementRecord {
    const reason = input.reason.trim();
    if (!reason) {
      throw new RangeError('Reason is required for stock adjustments.');
    }
    if (!Number.isInteger(input.deltaQty) || input.deltaQty === 0) {
      throw new RangeError('Quantity must be a non-zero whole number.');
    }
    const signedDelta =
      input.movementType === 'DAMAGED' || input.movementType === 'EXPIRED' || input.movementType === 'TRANSFER_OUT'
        ? -Math.abs(input.deltaQty)
        : input.movementType === 'RESTOCK' || input.movementType === 'TRANSFER_IN'
          ? Math.abs(input.deltaQty)
          : input.deltaQty;

    const identity = this.getTerminalIdentity();
    const nowIso = new Date().toISOString();

    this.db.exec('BEGIN IMMEDIATE');
    try {
      const prod = this.db
        .prepare('SELECT name, sku, track_inventory FROM local_products WHERE variant_id = ?')
        .get(input.variantId) as { name: string; sku: string; track_inventory: number } | undefined;
      if (!prod) {
        throw new Error(`Product variant ${input.variantId} not found.`);
      }
      if (prod.track_inventory !== 1) {
        throw new RangeError(`Stock tracking is not enabled for "${prod.name}".`);
      }

      const bal = this.db
        .prepare('SELECT quantity_on_hand FROM local_stock_balances WHERE variant_id = ?')
        .get(input.variantId) as { quantity_on_hand: number } | undefined;
      const previousQty = bal ? Number(bal.quantity_on_hand) : 0;
      const newQty = previousQty + signedDelta;
      const oversellFlag = newQty < 0;

      this.db
        .prepare(
          `INSERT INTO local_stock_balances (variant_id, quantity_on_hand, negative_flag, updated_at_utc)
           VALUES (?, ?, ?, ?)
           ON CONFLICT(variant_id) DO UPDATE SET
             quantity_on_hand = excluded.quantity_on_hand,
             negative_flag = excluded.negative_flag,
             updated_at_utc = excluded.updated_at_utc`,
        )
        .run(input.variantId, newQty, oversellFlag ? 1 : 0, nowIso);

      const id = generateUuidv7();
      this.db
        .prepare(
          `INSERT INTO local_stock_movements (
            id, branch_id, variant_id, movement_type, quantity_delta, previous_qty, new_qty,
            reference_type, reference_id, oversell_flag, reason, actor_id, occurred_at_utc, sync_status
          ) VALUES (?, ?, ?, ?, ?, ?, ?, 'ADJUSTMENT', ?, ?, ?, ?, ?, 'PENDING')`,
        )
        .run(
          id,
          identity.branchId,
          input.variantId,
          input.movementType,
          signedDelta,
          previousQty,
          newQty,
          id,
          oversellFlag ? 1 : 0,
          reason,
          input.actorId,
          nowIso,
        );

      this.enqueueOutboxInTx(
        'STOCK_MOVEMENT_RECORDED',
        id,
        {
          movement_id: id,
          branch_id: identity.branchId,
          variant_id: input.variantId,
          movement_type: input.movementType,
          quantity_delta: signedDelta,
          reference_type: 'ADJUSTMENT',
          reference_id: id,
          oversell_flag: oversellFlag,
          reason,
          actor_id: input.actorId,
          occurred_at_utc: nowIso,
        },
        nowIso,
      );

      this.appendAuditLogInTx(
        input.actorId,
        'STOCK_ADJUSTED',
        {
          movementId: id,
          variantId: input.variantId,
          movementType: input.movementType,
          deltaQty: signedDelta,
          previousQty,
          newQty,
          reason,
        },
        nowIso,
        false,
      );

      this.db.exec('COMMIT');
      return {
        id,
        branchId: identity.branchId,
        variantId: input.variantId,
        productName: prod.name,
        sku: prod.sku,
        movementType: input.movementType,
        quantityDelta: signedDelta,
        previousQty,
        newQty,
        referenceType: 'ADJUSTMENT',
        referenceId: id,
        oversellFlag,
        reason,
        actorId: input.actorId,
        occurredAtUtc: nowIso,
        syncStatus: 'PENDING',
      };
    } catch (err) {
      this.db.exec('ROLLBACK');
      throw err;
    }
  }

  listStockMovements(limit = 200): LocalStockMovementRecord[] {
    const rows = this.db
      .prepare(
        `SELECT m.*, p.name AS product_name, p.sku AS product_sku
         FROM local_stock_movements m
         LEFT JOIN local_products p ON p.variant_id = m.variant_id
         ORDER BY m.occurred_at_utc DESC
         LIMIT ?`,
      )
      .all(limit) as Array<Record<string, unknown>>;
    return rows.map((r) => ({
      id: String(r.id),
      branchId: String(r.branch_id),
      variantId: String(r.variant_id),
      productName: r.product_name ? String(r.product_name) : undefined,
      sku: r.product_sku ? String(r.product_sku) : undefined,
      movementType: String(r.movement_type) as StockMovementType,
      quantityDelta: Number(r.quantity_delta),
      previousQty: Number(r.previous_qty),
      newQty: Number(r.new_qty),
      referenceType: String(r.reference_type),
      referenceId: String(r.reference_id),
      oversellFlag: Number(r.oversell_flag) === 1,
      reason: String(r.reason),
      actorId: String(r.actor_id),
      occurredAtUtc: String(r.occurred_at_utc),
      syncStatus: String(r.sync_status) as SyncStatus,
    }));
  }

  upsertCashiers(
    cashiers: Array<
      SyncCashierCredentialDto & {
        surname?: string;
        othernames?: string;
        phone?: string;
        expires_at_utc?: string;
      }
    >,
    cachedAtIso: string,
    defaultExpiresAtIso: string = new Date(Date.parse(cachedAtIso) + 168 * 3600 * 1000).toISOString(),
  ): string[] {
    const revokedIds: string[] = [];
    const stmt = this.db.prepare(
      `INSERT INTO cached_cashiers (
        id, name, surname, othernames, phone, offline_verifier, salt, pin_version,
        role, status, failed_attempts, locked_until, cached_at, expires_at
      ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, NULL, ?, ?)
      ON CONFLICT(id) DO UPDATE SET
        name = excluded.name,
        surname = excluded.surname,
        othernames = excluded.othernames,
        phone = excluded.phone,
        offline_verifier = excluded.offline_verifier,
        salt = excluded.salt,
        pin_version = excluded.pin_version,
        role = excluded.role,
        status = excluded.status,
        cached_at = excluded.cached_at,
        expires_at = excluded.expires_at`,
    );

    this.db.exec('BEGIN IMMEDIATE');
    try {
      for (const c of cashiers) {
        const displayName = c.name || `${c.othernames ?? ''} ${c.surname ?? ''}`.trim();
        stmt.run(
          c.user_id,
          displayName,
          c.surname ?? '',
          c.othernames ?? '',
          c.phone ?? '',
          c.offline_verifier,
          c.salt,
          c.pin_version ?? 1,
          c.role,
          c.status,
          cachedAtIso,
          c.expires_at_utc ?? defaultExpiresAtIso,
        );
        if (c.status === 'revoked') {
          revokedIds.push(c.user_id);
        }
      }
      this.db.exec('COMMIT');
      return revokedIds;
    } catch (err) {
      this.db.exec('ROLLBACK');
      throw err;
    }
  }

  revokeCashiers(userIds: string[], actorId = 'system'): string[] {
    if (userIds.length === 0) return [];
    const newlyRevoked: string[] = [];
    const stmt = this.db.prepare(
      "UPDATE cached_cashiers SET status = 'revoked', failed_attempts = 0, locked_until = NULL WHERE id = ? AND status != 'revoked'",
    );
    const nowIso = new Date().toISOString();
    this.db.exec('BEGIN IMMEDIATE');
    try {
      for (const uid of userIds) {
        const res = stmt.run(uid);
        if (Number(res.changes ?? 0) > 0) {
          newlyRevoked.push(uid);
          this.appendAuditLogInTx(actorId, 'CASHIER_REVOKED_ON_SYNC', { userId: uid }, nowIso, false);
        }
      }
      this.db.exec('COMMIT');
      return newlyRevoked;
    } catch (err) {
      this.db.exec('ROLLBACK');
      throw err;
    }
  }

  listCashiers(): LocalCashierRecord[] {
    const rows = this.db
      .prepare('SELECT * FROM cached_cashiers ORDER BY name ASC')
      .all() as Array<Record<string, unknown>>;
    return rows.map((r) => ({
      id: String(r.id),
      name: String(r.name),
      surname: String(r.surname ?? ''),
      othernames: String(r.othernames ?? ''),
      phone: String(r.phone ?? ''),
      role: String(r.role) as LocalCashierRecord['role'],
      status: String(r.status) as 'active' | 'revoked',
      offlineVerifier: String(r.offline_verifier),
      salt: String(r.salt),
      pinVersion: Number(r.pin_version ?? 1),
      failedAttempts: Number(r.failed_attempts ?? 0),
      lockedUntil: r.locked_until ? String(r.locked_until) : null,
      cachedAt: String(r.cached_at),
      expiresAt: String(r.expires_at),
    }));
  }

  getSyncCursor(streamName: string): string | null {
    const row = this.db
      .prepare('SELECT last_cursor FROM sync_cursors WHERE stream_name = ?')
      .get(streamName) as { last_cursor: string } | undefined;
    return row ? row.last_cursor : null;
  }

  getLastSyncAt(streamName: string): string | null {
    const row = this.db
      .prepare('SELECT last_success_at FROM sync_cursors WHERE stream_name = ?')
      .get(streamName) as { last_success_at: string } | undefined;
    return row ? row.last_success_at : null;
  }

  setSyncCursor(streamName: string, cursor: string, successAtIso: string): void {
    this.db
      .prepare(
        `INSERT INTO sync_cursors (stream_name, last_cursor, last_success_at)
         VALUES (?, ?, ?)
         ON CONFLICT(stream_name) DO UPDATE SET
           last_cursor = excluded.last_cursor,
           last_success_at = excluded.last_success_at`,
      )
      .run(streamName, cursor, successAtIso);
  }

  getSetting(key: string): string | null {
    const row = this.db
      .prepare('SELECT value FROM local_settings WHERE key = ?')
      .get(key) as { value: string } | undefined;
    return row ? row.value : null;
  }

  setSetting(key: string, value: string): void {
    this.db
      .prepare(
        `INSERT INTO local_settings (key, value) VALUES (?, ?)
         ON CONFLICT(key) DO UPDATE SET value = excluded.value`,
      )
      .run(key, value);
  }

  appendAuditLog(actorId: string, action: string, payload: unknown, enqueueSync = false): string {
    const id = generateUuidv7();
    const createdAt = new Date().toISOString();
    this.db
      .prepare(
        `INSERT INTO local_audit_logs (id, actor_id, action, payload, created_at, sync_status)
         VALUES (?, ?, ?, ?, ?, 'PENDING')`,
      )
      .run(id, actorId, action, payload === undefined ? null : JSON.stringify(payload), createdAt);
    if (enqueueSync) {
      this.enqueueOutboxInTx(
        'AUDIT_EVENT_RECORDED',
        id,
        {
          audit_event_id: id,
          actor_user_id: actorId,
          action,
          metadata_json: payload ?? null,
          occurred_at_utc: createdAt,
        },
        createdAt,
      );
    }
    return id;
  }

  private appendAuditLogInTx(
    actorId: string,
    action: string,
    payload: unknown,
    createdAt: string,
    enqueueSync: boolean,
  ): string {
    const id = generateUuidv7();
    this.db
      .prepare(
        `INSERT INTO local_audit_logs (id, actor_id, action, payload, created_at, sync_status)
         VALUES (?, ?, ?, ?, ?, 'PENDING')`,
      )
      .run(id, actorId, action, payload === undefined ? null : JSON.stringify(payload), createdAt);
    if (enqueueSync) {
      this.enqueueOutboxInTx(
        'AUDIT_EVENT_RECORDED',
        id,
        {
          audit_event_id: id,
          actor_user_id: actorId,
          action,
          metadata_json: payload ?? null,
          occurred_at_utc: createdAt,
        },
        createdAt,
      );
    }
    return id;
  }

  private mapProductRow(r: Record<string, unknown>): LocalProductRecord {
    const variantId = String(r.variant_id);
    const barcodeRows = this.db
      .prepare('SELECT barcode FROM local_product_barcodes WHERE variant_id = ? ORDER BY is_primary DESC, barcode ASC')
      .all(variantId) as Array<{ barcode: string }>;
    const barcodes = barcodeRows.map((b) => String(b.barcode));
    if (barcodes.length === 0 && r.barcode) {
      barcodes.push(String(r.barcode));
    }
    return {
      productId: String(r.product_id),
      variantId,
      sku: String(r.sku ?? ''),
      barcode: barcodes[0] ?? String(r.barcode ?? ''),
      barcodes,
      name: String(r.name),
      category: String(r.category ?? ''),
      imageUrl: r.image_url ? String(r.image_url) : null,
      unitPriceMinor: Number(r.unit_price_minor),
      taxClass: String(r.tax_class) as TaxClass,
      trackInventory: Number(r.track_inventory) === 1,
      quantityOnHand:
        r.quantity_on_hand !== null && r.quantity_on_hand !== undefined ? Number(r.quantity_on_hand) : null,
      negativeFlag: Number(r.negative_flag ?? 0) === 1,
      status: String(r.status) as LocalProductRecord['status'],
      version: Number(r.version ?? 1),
      updatedAtUtc: String(r.updated_at_utc),
    };
  }
}
