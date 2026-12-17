import type { EntitlementSnapshotEnvelope } from '@esisama/contracts';
import type {
  AddBarcodeRequest,
  AuditEventDto,
  AuthMeResponse,
  AuthSessionResponse,
  BranchDto,
  CashShiftSummaryDto,
  CatalogueVariantDto,
  CategoryDto,
  CreateBranchRequest,
  CreateCategoryRequest,
  CreateProductRequest,
  CreateRegisterRequest,
  CreateReturnRequest,
  CreateStockMovementRequest,
  CreateUserRequest,
  CsvImportCommitResponse,
  CsvImportPreviewResponse,
  DailyReportSummaryDto,
  InventoryReconciliationAlertDto,
  LoginRequest,
  OnboardingAuthResult,
  OnboardingStateDto,
  PatchUserRequest,
  PaymentRecordDto,
  PlatformAuthSessionResponse,
  PlatformCreateTenantRequest,
  PlatformCreateTenantResponse,
  PlatformLoginRequest,
  PlatformOperatorDto,
  PlatformTenantDetailDto,
  PlatformTenantSummaryDto,
  PriceListDto,
  ProductPriceDto,
  ReconcilePaymentRequest,
  RecordSubscriptionMomoPaymentRequest,
  RegisterBusinessRequest,
  RegisterBusinessResponse,
  RegisterDto,
  RegisterTerminalRequest,
  SaleDetailDto,
  SaleSummaryDto,
  StaffMemberDto,
  StockBalanceDto,
  StockMovementDto,
  SubscriptionCurrentDto,
  SubscriptionMomoPaymentDto,
  SubscriptionPlanDto,
  SyncConflictDto,
  SyncDeviceStatusDto,
  SyncQuarantineItemDto,
  TaxConfigurationItemDto,
  TenantSettingsDto,
  TerminalDto,
  TerminalPairingCodeResponse,
  TerminalSecretIssuedResponse,
  UpdateOnboardingStateRequest,
  UpdateProductRequest,
  UpdateTenantSettingsRequest,
  UpsertProductPriceRequest,
  VoidSaleRequest,
} from '@/types/api';
import { generateUuidV7 } from '@/utils/uuidv7';
import { apiClient } from './client';

export const authApi = {
  login: (payload: LoginRequest) =>
    apiClient.request<AuthSessionResponse>('/auth/login', {
      method: 'POST',
      body: payload,
      skipAuth: true,
    }),
  logout: (refreshToken: string | null) =>
    apiClient.request<{ logged_out: boolean }>('/auth/logout', {
      method: 'POST',
      body: refreshToken ? { refresh_token: refreshToken } : {},
      skipRefreshRetry: true,
    }),
  me: () => apiClient.request<AuthMeResponse>('/auth/me'),
};

export const reportingApi = {
  getDailySummary: (params: { date?: string; branch_id?: string | null }) =>
    apiClient.request<DailyReportSummaryDto>('/reports/daily-summary', {
      query: { date: params.date, branch_id: params.branch_id ?? undefined },
    }),
  getRecentShifts: () => apiClient.request<CashShiftSummaryDto[]>('/shifts'),
};

export const catalogueApi = {
  listProducts: (params?: { limit?: number }) =>
    apiClient.request<CatalogueVariantDto[]>('/products', {
      query: { limit: params?.limit ?? 200 },
    }),
  createProduct: (payload: CreateProductRequest) =>
    apiClient.request<CatalogueVariantDto>('/products', {
      method: 'POST',
      body: payload,
      idempotencyKey: generateUuidV7(),
    }),
  updateProduct: (productId: string, payload: UpdateProductRequest) =>
    apiClient.request<CatalogueVariantDto>(`/products/${encodeURIComponent(productId)}`, {
      method: 'PATCH',
      body: payload,
    }),
  addBarcode: (payload: AddBarcodeRequest) =>
    apiClient.request<{ barcode: string }>('/barcodes', {
      method: 'POST',
      body: payload,
    }),
  listCategories: () => apiClient.request<CategoryDto[]>('/categories'),
  createCategory: (payload: CreateCategoryRequest) =>
    apiClient.request<CategoryDto>('/categories', {
      method: 'POST',
      body: payload,
    }),
  listPriceLists: () => apiClient.request<PriceListDto[]>('/price-lists'),
  listProductPrices: (priceListId?: string) =>
    apiClient.request<ProductPriceDto[]>('/product-prices', {
      query: { price_list_id: priceListId },
    }),
  upsertProductPrice: (payload: UpsertProductPriceRequest) =>
    apiClient.request<ProductPriceDto>('/product-prices', {
      method: 'POST',
      body: payload,
    }),
  listTaxConfigs: () => apiClient.request<TaxConfigurationItemDto[]>('/tax-configurations'),
};

export const inventoryApi = {
  listBalances: (params: { branch_id?: string | null; negative_only?: boolean }) =>
    apiClient.request<StockBalanceDto[]>('/inventory/balances', {
      query: {
        branch_id: params.branch_id ?? undefined,
        negative_only: params.negative_only ? 'true' : undefined,
      },
    }),
  listMovements: (params: { branch_id?: string | null; variant_id?: string | null }) =>
    apiClient.request<StockMovementDto[]>('/inventory/movements', {
      query: { branch_id: params.branch_id ?? undefined, variant_id: params.variant_id ?? undefined },
    }),
  createMovement: (payload: CreateStockMovementRequest) =>
    apiClient.request<{
      adjustment_id: string;
      movement_id: string;
      quantity_on_hand: string;
      negative_flag: boolean;
    }>('/inventory/movements', {
      method: 'POST',
      body: payload,
      idempotencyKey: generateUuidV7(),
    }),
  listAlerts: (params: { status?: string }) =>
    apiClient.request<InventoryReconciliationAlertDto[]>('/inventory/alerts', {
      query: { status: params.status },
    }),
  resolveAlert: (alertId: string) =>
    apiClient.request<{ id: string; status: string }>(
      `/inventory/alerts/${encodeURIComponent(alertId)}/resolve`,
      {
        method: 'POST',
        body: { status: 'RESOLVED' },
      },
    ),
};

export const orgStaffApi = {
  listBranches: () => apiClient.request<BranchDto[]>('/branches'),
  createBranch: (payload: CreateBranchRequest) =>
    apiClient.request<BranchDto>('/branches', { method: 'POST', body: payload }),
  listRegisters: () => apiClient.request<RegisterDto[]>('/registers'),
  createRegister: (payload: CreateRegisterRequest) =>
    apiClient.request<RegisterDto>('/registers', { method: 'POST', body: payload }),
  listTerminals: () => apiClient.request<TerminalDto[]>('/terminals'),
  registerTerminal: (payload: RegisterTerminalRequest) =>
    apiClient.request<TerminalSecretIssuedResponse>('/terminals/register', {
      method: 'POST',
      body: payload,
      idempotencyKey: generateUuidV7(),
    }),
  rotateTerminalSecret: (terminalId: string) =>
    apiClient.request<TerminalSecretIssuedResponse>(
      `/terminals/${encodeURIComponent(terminalId)}/rotate-secret`,
      { method: 'POST', idempotencyKey: generateUuidV7() },
    ),
  revokeTerminal: (terminalId: string) =>
    apiClient.request<TerminalDto>(`/terminals/${encodeURIComponent(terminalId)}/revoke`, {
      method: 'POST',
    }),
  issuePairingCode: (terminalId: string) =>
    apiClient.request<TerminalPairingCodeResponse>(
      `/terminals/${encodeURIComponent(terminalId)}/pairing-code`,
      { method: 'POST' },
    ),
  listUsers: () => apiClient.request<StaffMemberDto[]>('/users'),
  createUser: (payload: CreateUserRequest) =>
    apiClient.request<StaffMemberDto>('/users', {
      method: 'POST',
      body: payload,
      idempotencyKey: generateUuidV7(),
    }),
  patchUser: (userId: string, payload: PatchUserRequest) =>
    apiClient.request<{ user_id: string; status: string; pin_version: number }>(
      `/users/${encodeURIComponent(userId)}`,
      {
        method: 'PATCH',
        body: payload,
      },
    ),
};

export const salesAuditApi = {
  listSales: (params?: { limit?: number }) =>
    apiClient.request<SaleSummaryDto[]>('/sales', {
      query: { limit: params?.limit ?? 100 },
    }),
  getSaleDetail: (saleId: string) =>
    apiClient.request<SaleDetailDto>(`/sales/${encodeURIComponent(saleId)}`),
  voidSale: (saleId: string, payload: VoidSaleRequest) =>
    apiClient.request<{ void_id: string; sale_id: string; status: string }>(
      `/sales/${encodeURIComponent(saleId)}/void`,
      { method: 'POST', body: payload, idempotencyKey: generateUuidV7() },
    ),
  createReturn: (saleId: string, payload: CreateReturnRequest) =>
    apiClient.request<{ credit_note_number: string; total_refund_minor: number }>(
      `/sales/${encodeURIComponent(saleId)}/returns`,
      { method: 'POST', body: payload, idempotencyKey: generateUuidV7() },
    ),
  listPayments: (params?: { status?: string; override_only?: boolean }) =>
    apiClient.request<PaymentRecordDto[]>('/payments', {
      query: {
        status: params?.status,
        override_only: params?.override_only ? 'true' : undefined,
      },
    }),
  pollPaymentStatus: (paymentId: string) =>
    apiClient.request<PaymentRecordDto>(`/payments/${encodeURIComponent(paymentId)}/status`),
  reconcilePayment: (paymentId: string, payload: ReconcilePaymentRequest) =>
    apiClient.request<PaymentRecordDto>(`/payments/${encodeURIComponent(paymentId)}/reconcile`, {
      method: 'POST',
      body: payload,
    }),
  listAuditEvents: (params?: { action?: string }) =>
    apiClient.request<AuditEventDto[]>('/audit/events', {
      query: { action: params?.action },
    }),
};

export const syncApi = {
  listDevices: () => apiClient.request<SyncDeviceStatusDto[]>('/sync/devices'),
  listConflicts: () => apiClient.request<SyncConflictDto[]>('/sync/conflicts'),
  resolveConflict: (conflictId: string, resolutionNotes: string) =>
    apiClient.request<{ id: string; status: string }>(
      `/sync/conflicts/${encodeURIComponent(conflictId)}/resolve`,
      {
        method: 'POST',
        body: { resolution_notes: resolutionNotes },
      },
    ),
  listQuarantine: () => apiClient.request<SyncQuarantineItemDto[]>('/sync/quarantine'),
  retryQuarantine: (operationId: string) =>
    apiClient.request<SyncQuarantineItemDto>(
      `/sync/quarantine/${encodeURIComponent(operationId)}/retry`,
      { method: 'POST', idempotencyKey: generateUuidV7() },
    ),
};

export const subscriptionsApi = {
  getCurrent: () => apiClient.request<SubscriptionCurrentDto>('/subscriptions/current'),
  listPlans: () => apiClient.request<SubscriptionPlanDto[]>('/subscriptions/plans'),
  listMomoPayments: () => apiClient.request<SubscriptionMomoPaymentDto[]>('/subscriptions/momo-payments'),
  recordMomoPayment: (payload: RecordSubscriptionMomoPaymentRequest) =>
    apiClient.request<{ payment_id: string; status: string; provider_ref: string; period_days: number }>(
      '/subscriptions/momo-payments',
      {
        method: 'POST',
        body: payload,
        idempotencyKey: generateUuidV7(),
      },
    ),
  reconcileAndExtend: (paymentId: string, notes?: string) =>
    apiClient.request<{
      payment_id: string;
      payment_status: string;
      subscription_status: string;
      current_period_end_utc: string;
    }>(`/subscriptions/momo-payments/${encodeURIComponent(paymentId)}/reconcile`, {
      method: 'POST',
      body: { approve: true, notes },
      idempotencyKey: generateUuidV7(),
    }),
  issueEntitlementSnapshot: (terminalId: string) =>
    apiClient.request<EntitlementSnapshotEnvelope>('/entitlements/snapshot/issue', {
      method: 'POST',
      body: { terminal_id: terminalId },
      idempotencyKey: generateUuidV7(),
    }),
};

export const tenantSettingsApi = {
  get: () => apiClient.request<TenantSettingsDto>('/tenant/settings'),
  update: (payload: UpdateTenantSettingsRequest) =>
    apiClient.request<TenantSettingsDto>('/tenant/settings', {
      method: 'PATCH',
      body: payload,
    }),
};

export const onboardingApi = {
  register: (payload: RegisterBusinessRequest) =>
    apiClient.request<RegisterBusinessResponse>('/onboarding/register', {
      method: 'POST',
      body: payload,
      skipAuth: true,
    }),
  verifyEmail: (token: string) =>
    apiClient.request<OnboardingAuthResult>('/onboarding/verify-email', {
      method: 'POST',
      body: { token },
      skipAuth: true,
    }),
  resendVerification: (email: string) =>
    apiClient.request<{ sent: boolean; dev_verification_token?: string }>(
      '/onboarding/resend-verification',
      {
        method: 'POST',
        body: { email },
        skipAuth: true,
      },
    ),
  activateOwner: (payload: { token: string; password: string; full_name?: string }) =>
    apiClient.request<OnboardingAuthResult>('/onboarding/activate-owner', {
      method: 'POST',
      body: payload,
      skipAuth: true,
    }),
  getState: () => apiClient.request<OnboardingStateDto>('/onboarding/state'),
  updateState: (payload: UpdateOnboardingStateRequest) =>
    apiClient.request<OnboardingStateDto>('/onboarding/state', {
      method: 'PATCH',
      body: payload,
    }),
};

export const catalogueImportApi = {
  downloadTemplate: () => apiClient.requestText('/catalogue/import/template'),
  preview: (payload: { csv_text: string; filename?: string; branch_id?: string | null }) =>
    apiClient.request<CsvImportPreviewResponse>('/catalogue/import/preview', {
      method: 'POST',
      body: payload,
    }),
  commit: (
    payload: { batch_id: string; payload_sha256: string; branch_id?: string | null },
    idempotencyKey: string = generateUuidV7(),
  ) =>
    apiClient.request<CsvImportCommitResponse>('/catalogue/import/commit', {
      method: 'POST',
      body: payload,
      idempotencyKey,
    }),
  downloadErrorsCsv: (batchId: string) =>
    apiClient.requestText(`/catalogue/import/batches/${encodeURIComponent(batchId)}/errors.csv`),
};

function platformBearerHeaders(accessToken: string): Record<string, string> {
  return {
    Authorization: `Bearer ${accessToken}`,
  };
}

export const platformApi = {
  login: (payload: PlatformLoginRequest) =>
    apiClient.request<PlatformAuthSessionResponse>('/platform/auth/login', {
      method: 'POST',
      body: payload,
      skipAuth: true,
    }),
  logout: (accessToken: string) =>
    apiClient.request<{ logged_out: boolean }>('/platform/auth/logout', {
      method: 'POST',
      skipAuth: true,
      headers: platformBearerHeaders(accessToken),
    }),
  me: (accessToken: string) =>
    apiClient.request<{ operator: PlatformOperatorDto }>('/platform/auth/me', {
      skipAuth: true,
      headers: platformBearerHeaders(accessToken),
    }),
  listTenants: (accessToken: string) =>
    apiClient.request<PlatformTenantSummaryDto[]>('/platform/tenants', {
      skipAuth: true,
      headers: platformBearerHeaders(accessToken),
    }),
  getTenant: (accessToken: string, tenantId: string) =>
    apiClient.request<PlatformTenantDetailDto>(`/platform/tenants/${encodeURIComponent(tenantId)}`, {
      skipAuth: true,
      headers: platformBearerHeaders(accessToken),
    }),
  createTenant: (accessToken: string, payload: PlatformCreateTenantRequest) =>
    apiClient.request<PlatformCreateTenantResponse>('/platform/tenants', {
      method: 'POST',
      body: payload,
      skipAuth: true,
      headers: platformBearerHeaders(accessToken),
    }),
  reissueActivationLink: (accessToken: string, tenantId: string) =>
    apiClient.request<{
      tenant_id: string;
      owner_email: string;
      activation_token: string;
      activation_url: string;
    }>(`/platform/tenants/${encodeURIComponent(tenantId)}/activation-link`, {
      method: 'POST',
      skipAuth: true,
      headers: platformBearerHeaders(accessToken),
    }),
  suspendTenant: (accessToken: string, tenantId: string) =>
    apiClient.request<{ tenant_id: string; status: string; subscription_status: string | null }>(
      `/platform/tenants/${encodeURIComponent(tenantId)}/suspend`,
      {
        method: 'POST',
        skipAuth: true,
        headers: platformBearerHeaders(accessToken),
      },
    ),
  reactivateTenant: (accessToken: string, tenantId: string) =>
    apiClient.request<{ tenant_id: string; status: string; subscription_status: string | null }>(
      `/platform/tenants/${encodeURIComponent(tenantId)}/reactivate`,
      {
        method: 'POST',
        skipAuth: true,
        headers: platformBearerHeaders(accessToken),
      },
    ),
  revokeTerminal: (accessToken: string, tenantId: string, terminalId: string) =>
    apiClient.request<{ tenant_id: string; terminal_id: string; status: string }>(
      `/platform/tenants/${encodeURIComponent(tenantId)}/terminals/${encodeURIComponent(terminalId)}/revoke`,
      {
        method: 'POST',
        skipAuth: true,
        headers: platformBearerHeaders(accessToken),
      },
    ),
};
