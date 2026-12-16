import type {
  CashierRole,
  FiscalStatus,
  MomoPaymentStatus,
  OutboxStatus,
  PaymentMethod,
  PaymentProviderId,
  StockMovementType,
  SyncStatus,
  TaxClass,
  TenantRole,
} from '@esisama/shared-types';

export interface TerminalIdentity {
  tenantId: string;
  branchId: string;
  branchCode: string;
  registerId: string;
  terminalId: string;
  terminalCode: string;
  registeredAtUtc: string;
}

export interface LocalProductRecord {
  productId: string;
  variantId: string;
  sku: string;
  barcode: string;
  barcodes: string[];
  name: string;
  category: string;
  imageUrl: string | null;
  unitPriceMinor: number;
  taxClass: TaxClass;
  trackInventory: boolean;
  quantityOnHand: number | null;
  negativeFlag: boolean;
  status: 'active' | 'draft' | 'archived';
  version: number;
  updatedAtUtc: string;
}

export interface LocalTaxConfigRecord {
  id: string;
  jurisdiction: string;
  code: string;
  name: string;
  vatRateBps: number;
  nhilRateBps: number;
  getfundRateBps: number;
  effectiveFromUtc: string;
  effectiveToUtc: string | null;
  isActive: boolean;
}

export interface LocalCashierRecord {
  id: string;
  name: string;
  surname: string;
  othernames: string;
  phone: string;
  role: TenantRole | CashierRole;
  status: 'active' | 'revoked';
  offlineVerifier: string;
  salt: string;
  pinVersion: number;
  failedAttempts: number;
  lockedUntil: string | null;
  cachedAt: string;
  expiresAt: string;
}

export interface LocalShiftRecord {
  id: string;
  tenantId: string;
  branchId: string;
  registerId: string;
  terminalId: string;
  cashierId: string;
  openingFloatMinor: number;
  cashPaidInMinor: number;
  cashPaidOutMinor: number;
  cashDroppedMinor: number;
  expectedCashMinor: number | null;
  closingCashMinor: number | null;
  varianceMinor: number | null;
  openedAt: string;
  closedAt: string | null;
  syncStatus: SyncStatus;
}

export type CashMovementType = 'PAID_IN' | 'PAID_OUT' | 'DROP';

export interface LocalCashMovementRecord {
  id: string;
  shiftId: string;
  movementType: CashMovementType;
  amountMinor: number;
  reason: string;
  actorId: string;
  actorName?: string;
  supervisorId: string | null;
  occurredAtUtc: string;
  syncStatus: SyncStatus;
}

export type SaleStatus = 'COMPLETED' | 'VOIDED' | 'PARTIALLY_RETURNED' | 'RETURNED';

export interface EsisamaLocalSaleRecord {
  id: string;
  tenantId: string;
  branchId: string;
  registerId: string;
  terminalId: string;
  shiftId: string;
  cashierId: string;
  receiptSeq: number;
  receiptNumber: string;
  prevHash: string;
  rowHash: string;
  status: SaleStatus;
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
  oversellWarning: boolean;
  buyerName: string | null;
  buyerTin: string | null;
  fiscalStatus: FiscalStatus;
  fiscalSdcId: string | null;
  fiscalQr: string | null;
  isSimulation: boolean;
  syncStatus: SyncStatus;
  createdAt: string;
}

export interface EsisamaLocalSaleItemRecord {
  id: string;
  saleId: string;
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
}

export interface EsisamaLocalPaymentRecord {
  id: string;
  saleId: string;
  method: PaymentMethod;
  provider: PaymentProviderId | string | null;
  providerRef: string | null;
  status: MomoPaymentStatus;
  amountMinor: number;
  receivedMinor: number;
  changeMinor: number;
  phoneMasked: string | null;
  goodsReleasedOverride: boolean;
  overrideBy: string | null;
  overrideReason: string | null;
  idempotencyKey: string;
  initiatedAtUtc: string;
  confirmedAtUtc: string | null;
}

export interface LocalStockMovementRecord {
  id: string;
  branchId: string;
  variantId: string;
  productName?: string;
  sku?: string;
  movementType: StockMovementType;
  quantityDelta: number;
  previousQty: number;
  newQty: number;
  referenceType: string;
  referenceId: string;
  oversellFlag: boolean;
  reason: string;
  actorId: string;
  occurredAtUtc: string;
  syncStatus: SyncStatus;
}

export interface LocalReturnRecord {
  id: string;
  saleId: string;
  branchId: string;
  terminalId: string;
  creditNoteNumber: string;
  reason: string;
  actorId: string;
  approvedBy: string | null;
  netMinor: number;
  nhilMinor: number;
  getfundMinor: number;
  vatMinor: number;
  totalRefundMinor: number;
  restock: boolean;
  fiscalStatus: FiscalStatus;
  fiscalSdcId: string | null;
  fiscalQr: string | null;
  createdAtUtc: string;
  syncStatus: SyncStatus;
}

export interface LocalVoidRecord {
  id: string;
  saleId: string;
  reason: string;
  actorId: string;
  approvedBy: string;
  createdAtUtc: string;
  syncStatus: SyncStatus;
}

export interface OutboxEventRecord {
  id: string;
  idempotencyKey: string;
  eventType: string;
  eventSchemaVersion: number;
  aggregateId: string;
  payload: string;
  status: OutboxStatus;
  attempts: number;
  nextAttemptAt: string;
  lockedUntil: string | null;
  lastError: string | null;
  createdAt: string;
}

export interface OutboxAttemptRow {
  id: string;
  outboxEventId: string;
  attemptNo: number;
  status: OutboxStatus;
  httpStatus: number | null;
  errorCode: string | null;
  errorMessage: string | null;
  attemptedAtUtc: string;
}
