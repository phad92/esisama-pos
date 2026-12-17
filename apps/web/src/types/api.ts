import type {
  ConflictStatus,
  ConflictType,
  FiscalStatus,
  MomoPaymentStatus,
  PaymentMethod,
  PaymentProviderId,
  StockMovementType,
  SubscriptionStatus,
  TaxClass,
  TenantRole,
} from '@esisama/shared-types';
import type {
  EntitlementSnapshotEnvelope,
  OutboxAttemptRecord,
  TaxConfigurationDto,
} from '@esisama/contracts';

export interface AuthUserDto {
  id: string;
  email: string;
  full_name: string;
  phone?: string | null;
  is_active?: boolean;
}

export type OnboardingStatus = 'not_started' | 'in_progress' | 'completed';

export interface AuthTenantDto {
  id: string;
  slug: string;
  name: string;
  country_code?: string;
  currency_code: string;
  tin?: string | null;
  prices_include_tax?: boolean;
  onboarding_status?: OnboardingStatus;
}

export interface AuthTokensResponse {
  access_token: string;
  refresh_token: string;
  token_type: 'bearer';
  expires_in_seconds: number;
}

export interface AuthSessionResponse extends AuthTokensResponse {
  user: AuthUserDto;
  tenant: AuthTenantDto;
  role?: TenantRole;
  roles?: TenantRole[];
  permissions: string[];
}

export interface AuthMeResponse {
  user: AuthUserDto;
  tenant: AuthTenantDto;
  role?: TenantRole;
  roles?: TenantRole[];
  default_branch_id?: string | null;
  permissions: string[];
}

export interface LoginRequest {
  email: string;
  password: string;
  tenant_id?: string;
}

export interface BranchDto {
  id: string;
  code: string;
  name: string;
  address: string | null;
  phone: string | null;
  is_active: boolean;
}

export interface CreateBranchRequest {
  code: string;
  name: string;
  address?: string;
  phone?: string;
}

export interface RegisterDto {
  id: string;
  branch_id: string;
  code: string;
  name: string;
  is_active?: boolean;
}

export interface CreateRegisterRequest {
  branch_id: string;
  code: string;
  name: string;
}

export interface TerminalDto {
  id: string;
  branch_id: string;
  branch_code?: string;
  register_id: string;
  register_code?: string;
  code: string;
  device_name: string | null;
  status: 'active' | 'revoked' | 'retired';
  min_supported_version?: string;
  paired_at_utc?: string | null;
  last_seen_at_utc?: string | null;
  key_prefix?: string | null;
}

export interface TerminalPairingCodeResponse {
  pairing_code: string;
  terminal_id: string;
  terminal_code: string;
  expires_at_utc: string;
}

export interface RegisterTerminalRequest {
  branch_id: string;
  register_id: string;
  terminal_code: string;
  device_name?: string;
}

export interface TerminalSecretIssuedResponse {
  terminal_id: string;
  terminal_code?: string;
  branch_id?: string;
  branch_code?: string;
  register_id?: string;
  key_prefix?: string;
  terminal_secret: string;
  entitlement_snapshot?: EntitlementSnapshotEnvelope;
}

export interface StaffMemberDto {
  user_id: string;
  membership_id: string;
  email: string;
  full_name: string;
  phone: string | null;
  status: 'active' | 'suspended' | 'revoked';
  roles: TenantRole[];
  branch_id?: string | null;
  has_pin: boolean;
  pin_version: number;
}

export interface CreateUserRequest {
  email: string;
  full_name: string;
  phone?: string;
  password: string;
  role: Exclude<TenantRole, 'owner'>;
  branch_id?: string | null;
  pin?: string;
}

export interface PatchUserRequest {
  status?: 'active' | 'suspended' | 'revoked';
  pin?: string;
}

export interface DailyTenderBreakdownDto {
  method: PaymentMethod;
  status: MomoPaymentStatus;
  count: number;
  amount_minor: number;
}

export interface DailyReportSummaryDto {
  date: string;
  currency: string;
  sales_count: number;
  subtotal_minor: number;
  discount_minor: number;
  net_minor: number;
  nhil_minor: number;
  getfund_minor: number;
  vat_minor: number;
  gross_sales_minor: number;
  voids_count: number;
  voids_total_minor: number;
  returns_count: number;
  returns_total_minor: number;
  net_collected_minor: number;
  shift_cash_variance_minor: number;
  tenders: DailyTenderBreakdownDto[];
}

export interface CashShiftSummaryDto {
  id: string;
  branch_id: string;
  branch_code?: string;
  terminal_id: string;
  terminal_code?: string;
  cashier_id: string;
  cashier_name?: string;
  opening_float: string;
  cash_paid_out: string;
  expected_cash: string | null;
  closing_cash: string | null;
  variance: string | null;
  status: 'OPEN' | 'CLOSED';
  opened_at_utc: string;
  closed_at_utc: string | null;
}

export interface CategoryDto {
  id: string;
  parent_id: string | null;
  name: string;
  sort_order: number;
  version: number;
}

export interface CreateCategoryRequest {
  name: string;
  parent_id?: string | null;
  sort_order?: number;
}

export interface CatalogueVariantDto {
  product_id: string;
  variant_id: string;
  sku: string;
  barcodes: string[];
  name: string;
  variant_name: string;
  category_name?: string | null;
  unit_price: string;
  unit_price_minor: number;
  tax_class: TaxClass;
  track_inventory: boolean;
  status: 'active' | 'draft' | 'archived';
  version: number;
  updated_at_utc: string;
}

export interface CreateProductRequest {
  name: string;
  sku: string;
  unit_price: string;
  tax_class: TaxClass;
  track_inventory: boolean;
  status?: 'active' | 'draft' | 'archived';
  category_id?: string | null;
  description?: string;
  variant_name?: string;
  cost_price?: string;
  barcodes?: string[];
}

export interface UpdateProductRequest {
  name?: string;
  description?: string | null;
  status?: 'active' | 'draft' | 'archived';
  tax_class?: TaxClass;
  track_inventory?: boolean;
  unit_price?: string;
}

export interface AddBarcodeRequest {
  variant_id: string;
  barcode: string;
  is_primary?: boolean;
}

export interface PriceListDto {
  id: string;
  branch_id: string | null;
  name: string;
  currency: string;
  is_default: boolean;
}

export interface ProductPriceDto {
  id: string;
  price_list_id: string;
  price_list_name?: string;
  variant_id: string;
  sku?: string;
  product_name?: string;
  unit_price: string;
  unit_price_minor?: number;
  effective_from_utc: string;
  effective_to_utc: string | null;
  version: number;
}

export interface UpsertProductPriceRequest {
  price_list_id: string;
  variant_id: string;
  unit_price: string;
  effective_from_utc: string;
  effective_to_utc?: string | null;
}

export interface StockBalanceDto {
  branch_id: string;
  branch_code?: string;
  variant_id: string;
  sku?: string;
  product_name?: string;
  variant_name?: string;
  quantity_on_hand: string;
  negative_flag: boolean;
  version: number;
  last_movement_at_utc: string | null;
}

export interface StockMovementDto {
  id: string;
  branch_id: string;
  branch_code?: string;
  variant_id: string;
  sku?: string;
  product_name?: string;
  movement_type: StockMovementType;
  quantity_delta: string;
  reference_type: string;
  reference_id: string;
  oversell_flag: boolean;
  reason: string;
  actor_name?: string;
  occurred_at_utc: string;
}

export interface CreateStockMovementRequest {
  branch_id: string;
  variant_id: string;
  movement_type: Extract<
    StockMovementType,
    'RESTOCK' | 'ADJUSTMENT' | 'DAMAGED' | 'EXPIRED' | 'STOCK_COUNT_RECONCILIATION'
  >;
  quantity_delta: string;
  reason_code: string;
  notes?: string;
}

export interface InventoryReconciliationAlertDto {
  id: string;
  branch_id: string;
  branch_code?: string;
  variant_id: string;
  sku?: string;
  product_name?: string;
  alert_type: 'OVERSELL' | 'COUNT_VARIANCE';
  quantity_on_hand: string;
  status: 'OPEN' | 'ACKNOWLEDGED' | 'RESOLVED';
  triggering_sale_id: string | null;
  triggering_receipt_number?: string | null;
  created_at_utc: string;
  resolved_at_utc?: string | null;
}

export interface SaleItemDetailDto {
  id: string;
  variant_id: string;
  sku: string;
  name: string;
  quantity: number;
  unit_price_minor: number;
  line_total_minor: number;
}

export interface PaymentRecordDto {
  id: string;
  sale_id?: string;
  receipt_number?: string;
  method: PaymentMethod;
  provider: PaymentProviderId | null;
  provider_ref: string | null;
  status: MomoPaymentStatus;
  amount_minor: number;
  phone_masked?: string | null;
  goods_released_override: boolean;
  goods_released_allowed?: boolean;
  override_by?: string | null;
  override_by_name?: string | null;
  override_reason?: string | null;
  reconciliation_status?: 'NONE' | 'NEEDS_RECONCILIATION' | 'RECONCILED' | 'WRITE_OFF';
  initiated_at_utc?: string;
  confirmed_at_utc?: string | null;
}

export interface SaleSummaryDto {
  id: string;
  branch_id?: string;
  branch_code?: string;
  terminal_id?: string;
  terminal_code?: string;
  cashier_name?: string;
  receipt_number: string;
  terminal_seq: number;
  status: 'COMPLETED' | 'VOIDED' | 'PARTIALLY_RETURNED' | 'RETURNED';
  total_minor: number;
  vat_minor: number;
  nhil_minor: number;
  getfund_minor: number;
  oversell_warning: boolean;
  fiscal_status?: FiscalStatus;
  is_simulation?: boolean;
  completed_at_utc: string;
}

export interface SaleDetailDto extends SaleSummaryDto {
  prev_hash?: string;
  row_hash?: string;
  subtotal_minor: number;
  discount_minor: number;
  net_minor: number;
  goods_released_allowed: boolean;
  items: SaleItemDetailDto[];
  payments: PaymentRecordDto[];
}

export interface VoidSaleRequest {
  reason: string;
}

export interface ReturnLineItemRequest {
  sale_item_id: string;
  quantity: number;
  restock: boolean;
}

export interface CreateReturnRequest {
  reason: string;
  refund_method: PaymentMethod;
  items: ReturnLineItemRequest[];
}

export interface ReconcilePaymentRequest {
  status: 'RECONCILED' | 'WRITE_OFF';
  notes: string;
}

export interface AuditEventDto {
  id: string;
  tenant_id: string;
  branch_id: string | null;
  terminal_id: string | null;
  actor_user_id: string | null;
  actor_name?: string | null;
  action: string;
  entity_type: string | null;
  entity_id: string | null;
  metadata_json: Record<string, unknown>;
  occurred_at_utc: string;
}

export interface SyncDeviceStatusDto {
  terminal_id: string;
  terminal_code: string;
  branch_code: string;
  client_version: string;
  compatibility_status: 'SUPPORTED' | 'UPGRADE_RECOMMENDED' | 'UNSUPPORTED';
  last_cursor: string | null;
  last_sync_at_utc: string | null;
  pending_outbox_estimate: number;
}

export interface SyncConflictDto {
  id: string;
  terminal_id: string;
  terminal_code?: string;
  conflict_type: ConflictType;
  entity_type: string;
  entity_id: string;
  detail: Record<string, unknown>;
  status: ConflictStatus;
  created_at_utc: string;
}

export interface SyncQuarantineItemDto {
  id: string;
  terminal_id: string;
  terminal_code?: string;
  operation_id: string;
  event_type: string;
  failure_reason: string;
  attempt_count: number;
  status: 'QUARANTINED' | 'RETRY_PENDING' | 'RESOLVED' | 'DISCARDED';
  payload_json?: Record<string, unknown>;
  attempt_history: OutboxAttemptRecord[];
  last_attempt_at_utc: string;
}

export interface SubscriptionPlanDto {
  id: string;
  code: string;
  name: string;
  currency: string;
  price_amount: string;
  billing_interval: 'monthly' | 'quarterly' | 'annual';
  limits: {
    max_branches: number;
    max_terminals: number;
    max_users: number;
  };
  features: {
    gra_evat_enabled: boolean;
    momo_enabled: boolean;
    woocommerce_sync: boolean;
  };
}

export interface SubscriptionMomoPaymentDto {
  id: string;
  provider: string;
  provider_ref: string;
  amount: string;
  period_days: number;
  status: 'PENDING_RECONCILIATION' | 'RECONCILED' | 'FAILED' | 'REJECTED';
  created_at_utc: string;
}

export interface SubscriptionCurrentDto {
  subscription_id: string;
  status: SubscriptionStatus;
  plan_code: string;
  plan_name: string;
  limits: {
    max_branches: number;
    max_terminals: number;
    max_users: number;
  };
  features: {
    gra_evat_enabled: boolean;
    momo_enabled: boolean;
    woocommerce_sync: boolean;
  };
  current_period_start_utc: string;
  current_period_end_utc: string;
  grace_until_utc: string | null;
}

export interface RecordSubscriptionMomoPaymentRequest {
  provider: 'simulator' | 'hubtel' | 'paystack' | 'mtn_momo' | 'telecel_cash';
  provider_ref: string;
  amount: string;
  period_days: number;
  phone_masked?: string;
  notes?: string;
}

export type TaxConfigurationItemDto = TaxConfigurationDto;

export interface TenantSettingsDto {
  tenant_id: string;
  slug: string;
  name: string;
  country_code: string;
  currency_code: string;
  tin: string | null;
  business_type: string | null;
  contact_email: string | null;
  contact_phone: string | null;
  prices_include_tax: boolean;
  default_tax_config_id: string | null;
  receipt_footer: string | null;
  allow_momo_supervisor_override: boolean;
  inventory_tracking_enabled: boolean;
  onboarding_status: OnboardingStatus;
}

export interface UpdateTenantSettingsRequest {
  name?: string;
  tin?: string | null;
  business_type?: string | null;
  contact_email?: string | null;
  contact_phone?: string | null;
  prices_include_tax?: boolean;
  default_tax_config_id?: string | null;
  receipt_footer?: string | null;
  allow_momo_supervisor_override?: boolean;
  inventory_tracking_enabled?: boolean;
}

export interface RegisterBusinessRequest {
  business_name: string;
  owner_full_name: string;
  owner_email: string;
  password: string;
  owner_phone?: string;
  business_type?: string;
  tin?: string;
  slug?: string;
  country_code?: string;
  currency_code?: string;
}

export interface RegisterBusinessResponse {
  tenant_id: string;
  slug: string;
  name: string;
  owner_email: string;
  subscription_status: SubscriptionStatus;
  trial_ends_at_utc: string;
  verification_required: boolean;
  dev_verification_token?: string;
}

export interface OnboardingReadinessDto {
  business_ready: boolean;
  operations_ready: boolean;
  branch_ready: boolean;
  terminal_created: boolean;
  terminal_paired: boolean;
  terminal_synced: boolean;
  terminal_ready: boolean;
  team_ready: boolean;
  products_ready: boolean;
  stock_ready: boolean;
  inventory_tracking_enabled: boolean;
  ready_to_sell: boolean;
  last_terminal_sync_at_utc: string | null;
  counts: {
    branches: number;
    registers: number;
    terminals: number;
    paired_terminals: number;
    synced_terminals: number;
    staff_with_pin: number;
    products: number;
    stock_movements: number;
  };
}

export interface OnboardingStateDto {
  onboarding_status: OnboardingStatus;
  onboarding_current_step: string;
  onboarding_completed_steps: string[];
  onboarding_completed_at_utc: string | null;
  inventory_tracking_enabled: boolean;
  readiness: OnboardingReadinessDto;
}

export interface OnboardingAuthResult extends AuthSessionResponse {
  onboarding: OnboardingStateDto;
}

export interface UpdateOnboardingStateRequest {
  current_step?: string;
  completed_steps?: string[];
  inventory_tracking_enabled?: boolean;
  mark_complete?: boolean;
}

export interface CsvImportPreviewRow {
  row_number: number;
  sku: string;
  name: string;
  variant_name: string;
  category: string | null;
  barcode: string | null;
  unit_price: string;
  cost_price: string;
  tax_class: TaxClass;
  track_inventory: boolean;
  opening_stock: string;
}

export interface CsvImportPreviewRowError {
  row_number: number;
  sku: string;
  name: string;
  errors: string[];
}

export interface CsvImportPreviewResponse {
  batch_id: string;
  payload_sha256: string;
  expires_at_utc: string;
  summary: {
    total_rows: number;
    valid_count: number;
    error_count: number;
    duplicate_count: number;
  };
  valid_rows: CsvImportPreviewRow[];
  error_rows: CsvImportPreviewRowError[];
  error_report_csv: string;
}

export interface CsvImportCommitResponse {
  batch_id: string;
  status: 'committed';
  already_committed: boolean;
  summary: {
    total_rows: number;
    valid_count: number;
    error_count: number;
    duplicate_count: number;
    imported_count?: number;
    stocked_count?: number;
    error_rows_csv_available?: boolean;
  };
}

export type PlatformOperatorRole = 'super_admin' | 'onboarding_operator' | 'support_readonly';

export interface PlatformOperatorDto {
  id: string;
  email: string;
  full_name: string;
  role: PlatformOperatorRole;
  is_active: boolean;
  last_login_at_utc: string | null;
  created_at_utc: string;
}

export interface PlatformLoginRequest {
  email: string;
  password: string;
}

export interface PlatformAuthSessionResponse {
  access_token: string;
  token_type: 'bearer';
  expires_in_seconds: number;
  expires_at_utc: string;
  operator: PlatformOperatorDto;
}

export interface PlatformTenantSummaryDto {
  id: string;
  slug: string;
  name: string;
  status: string;
  business_type: string | null;
  tin: string | null;
  contact_email: string | null;
  onboarding_status: OnboardingStatus;
  ready_to_sell: boolean;
  subscription_status: SubscriptionStatus | null;
  trial_ends_at_utc: string | null;
  created_at_utc: string;
}

export interface PlatformCreateTenantRequest {
  business_name: string;
  owner_email: string;
  owner_full_name: string;
  owner_phone?: string;
  business_type?: string;
  tin?: string;
  slug?: string;
}

export interface PlatformCreateTenantResponse {
  tenant_id: string;
  slug: string;
  name: string;
  user_id: string;
  owner_email: string;
  subscription_status: SubscriptionStatus;
  trial_ends_at_utc: string;
  activation_token: string;
  activation_url: string;
}

export interface PlatformTenantDetailDto {
  tenant: {
    id: string;
    slug: string;
    name: string;
    status: string;
    business_type: string | null;
    tin: string | null;
    contact_email: string | null;
    contact_phone: string | null;
  };
  onboarding: OnboardingStateDto;
  subscription: {
    status: SubscriptionStatus | null;
    plan_code: string | null;
    current_period_end_utc: string | null;
  };
  terminals: Array<{
    id: string;
    code: string;
    device_name: string | null;
    status: string;
    paired_at_utc: string | null;
    last_seen_at_utc: string | null;
  }>;
  audit_events: Array<{
    id: string;
    action: string;
    entity_type: string | null;
    metadata: Record<string, unknown>;
    occurred_at_utc: string;
  }>;
}
