import type {
  CashierRole,
  ConflictType,
  FiscalStatus,
  MomoPaymentStatus,
  OutboxStatus,
  PaymentMethod,
  PaymentProviderId,
  StockMovementType,
  SubscriptionStatus,
  SyncStatus,
  TaxClass,
  TenantRole,
} from '@esisama/shared-types';

// ---------------------------------------------------------------------------
// Esisama /api/v1 Canonical Contracts
// ---------------------------------------------------------------------------

export interface ApiSuccessEnvelope<T> {
  ok: true;
  data: T;
  meta: {
    request_id: string;
    server_time_utc: string;
  };
}

export interface ApiErrorEnvelope {
  ok: false;
  error: {
    code: string;
    message: string;
    details?: Record<string, unknown>;
    request_id: string;
  };
}

export interface CursorPaginationMeta {
  cursor: string | null;
  next_cursor: string | null;
  has_more: boolean;
  limit: number;
}

export interface TaxConfigurationDto {
  id: string;
  jurisdiction: string;
  code: string;
  name: string;
  vat_rate_bps: number;
  nhil_rate_bps: number;
  getfund_rate_bps: number;
  effective_from_utc: string;
  effective_to_utc: string | null;
}

export interface EntitlementLimits {
  max_branches: number;
  max_terminals: number;
  max_users: number;
}

export interface EntitlementFeatures {
  gra_evat_enabled: boolean;
  momo_enabled: boolean;
  woocommerce_sync: boolean;
  [key: string]: boolean;
}

export interface EntitlementPayload {
  tenant_id: string;
  terminal_id: string;
  subscription_status: SubscriptionStatus;
  plan_code: string;
  limits: EntitlementLimits;
  features: EntitlementFeatures;
  monotonic_seq: number;
  issued_at_utc: string;
  grace_expires_at_utc: string;
  revoked_user_ids: string[];
}

export interface EntitlementSnapshotEnvelope {
  schema_version: 1;
  key_id: string;
  payload: EntitlementPayload;
  signature_b64: string;
}

export interface EsisamaProductVariantDto {
  product_id: string;
  variant_id: string;
  sku: string;
  barcodes: string[];
  name: string;
  category?: string;
  image_url?: string | null;
  unit_price_minor: number;
  tax_class: TaxClass;
  track_inventory: boolean;
  quantity_on_hand: number | null;
  status: 'active' | 'draft' | 'archived';
  version: number;
  updated_at_utc: string;
}

export interface EsisamaSaleItemPayload {
  sale_item_id: string;
  line_index: number;
  product_id: string;
  variant_id: string;
  sku_snapshot: string;
  name_snapshot: string;
  tax_class: TaxClass;
  quantity: number;
  unit_price_minor: number;
  subtotal_minor: number;
  line_discount_minor: number;
  apportioned_order_discount_minor: number;
  net_minor: number;
  nhil_minor: number;
  getfund_minor: number;
  vat_minor: number;
  line_total_minor: number;
}

export interface EsisamaPaymentPayload {
  payment_id: string;
  method: PaymentMethod;
  provider?: PaymentProviderId | null;
  provider_ref?: string | null;
  status: MomoPaymentStatus;
  amount_minor: number;
  received_minor: number;
  change_minor: number;
  phone_masked?: string | null;
  goods_released_override: boolean;
  override_by?: string | null;
  override_reason?: string | null;
  idempotency_key: string;
  initiated_at_utc: string;
  confirmed_at_utc?: string | null;
}

export interface EsisamaStockMovementPayload {
  movement_id: string;
  branch_id: string;
  variant_id: string;
  movement_type: StockMovementType;
  quantity_delta: number;
  reference_type: string;
  reference_id: string;
  oversell_flag: boolean;
  reason: string;
  actor_id: string;
  occurred_at_utc: string;
}

export interface EsisamaSalePayload {
  sale_id: string;
  branch_id: string;
  register_id: string;
  terminal_id: string;
  shift_id: string;
  cashier_id: string;
  customer_id?: string | null;
  receipt_number: string; // <BRANCH>-<TERM>-<YYYYMMDD>-<SEQ>
  terminal_seq: number;
  prev_hash: string;
  row_hash: string;
  currency: string;
  tax_configuration_id: string;
  prices_include_tax: boolean;
  subtotal_minor: number;
  discount_minor: number;
  net_minor: number;
  nhil_minor: number;
  getfund_minor: number;
  vat_minor: number;
  total_minor: number;
  oversell_warning: boolean;
  buyer_name?: string | null;
  buyer_tin?: string | null;
  fiscal_status: FiscalStatus;
  fiscal_sdc_id?: string | null;
  fiscal_qr?: string | null;
  is_simulation: boolean;
  completed_at_utc: string;
  items: EsisamaSaleItemPayload[];
  payments: EsisamaPaymentPayload[];
  stock_movements: EsisamaStockMovementPayload[];
}

export type SyncOutboxEventType =
  | 'SHIFT_OPENED'
  | 'SHIFT_CLOSED'
  | 'CASH_MOVEMENT_RECORDED'
  | 'SALE_COMPLETED'
  | 'SALE_VOIDED'
  | 'RETURN_CREATED'
  | 'PAYMENT_OVERRIDE_RECORDED'
  | 'STOCK_MOVEMENT_RECORDED'
  | 'AUDIT_EVENT_RECORDED';

export interface SyncPushOperation {
  operation_id: string;
  idempotency_key: string;
  event_type: SyncOutboxEventType;
  event_schema_version: number;
  occurred_at_utc: string;
  payload: Record<string, unknown>;
}

export interface SyncPushRequest {
  terminal_id: string;
  client_time_utc: string;
  operations: SyncPushOperation[];
}

export interface SyncPushOperationResult {
  operation_id: string;
  status: 'ACCEPTED' | 'DUPLICATE' | 'RETRYABLE_ERROR' | 'QUARANTINED';
  already_existed: boolean;
  conflicts?: Array<{
    type: ConflictType;
    detail: string;
  }>;
  error_code?: string;
  error_message?: string;
}

export interface SyncPushResponse {
  results: SyncPushOperationResult[];
  entitlement_snapshot?: EntitlementSnapshotEnvelope;
}

export interface MomoInitiateRequest {
  sale_id: string;
  payment_id: string;
  provider: PaymentProviderId;
  amount_minor: number;
  currency: 'GHS';
  customer_phone: string;
  idempotency_key: string;
}

export interface MomoPaymentStatusResponse {
  payment_id: string;
  status: MomoPaymentStatus;
  provider: PaymentProviderId;
  provider_ref: string | null;
  goods_released_override: boolean;
  confirmed_at_utc: string | null;
  updated_at_utc: string;
}

export interface SupervisorMomoOverrideRequest {
  supervisor_user_id: string;
  supervisor_pin_or_token: string;
  override_reason: string;
}

export interface SyncCashierCredentialDto {
  user_id: string;
  name: string;
  role: TenantRole;
  status: 'active' | 'revoked';
  offline_verifier: string;
  salt: string;
  pin_version: number;
}

export interface OutboxAttemptRecord {
  id: string;
  outbox_event_id: string;
  attempt_no: number;
  status: OutboxStatus;
  http_status: number | null;
  error_code: string | null;
  error_message: string | null;
  attempted_at_utc: string;
}

// ---------------------------------------------------------------------------
// Transitional Desktop Baseline Contracts (ported from WooPOS for staged evolution)
// ---------------------------------------------------------------------------

/** @deprecated Use SyncCashierCredentialDto during Phase 4 desktop sync migration. */
export interface CashierDto {
  id: string;
  name: string;
  surname: string;
  othernames: string;
  phone: string;
  role: CashierRole;
  status: 'active' | 'revoked';
  offlineVerifier: string;
  salt: string;
  expiresAt: string;
}

/** @deprecated Use EsisamaProductVariantDto during Phase 4 desktop sync migration. */
export interface ProductChangeDto {
  wcProductId: number;
  variationId: number;
  sku: string;
  barcode: string;
  name: string;
  category?: string;
  imageUrl?: string | null;
  priceMinor: number;
  taxClass: string;
  manageStock: boolean;
  stockQuantity: number | null;
  status: 'publish' | 'draft' | 'trash';
  updatedAt: string;
}

/** @deprecated Use /api/v1/sync/bootstrap contracts during Phase 4 desktop sync migration. */
export interface BootstrapResponse {
  currency: string;
  pricesIncludeTax: boolean;
  serverTime: string;
  cashiers: CashierDto[];
  products: ProductChangeDto[];
  nextCursor: string;
  hasMore?: boolean;
  nextPage?: number;
}

/** @deprecated Use EsisamaSaleItemPayload during Phase 4 desktop sync migration. */
export interface OrderLineItemPayload {
  wcProductId: number;
  variationId: number;
  sku: string;
  name: string;
  quantity: number;
  unitPriceMinor: number;
  subtotalMinor: number;
  discountMinor: number;
  netMinor: number;
  nhilMinor: number;
  getfundMinor: number;
  vatMinor: number;
  lineTotalMinor: number;
}

/** @deprecated Use EsisamaSalePayload during Phase 4 desktop sync migration. */
export interface CreatePosOrderRequest {
  saleId: string;
  terminalId: string;
  cashierId: string;
  cashierName?: string;
  shiftId: string;
  receiptSeq: number;
  receiptNumber: string;
  prevHash: string;
  rowHash: string;
  currency: string;
  netMinor: number;
  nhilMinor: number;
  getfundMinor: number;
  vatMinor: number;
  discountMinor: number;
  totalMinor: number;
  buyerName?: string;
  buyerTin?: string;
  paymentMethod?: PaymentMethod;
  paymentProvider?: string;
  paymentReference?: string;
  fiscalStatus: FiscalStatus;
  fiscalSdcId?: string;
  fiscalQr?: string;
  completedAt: string;
  items: OrderLineItemPayload[];
}

export interface CreatePosOrderResponse {
  saleId: string;
  wcOrderId: number;
  alreadyExisted: boolean;
  wcTotalMinor: number;
  conflicts: Array<{
    type: ConflictType;
    detail: string;
  }>;
}

export interface RefundChangeDto {
  wcRefundId: number;
  wcOrderId: number;
  saleId: string;
  receiptNumber: string;
  amountMinor: number;
  reason: string;
  createdAt: string;
}

export interface LocalSaleRecord {
  id: string;
  shiftId: string;
  cashierId: string;
  receiptSeq: number;
  receiptNumber: string;
  prevHash: string;
  rowHash: string;
  currency: string;
  netMinor: number;
  nhilMinor: number;
  getfundMinor: number;
  vatMinor: number;
  discountMinor: number;
  totalMinor: number;
  fiscalStatus: FiscalStatus;
  fiscalSdcId: string | null;
  fiscalQr: string | null;
  isSimulation?: boolean;
  syncStatus: SyncStatus;
  wcOrderId: number | null;
  createdAt: string;
}

/**
 * Abstracted local persistence interface.
 */
export interface PosRepository {
  getLastSaleHash(): Promise<{ receiptSeq: number; rowHash: string } | null>;
  saveSaleAtomically(
    sale: LocalSaleRecord,
    items: OrderLineItemPayload[],
    outboxPayload: CreatePosOrderRequest,
  ): Promise<void>;
  markSaleSynced(saleId: string, wcOrderId: number): Promise<void>;
  getPendingOutboxCount(): Promise<number>;
}
