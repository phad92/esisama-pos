import type { EntitlementSnapshotEnvelope, TaxConfigurationDto } from '@esisama/contracts';
import type { FetchImpl } from '@/api/client';
import type {
  AuditEventDto,
  AuthSessionResponse,
  BranchDto,
  CashShiftSummaryDto,
  CatalogueVariantDto,
  CategoryDto,
  DailyReportSummaryDto,
  InventoryReconciliationAlertDto,
  PaymentRecordDto,
  PriceListDto,
  ProductPriceDto,
  RegisterDto,
  SaleDetailDto,
  StaffMemberDto,
  StockBalanceDto,
  StockMovementDto,
  SubscriptionCurrentDto,
  SubscriptionMomoPaymentDto,
  SubscriptionPlanDto,
  SyncConflictDto,
  SyncDeviceStatusDto,
  SyncQuarantineItemDto,
  TerminalDto,
} from '@/types/api';
import { generateUuidV7 } from '@/utils/uuidv7';

function jsonResponse(data: unknown, status = 200): Response {
  const reqId = generateUuidV7();
  const envelope =
    status >= 400
      ? data
      : {
          ok: true,
          data,
          meta: { request_id: reqId, server_time_utc: new Date().toISOString() },
        };
  return new Response(JSON.stringify(envelope), {
    status,
    headers: { 'Content-Type': 'application/json', 'X-Request-ID': reqId },
  });
}

/**
 * Stateful in-memory simulated API adapter for frontend preview/demo without a running backend.
 * Matches canonical /api/v1/* FastAPI routes & response shapes.
 */
export function createDemoFetchAdapter(): FetchImpl {
  const tenantId = '0193b6b0-0001-7000-8000-000000000001';
  const branchAcc01 = '0193b6d0-0001-7000-8000-000000000001';
  const branchKsi01 = '0193b6d0-0002-7000-8000-000000000002';
  const regAcc1 = '0193b6d1-0001-7000-8000-000000000001';
  const termT01 = '0193b6e0-1111-7000-8000-000000000001';
  const termT02 = '0193b6e0-1112-7000-8000-000000000002';

  const branches: BranchDto[] = [
    {
      id: branchAcc01,
      code: 'ACC01',
      name: 'Accra Central Flagship',
      address: 'Makola High Street, Accra',
      phone: '+233 30 266 1100',
      is_active: true,
    },
    {
      id: branchKsi01,
      code: 'KSI01',
      name: 'Kumasi Adum Mart',
      address: 'Prempeh II St, Kumasi',
      phone: '+233 32 204 8821',
      is_active: true,
    },
  ];

  const registers: RegisterDto[] = [
    { id: regAcc1, branch_id: branchAcc01, code: 'REG-01', name: 'Front Express Lane 1', is_active: true },
    { id: '0193b6d1-0002-7000-8000-000000000002', branch_id: branchAcc01, code: 'REG-02', name: 'Main Counter Lane 2', is_active: true },
  ];

  const terminals: TerminalDto[] = [
    {
      id: termT01,
      branch_id: branchAcc01,
      branch_code: 'ACC01',
      register_id: regAcc1,
      register_code: 'REG-01',
      code: 'T01',
      device_name: 'Counter Dell OptiPlex 3080',
      status: 'active',
      min_supported_version: '1.0.0',
      last_seen_at_utc: '2026-12-11T18:58:00.000Z',
      key_prefix: 'esm_t01_a8f2',
    },
    {
      id: termT02,
      branch_id: branchAcc01,
      branch_code: 'ACC01',
      register_id: '0193b6d1-0002-7000-8000-000000000002',
      register_code: 'REG-02',
      code: 'T02',
      device_name: 'HP ProDesk Till 2',
      status: 'active',
      min_supported_version: '1.0.0',
      last_seen_at_utc: '2026-12-11T18:41:12.000Z',
      key_prefix: 'esm_t02_91bc',
    },
  ];

  const staff: StaffMemberDto[] = [
    {
      membership_id: '0193b6c1-0001-7000-8000-000000000001',
      user_id: '0193b6c0-0001-7000-8000-000000000001',
      email: 'kwame.mensah@accracentral.gh',
      full_name: 'Kwame Mensah',
      phone: '+233 24 411 2233',
      roles: ['owner'],
      branch_id: null,
      status: 'active',
      has_pin: true,
      pin_version: 2,
    },
    {
      membership_id: '0193b6c1-0002-7000-8000-000000000002',
      user_id: '0193b6c0-0002-7000-8000-000000000002',
      email: 'ama.osei@accracentral.gh',
      full_name: 'Ama Osei',
      phone: '+233 20 882 9104',
      roles: ['supervisor'],
      branch_id: branchAcc01,
      status: 'active',
      has_pin: true,
      pin_version: 1,
    },
    {
      membership_id: '0193b6c1-0003-7000-8000-000000000003',
      user_id: '0193b6c0-0003-7000-8000-000000000003',
      email: 'kofi.boateng@accracentral.gh',
      full_name: 'Kofi Boateng',
      phone: '+233 54 119 4500',
      roles: ['cashier'],
      branch_id: branchAcc01,
      status: 'active',
      has_pin: true,
      pin_version: 3,
    },
  ];

  const categories: CategoryDto[] = [
    { id: '0193b690-0001-7000-8000-000000000001', parent_id: null, name: 'Staples & Grains', sort_order: 1, version: 1 },
    { id: '0193b690-0002-7000-8000-000000000002', parent_id: null, name: 'Beverages & Dairy', sort_order: 2, version: 1 },
    { id: '0193b690-0003-7000-8000-000000000003', parent_id: null, name: 'Household & Care', sort_order: 3, version: 1 },
  ];

  const varRice = '0193b692-0001-7000-8000-000000000001';
  const varMilk = '0193b692-0002-7000-8000-000000000002';
  const varWater = '0193b692-0003-7000-8000-000000000003';

  const catalogueVariants: CatalogueVariantDto[] = [
    {
      product_id: '0193b691-0001-7000-8000-000000000001',
      variant_id: varRice,
      sku: 'RICE-JAS-5KG',
      barcodes: ['6030001200018', '8901234500011'],
      name: 'Royal Jasmine Rice 5kg',
      variant_name: '5kg Bag',
      category_name: 'Staples & Grains',
      unit_price: '144.00',
      unit_price_minor: 14400,
      tax_class: 'standard',
      track_inventory: true,
      status: 'active',
      version: 3,
      updated_at_utc: '2026-12-11T09:15:00.000Z',
    },
    {
      product_id: '0193b691-0002-7000-8000-000000000002',
      variant_id: varMilk,
      sku: 'MILK-IDEAL-160G',
      barcodes: ['6030009901124'],
      name: 'Ideal Evaporated Milk 160g',
      variant_name: 'Single Tin',
      category_name: 'Beverages & Dairy',
      unit_price: '15.00',
      unit_price_minor: 1500,
      tax_class: 'standard',
      track_inventory: true,
      status: 'active',
      version: 2,
      updated_at_utc: '2026-12-11T10:05:00.000Z',
    },
    {
      product_id: '0193b691-0003-7000-8000-000000000003',
      variant_id: varWater,
      sku: 'WTR-VOL-15L6',
      barcodes: ['6030004411002'],
      name: 'Voltic Mineral Water 1.5L (6-Pack)',
      variant_name: '6 x 1.5L Pack',
      category_name: 'Beverages & Dairy',
      unit_price: '32.00',
      unit_price_minor: 3200,
      tax_class: 'exempt',
      track_inventory: true,
      status: 'active',
      version: 1,
      updated_at_utc: '2026-12-10T16:20:00.000Z',
    },
  ];

  const priceLists: PriceListDto[] = [
    { id: '0193b695-0001-7000-8000-000000000001', branch_id: null, name: 'Standard Retail (GHS)', currency: 'GHS', is_default: true },
    { id: '0193b695-0002-7000-8000-000000000002', branch_id: branchAcc01, name: 'Accra Weekend Promo', currency: 'GHS', is_default: false },
  ];

  const productPrices: ProductPriceDto[] = [
    {
      id: '0193b696-0001-7000-8000-000000000001',
      price_list_id: priceLists[0]!.id,
      price_list_name: 'Standard Retail (GHS)',
      variant_id: varRice,
      sku: 'RICE-JAS-5KG',
      product_name: 'Royal Jasmine Rice 5kg',
      unit_price: '144.00',
      unit_price_minor: 14400,
      effective_from_utc: '2026-12-01T00:00:00.000Z',
      effective_to_utc: null,
      version: 2,
    },
    {
      id: '0193b696-0002-7000-8000-000000000002',
      price_list_id: priceLists[0]!.id,
      price_list_name: 'Standard Retail (GHS)',
      variant_id: varMilk,
      sku: 'MILK-IDEAL-160G',
      product_name: 'Ideal Evaporated Milk 160g',
      unit_price: '15.00',
      unit_price_minor: 1500,
      effective_from_utc: '2026-12-01T00:00:00.000Z',
      effective_to_utc: null,
      version: 1,
    },
  ];

  const taxConfigs: TaxConfigurationDto[] = [
    {
      id: '0193b6a0-0001-7000-8000-000000000001',
      jurisdiction: 'GH',
      code: 'GH_ACT_1151_2026',
      name: 'Ghana Act 1151 (VAT 15% + NHIL 2.5% + GETFund 2.5%)',
      vat_rate_bps: 1500,
      nhil_rate_bps: 250,
      getfund_rate_bps: 250,
      effective_from_utc: '2026-01-01T00:00:00.000Z',
      effective_to_utc: null,
    },
  ];

  const stockBalances: StockBalanceDto[] = [
    {
      branch_id: branchAcc01,
      branch_code: 'ACC01',
      variant_id: varRice,
      sku: 'RICE-JAS-5KG',
      product_name: 'Royal Jasmine Rice 5kg',
      variant_name: '5kg Bag',
      quantity_on_hand: '34.000',
      negative_flag: false,
      version: 2,
      last_movement_at_utc: '2026-12-11T17:40:00.000Z',
    },
    {
      branch_id: branchAcc01,
      branch_code: 'ACC01',
      variant_id: varMilk,
      sku: 'MILK-IDEAL-160G',
      product_name: 'Ideal Evaporated Milk 160g',
      variant_name: 'Single Tin',
      quantity_on_hand: '-3.000',
      negative_flag: true,
      version: 4,
      last_movement_at_utc: '2026-12-11T18:52:00.000Z',
    },
    {
      branch_id: branchAcc01,
      branch_code: 'ACC01',
      variant_id: varWater,
      sku: 'WTR-VOL-15L6',
      product_name: 'Voltic Mineral Water 1.5L (6-Pack)',
      variant_name: '6 x 1.5L Pack',
      quantity_on_hand: '58.000',
      negative_flag: false,
      version: 1,
      last_movement_at_utc: '2026-12-11T16:12:00.000Z',
    },
  ];

  const stockMovements: StockMovementDto[] = [
    {
      id: '0193b6f1-0001-7000-8000-000000000001',
      branch_id: branchAcc01,
      branch_code: 'ACC01',
      variant_id: varMilk,
      sku: 'MILK-IDEAL-160G',
      product_name: 'Ideal Evaporated Milk 160g',
      movement_type: 'SALE_DEDUCTION',
      quantity_delta: '-4.000',
      reference_type: 'SALE',
      reference_id: '0193b6ee-aaaa-7000-8000-000000000002',
      oversell_flag: true,
      reason: 'Offline sale ACC01-T02-20261211-0018',
      actor_name: 'Kofi Boateng',
      occurred_at_utc: '2026-12-11T18:52:00.000Z',
    },
    {
      id: '0193b6f1-0002-7000-8000-000000000002',
      branch_id: branchAcc01,
      branch_code: 'ACC01',
      variant_id: varRice,
      sku: 'RICE-JAS-5KG',
      product_name: 'Royal Jasmine Rice 5kg',
      movement_type: 'RESTOCK',
      quantity_delta: '40.000',
      reference_type: 'MANUAL',
      reference_id: '0193b6f1-0002-7000-8000-000000000002',
      oversell_flag: false,
      reason: 'Morning warehouse delivery batch #14',
      actor_name: 'Ama Osei',
      occurred_at_utc: '2026-12-11T08:15:00.000Z',
    },
  ];

  const alerts: InventoryReconciliationAlertDto[] = [
    {
      id: '0193b6f2-0001-7000-8000-000000000001',
      branch_id: branchAcc01,
      branch_code: 'ACC01',
      variant_id: varMilk,
      sku: 'MILK-IDEAL-160G',
      product_name: 'Ideal Evaporated Milk 160g',
      alert_type: 'OVERSELL',
      quantity_on_hand: '-3.000',
      status: 'OPEN',
      triggering_sale_id: '0193b6ee-aaaa-7000-8000-000000000002',
      triggering_receipt_number: 'ACC01-T02-20261211-0018',
      created_at_utc: '2026-12-11T18:52:05.000Z',
      resolved_at_utc: null,
    },
  ];

  const payments: PaymentRecordDto[] = [
    {
      id: '0193b6ec-0001-7000-8000-000000000001',
      sale_id: '0193b6ee-aaaa-7000-8000-000000000001',
      receipt_number: 'ACC01-T01-20261211-0042',
      method: 'MOMO',
      provider: 'hubtel',
      provider_ref: 'HUB-20261211-88921',
      status: 'confirmed',
      amount_minor: 32000,
      phone_masked: '024***8821',
      goods_released_override: false,
      goods_released_allowed: true,
      override_by: null,
      override_by_name: null,
      override_reason: null,
      reconciliation_status: 'RECONCILED',
      initiated_at_utc: '2026-12-11T18:30:02.000Z',
      confirmed_at_utc: '2026-12-11T18:30:18.000Z',
    },
    {
      id: '0193b6ec-0002-7000-8000-000000000002',
      sale_id: '0193b6ee-aaaa-7000-8000-000000000002',
      receipt_number: 'ACC01-T02-20261211-0018',
      method: 'MOMO',
      provider: 'simulator',
      provider_ref: 'SIM-20261211-4409',
      status: 'timed_out',
      amount_minor: 6000,
      phone_masked: '055***1904',
      goods_released_override: true,
      goods_released_allowed: true,
      override_by: staff[1]!.user_id,
      override_by_name: 'Ama Osei',
      override_reason: 'Customer presented MTN MoMo SMS Ref #9910421 during gateway delay',
      reconciliation_status: 'NEEDS_RECONCILIATION',
      initiated_at_utc: '2026-12-11T18:51:40.000Z',
      confirmed_at_utc: null,
    },
    {
      id: '0193b6ec-0003-7000-8000-000000000003',
      sale_id: '0193b6ee-aaaa-7000-8000-000000000003',
      receipt_number: 'ACC01-T01-20261211-0041',
      method: 'CASH',
      provider: null,
      provider_ref: null,
      status: 'confirmed',
      amount_minor: 14400,
      phone_masked: null,
      goods_released_override: false,
      goods_released_allowed: true,
      override_by: null,
      override_by_name: null,
      override_reason: null,
      reconciliation_status: 'NONE',
      initiated_at_utc: '2026-12-11T17:15:10.000Z',
      confirmed_at_utc: '2026-12-11T17:15:10.000Z',
    },
  ];

  const sales: SaleDetailDto[] = [
    {
      id: '0193b6ee-aaaa-7000-8000-000000000001',
      branch_id: branchAcc01,
      branch_code: 'ACC01',
      terminal_id: termT01,
      terminal_code: 'T01',
      cashier_name: 'Kofi Boateng',
      receipt_number: 'ACC01-T01-20261211-0042',
      terminal_seq: 42,
      prev_hash: '3f12a89c91e0b872a6e391b7c92a48ef014d9f1a68e2b921c3481a4b90d8e201',
      row_hash: '7c91f402a8d109c3b8e472f109a3c4d8e12f903a4b5c6d7e8f9a0b1c2d3e4f5a',
      status: 'COMPLETED',
      subtotal_minor: 32000,
      discount_minor: 0,
      net_minor: 27200,
      nhil_minor: 600,
      getfund_minor: 600,
      vat_minor: 3600,
      total_minor: 32000,
      oversell_warning: false,
      goods_released_allowed: true,
      fiscal_status: 'SIGNED',
      is_simulation: true,
      completed_at_utc: '2026-12-11T18:30:18.000Z',
      items: [
        {
          id: '0193b6ee-bbbb-7000-8000-000000000001',
          variant_id: varRice,
          sku: 'RICE-JAS-5KG',
          name: 'Royal Jasmine Rice 5kg',
          quantity: 2,
          unit_price_minor: 14400,
          line_total_minor: 28800,
        },
        {
          id: '0193b6ee-bbbb-7000-8000-000000000002',
          variant_id: varWater,
          sku: 'WTR-VOL-15L6',
          name: 'Voltic Mineral Water 1.5L (6-Pack)',
          quantity: 1,
          unit_price_minor: 3200,
          line_total_minor: 3200,
        },
      ],
      payments: [payments[0]!],
    },
    {
      id: '0193b6ee-aaaa-7000-8000-000000000002',
      branch_id: branchAcc01,
      branch_code: 'ACC01',
      terminal_id: termT02,
      terminal_code: 'T02',
      cashier_name: 'Kofi Boateng',
      receipt_number: 'ACC01-T02-20261211-0018',
      terminal_seq: 18,
      prev_hash: '012a98b7c6d5e4f30129a8b7c6d5e4f30129a8b7c6d5e4f30129a8b7c6d5e4f3',
      row_hash: '9e8d7c6b5a4f3e2d1c0b9a8f7e6d5c4b3a2f1e0d9c8b7a6f5e4d3c2b1a0f9e8d',
      status: 'COMPLETED',
      subtotal_minor: 6000,
      discount_minor: 0,
      net_minor: 5000,
      nhil_minor: 125,
      getfund_minor: 125,
      vat_minor: 750,
      total_minor: 6000,
      oversell_warning: true,
      goods_released_allowed: true,
      fiscal_status: 'PENDING',
      is_simulation: true,
      completed_at_utc: '2026-12-11T18:52:00.000Z',
      items: [
        {
          id: '0193b6ee-bbbb-7000-8000-000000000003',
          variant_id: varMilk,
          sku: 'MILK-IDEAL-160G',
          name: 'Ideal Evaporated Milk 160g',
          quantity: 4,
          unit_price_minor: 1500,
          line_total_minor: 6000,
        },
      ],
      payments: [payments[1]!],
    },
  ];

  const shifts: CashShiftSummaryDto[] = [
    {
      id: '0193b6e5-0001-7000-8000-000000000001',
      branch_id: branchAcc01,
      branch_code: 'ACC01',
      terminal_id: termT01,
      terminal_code: 'T01',
      cashier_id: staff[2]!.user_id,
      cashier_name: 'Kofi Boateng',
      opening_float: '500.00',
      cash_paid_out: '120.00',
      expected_cash: '3225.00',
      closing_cash: '3225.00',
      variance: '0.00',
      status: 'CLOSED',
      opened_at_utc: '2026-12-11T07:30:00.000Z',
      closed_at_utc: '2026-12-11T17:45:00.000Z',
    },
    {
      id: '0193b6e5-0002-7000-8000-000000000002',
      branch_id: branchAcc01,
      branch_code: 'ACC01',
      terminal_id: termT02,
      terminal_code: 'T02',
      cashier_id: staff[1]!.user_id,
      cashier_name: 'Ama Osei',
      opening_float: '300.00',
      cash_paid_out: '0.00',
      expected_cash: '1484.00',
      closing_cash: null,
      variance: null,
      status: 'OPEN',
      opened_at_utc: '2026-12-11T13:00:00.000Z',
      closed_at_utc: null,
    },
  ];

  const auditEvents: AuditEventDto[] = [
    {
      id: '0193b6fd-0001-7000-8000-000000000001',
      tenant_id: tenantId,
      branch_id: branchAcc01,
      terminal_id: termT02,
      actor_user_id: staff[1]!.user_id,
      actor_name: 'Ama Osei',
      action: 'OVERRIDE_RELEASE_BEFORE_MOMO_CONFIRM',
      entity_type: 'payment',
      entity_id: payments[1]!.id,
      metadata_json: {
        receipt_number: 'ACC01-T02-20261211-0018',
        override_reason: 'Customer presented MTN MoMo SMS Ref #9910421 during gateway delay',
      },
      occurred_at_utc: '2026-12-11T18:51:55.000Z',
    },
    {
      id: '0193b6fd-0002-7000-8000-000000000002',
      tenant_id: tenantId,
      branch_id: branchAcc01,
      terminal_id: termT01,
      actor_user_id: staff[0]!.user_id,
      actor_name: 'Kwame Mensah',
      action: 'ENTITLEMENT_SNAPSHOT_ISSUED',
      entity_type: 'terminal',
      entity_id: termT01,
      metadata_json: { monotonic_seq: 42, plan_code: 'retail-pro-gh' },
      occurred_at_utc: '2026-12-11T12:00:00.000Z',
    },
  ];

  const syncDevices: SyncDeviceStatusDto[] = [
    {
      terminal_id: termT01,
      terminal_code: 'T01',
      branch_code: 'ACC01',
      client_version: '1.2.0',
      compatibility_status: 'SUPPORTED',
      last_cursor: 'eyJzZXEiOjEwMjR9',
      last_sync_at_utc: '2026-12-11T18:58:00.000Z',
      pending_outbox_estimate: 0,
    },
    {
      terminal_id: termT02,
      terminal_code: 'T02',
      branch_code: 'ACC01',
      client_version: '1.1.4',
      compatibility_status: 'UPGRADE_RECOMMENDED',
      last_cursor: 'eyJzZXEiOjk5OH0=',
      last_sync_at_utc: '2026-12-11T18:41:12.000Z',
      pending_outbox_estimate: 1,
    },
  ];

  const syncConflicts: SyncConflictDto[] = [
    {
      id: '0193b6fa-0001-7000-8000-000000000001',
      terminal_id: termT02,
      terminal_code: 'T02',
      conflict_type: 'OVERSELL',
      entity_type: 'product_variant',
      entity_id: varMilk,
      detail: { sku: 'MILK-IDEAL-160G', resulting_qoh: -3, receipt_number: 'ACC01-T02-20261211-0018' },
      status: 'OPEN',
      created_at_utc: '2026-12-11T18:52:05.000Z',
    },
  ];

  const quarantineItems: SyncQuarantineItemDto[] = [
    {
      id: '0193b6fb-0001-7000-8000-000000000001',
      terminal_id: termT02,
      terminal_code: 'T02',
      operation_id: '0193b6ef-0009-7000-8000-000000000099',
      event_type: 'SALE_COMPLETED',
      failure_reason: 'TAX_CONFIG_NOT_FOUND: Offline sale referenced deprecated tax_config_id prior to sync',
      attempt_count: 3,
      status: 'QUARANTINED',
      payload_json: {
        receipt_number: 'ACC01-T02-20261211-0017',
        total_minor: 4800,
        terminal_secret: 'should-be-redacted-by-ui',
      },
      attempt_history: [
        {
          id: '0193b6fc-0001-7000-8000-000000000001',
          outbox_event_id: '0193b6ef-0009-7000-8000-000000000099',
          attempt_no: 1,
          status: 'FAILED',
          http_status: 422,
          error_code: 'TAX_CONFIG_NOT_FOUND',
          error_message: 'Unrecognized tax_configuration_id',
          attempted_at_utc: '2026-12-11T18:35:00.000Z',
        },
        {
          id: '0193b6fc-0002-7000-8000-000000000002',
          outbox_event_id: '0193b6ef-0009-7000-8000-000000000099',
          attempt_no: 2,
          status: 'QUARANTINED',
          http_status: 422,
          error_code: 'TAX_CONFIG_NOT_FOUND',
          error_message: 'Quarantined after semantic rejection',
          attempted_at_utc: '2026-12-11T18:36:00.000Z',
        },
      ],
      last_attempt_at_utc: '2026-12-11T18:36:00.000Z',
    },
  ];

  const plans: SubscriptionPlanDto[] = [
    {
      id: '0193b680-0001-7000-8000-000000000001',
      code: 'retail-starter-gh',
      name: 'Starter Shop (1 Branch)',
      currency: 'GHS',
      price_amount: '250.00',
      billing_interval: 'monthly',
      limits: { max_branches: 1, max_terminals: 2, max_users: 5 },
      features: { gra_evat_enabled: true, momo_enabled: true, woocommerce_sync: false },
    },
    {
      id: '0193b680-0002-7000-8000-000000000002',
      code: 'retail-pro-gh',
      name: 'Retail Pro Ghana',
      currency: 'GHS',
      price_amount: '550.00',
      billing_interval: 'monthly',
      limits: { max_branches: 3, max_terminals: 8, max_users: 20 },
      features: { gra_evat_enabled: true, momo_enabled: true, woocommerce_sync: true },
    },
  ];

  const subPayments: SubscriptionMomoPaymentDto[] = [
    {
      id: '0193b682-0001-7000-8000-000000000001',
      provider: 'hubtel',
      provider_ref: 'MOMO-SUB-202612-001',
      amount: '550.00',
      period_days: 30,
      status: 'RECONCILED',
      created_at_utc: '2026-12-01T09:10:00.000Z',
    },
  ];

  const subCurrent: SubscriptionCurrentDto = {
    subscription_id: '0193b681-0001-7000-8000-000000000001',
    status: 'active',
    plan_code: plans[1]!.code,
    plan_name: plans[1]!.name,
    limits: plans[1]!.limits,
    features: plans[1]!.features,
    current_period_start_utc: '2026-12-01T00:00:00.000Z',
    current_period_end_utc: '2026-12-31T23:59:59.000Z',
    grace_until_utc: '2027-01-07T23:59:59.000Z',
  };

  let snapshotSeq = 42;

  return async (input, init) => {
    const rawUrl = typeof input === 'string' ? input : input.toString();
    const url = new URL(rawUrl, 'http://localhost');
    const path = url.pathname.replace(/^\/api\/v1/, '');
    const method = (init?.method ?? 'GET').toUpperCase();
    const body = init?.body ? (JSON.parse(String(init.body)) as Record<string, unknown>) : {};

    if (path === '/auth/login' && method === 'POST') {
      const session: AuthSessionResponse = {
        access_token: 'demo.jwt.access.token',
        refresh_token: 'demo.opaque.refresh.token',
        token_type: 'bearer',
        expires_in_seconds: 900,
        user: {
          id: staff[0]!.user_id,
          email: staff[0]!.email,
          full_name: staff[0]!.full_name,
          phone: staff[0]!.phone,
          is_active: true,
        },
        tenant: {
          id: tenantId,
          slug: 'accra-central-mart',
          name: 'Accra Central Supermarket Ltd',
          country_code: 'GH',
          currency_code: 'GHS',
          tin: 'C0048192014',
          prices_include_tax: true,
          onboarding_status: 'completed',
        },
        roles: ['owner'],
        role: 'owner',
        permissions: [
          'reports:view',
          'catalogue:read',
          'catalogue:manage',
          'inventory:view',
          'inventory:adjust',
          'branches:manage',
          'terminals:manage',
          'users:manage',
          'sales:void',
          'sales:return',
          'shifts:manage',
          'momo:override',
          'audit:view',
          'sync:manage',
          'subscriptions:manage',
        ],
      };
      return jsonResponse(session);
    }

    if (path === '/auth/logout' && method === 'POST') {
      return jsonResponse({ logged_out: true });
    }

    if (path === '/reports/daily-summary' && method === 'GET') {
      const summary: DailyReportSummaryDto = {
        date: url.searchParams.get('date') || new Date().toISOString().slice(0, 10),
        currency: 'GHS',
        sales_count: 148,
        subtotal_minor: 1308000,
        discount_minor: 24000,
        net_minor: 1055000,
        nhil_minor: 25625,
        getfund_minor: 25625,
        vat_minor: 153750,
        gross_sales_minor: 1284000,
        voids_count: 2,
        voids_total_minor: 18000,
        returns_count: 1,
        returns_total_minor: 14400,
        net_collected_minor: 1269600,
        shift_cash_variance_minor: 0,
        tenders: [
          { method: 'CASH', status: 'confirmed', count: 96, amount_minor: 742000 },
          { method: 'MOMO', status: 'confirmed', count: 51, amount_minor: 512000 },
          { method: 'MOMO', status: 'timed_out', count: 1, amount_minor: 6000 },
        ],
      };
      return jsonResponse(summary);
    }

    if (path === '/shifts' && method === 'GET') {
      return jsonResponse(shifts);
    }

    if (path === '/products' && method === 'GET') {
      return jsonResponse(catalogueVariants);
    }

    if (path === '/products' && method === 'POST') {
      const unitPriceStr = String(body.unit_price ?? '0.00');
      const created: CatalogueVariantDto = {
        product_id: generateUuidV7(),
        variant_id: generateUuidV7(),
        sku: String(body.sku ?? 'SKU-NEW').toUpperCase(),
        barcodes: Array.isArray(body.barcodes) ? body.barcodes.map(String) : [],
        name: String(body.name ?? 'New Product'),
        variant_name: String(body.variant_name ?? body.name ?? 'Default'),
        category_name: categories.find((c) => c.id === body.category_id)?.name ?? null,
        unit_price: unitPriceStr,
        unit_price_minor: Math.round(Number(unitPriceStr) * 100),
        tax_class: (body.tax_class as CatalogueVariantDto['tax_class']) ?? 'standard',
        track_inventory: Boolean(body.track_inventory ?? true),
        status: 'active',
        version: 1,
        updated_at_utc: new Date().toISOString(),
      };
      catalogueVariants.unshift(created);
      return jsonResponse(created, 201);
    }

    if (path === '/categories' && method === 'GET') return jsonResponse(categories);
    if (path === '/categories' && method === 'POST') {
      const cat: CategoryDto = {
        id: generateUuidV7(),
        parent_id: null,
        name: String(body.name ?? 'Category'),
        sort_order: categories.length + 1,
        version: 1,
      };
      categories.push(cat);
      return jsonResponse(cat, 201);
    }

    if (path === '/barcodes' && method === 'POST') {
      const variantId = String(body.variant_id ?? '');
      const barcode = String(body.barcode ?? '');
      const v = catalogueVariants.find((item) => item.variant_id === variantId);
      if (v && !v.barcodes.includes(barcode)) v.barcodes.push(barcode);
      return jsonResponse({ barcode }, 201);
    }

    if (path === '/price-lists' && method === 'GET') return jsonResponse(priceLists);
    if (path === '/product-prices' && method === 'GET') return jsonResponse(productPrices);
    if (path === '/product-prices' && method === 'POST') {
      const variantId = String(body.variant_id ?? '');
      const variant = catalogueVariants.find((v) => v.variant_id === variantId);
      const priceList = priceLists.find((pl) => pl.id === body.price_list_id) ?? priceLists[0]!;
      const created: ProductPriceDto = {
        id: generateUuidV7(),
        price_list_id: priceList.id,
        price_list_name: priceList.name,
        variant_id: variantId,
        sku: variant?.sku ?? 'SKU',
        product_name: variant?.name ?? 'Product',
        unit_price: String(body.unit_price ?? '0.00'),
        effective_from_utc: String(body.effective_from_utc ?? new Date().toISOString()),
        effective_to_utc: body.effective_to_utc ? String(body.effective_to_utc) : null,
        version: 1,
      };
      productPrices.unshift(created);
      return jsonResponse(created, 201);
    }

    if (path === '/tax-configurations' && method === 'GET') return jsonResponse(taxConfigs);

    if (path === '/inventory/balances' && method === 'GET') {
      const negOnly = url.searchParams.get('negative_only') === 'true';
      return jsonResponse(negOnly ? stockBalances.filter((b) => b.negative_flag) : stockBalances);
    }

    if (path === '/inventory/movements' && method === 'GET') return jsonResponse(stockMovements);
    if (path === '/inventory/movements' && method === 'POST') {
      const branchId = String(body.branch_id ?? branchAcc01);
      const variantId = String(body.variant_id ?? varMilk);
      const deltaNum = Number(body.quantity_delta ?? 0);
      const bal = stockBalances.find((b) => b.branch_id === branchId && b.variant_id === variantId);
      let nextQoh = deltaNum;
      if (bal) {
        nextQoh = Number(bal.quantity_on_hand) + deltaNum;
        bal.quantity_on_hand = nextQoh.toFixed(3);
        bal.negative_flag = nextQoh < 0;
        bal.last_movement_at_utc = new Date().toISOString();
      }
      const movId = generateUuidV7();
      stockMovements.unshift({
        id: movId,
        branch_id: branchId,
        branch_code: branches.find((b) => b.id === branchId)?.code ?? 'ACC01',
        variant_id: variantId,
        sku: bal?.sku ?? 'SKU',
        product_name: bal?.product_name ?? 'Product',
        movement_type: (body.movement_type as StockMovementDto['movement_type']) ?? 'ADJUSTMENT',
        quantity_delta: deltaNum.toFixed(3),
        reference_type: 'MANUAL',
        reference_id: movId,
        oversell_flag: nextQoh < 0,
        reason: `${String(body.reason_code ?? 'ADJUSTMENT')}: ${String(body.notes ?? '')}`,
        actor_name: staff[0]!.full_name,
        occurred_at_utc: new Date().toISOString(),
      });
      return jsonResponse(
        {
          adjustment_id: generateUuidV7(),
          movement_id: movId,
          quantity_on_hand: nextQoh.toFixed(3),
          negative_flag: nextQoh < 0,
        },
        201,
      );
    }

    if (path === '/inventory/alerts' && method === 'GET') return jsonResponse(alerts);
    if (path.startsWith('/inventory/alerts/') && path.endsWith('/resolve') && method === 'POST') {
      const id = path.split('/')[3];
      const alert = alerts.find((a) => a.id === id);
      if (alert) {
        alert.status = 'RESOLVED';
        alert.resolved_at_utc = new Date().toISOString();
      }
      return jsonResponse({ id: alert?.id ?? id, status: 'RESOLVED' });
    }

    if (path === '/branches' && method === 'GET') return jsonResponse(branches);
    if (path === '/branches' && method === 'POST') {
      const b: BranchDto = {
        id: generateUuidV7(),
        code: String(body.code ?? 'BR02').toUpperCase(),
        name: String(body.name ?? 'New Branch'),
        address: body.address ? String(body.address) : null,
        phone: body.phone ? String(body.phone) : null,
        is_active: true,
      };
      branches.push(b);
      return jsonResponse(b, 201);
    }

    if (path === '/registers' && method === 'GET') return jsonResponse(registers);
    if (path === '/registers' && method === 'POST') {
      const r: RegisterDto = {
        id: generateUuidV7(),
        branch_id: String(body.branch_id ?? branchAcc01),
        code: String(body.code ?? 'REG-03'),
        name: String(body.name ?? 'New Register'),
        is_active: true,
      };
      registers.push(r);
      return jsonResponse(r, 201);
    }

    if (path === '/terminals' && method === 'GET') return jsonResponse(terminals);
    if (path === '/terminals/register' && method === 'POST') {
      const branch = branches.find((b) => b.id === body.branch_id) ?? branches[0]!;
      const reg = registers.find((r) => r.id === body.register_id) ?? registers[0]!;
      const code = String(body.terminal_code ?? 'T03').toUpperCase();
      const termId = generateUuidV7();
      const prefix = `esm_${code.toLowerCase()}_9f1c`;
      terminals.push({
        id: termId,
        branch_id: branch.id,
        branch_code: branch.code,
        register_id: reg.id,
        register_code: reg.code,
        code,
        device_name: body.device_name ? String(body.device_name) : null,
        status: 'active',
        min_supported_version: '1.0.0',
        last_seen_at_utc: null,
        key_prefix: prefix,
      });
      return jsonResponse(
        {
          terminal_id: termId,
          terminal_code: code,
          branch_id: branch.id,
          branch_code: branch.code,
          register_id: reg.id,
          key_prefix: prefix,
          terminal_secret: `${prefix}_demo_once_${generateUuidV7().slice(0, 12)}`,
        },
        201,
      );
    }

    if (path.startsWith('/terminals/') && path.endsWith('/rotate-secret') && method === 'POST') {
      const id = path.split('/')[2] ?? '';
      const term = terminals.find((t) => t.id === id) ?? terminals[0]!;
      const prefix = `esm_${term.code.toLowerCase()}_${Date.now().toString(16).slice(-4)}`;
      term.key_prefix = prefix;
      return jsonResponse({
        terminal_id: term.id,
        terminal_secret: `${prefix}_rotated_${generateUuidV7().slice(0, 12)}`,
      });
    }

    if (path.startsWith('/terminals/') && path.endsWith('/revoke') && method === 'POST') {
      const id = path.split('/')[2];
      const term = terminals.find((t) => t.id === id) ?? terminals[0]!;
      term.status = 'revoked';
      return jsonResponse(term);
    }

    if (path === '/users' && method === 'GET') return jsonResponse(staff);
    if (path === '/users' && method === 'POST') {
      const member: StaffMemberDto = {
        membership_id: generateUuidV7(),
        user_id: generateUuidV7(),
        email: String(body.email ?? ''),
        full_name: String(body.full_name ?? 'New Staff'),
        phone: body.phone ? String(body.phone) : null,
        roles: [(body.role as StaffMemberDto['roles'][number]) ?? 'cashier'],
        branch_id: body.branch_id ? String(body.branch_id) : null,
        status: 'active',
        has_pin: Boolean(body.pin),
        pin_version: 1,
      };
      staff.push(member);
      return jsonResponse(member, 201);
    }

    if (path.startsWith('/users/') && method === 'PATCH') {
      const userId = path.split('/')[2];
      const member = staff.find((s) => s.user_id === userId) ?? staff[0]!;
      if (body.status) {
        member.status = body.status as StaffMemberDto['status'];
      }
      if (body.pin) {
        member.has_pin = true;
        member.pin_version += 1;
      }
      return jsonResponse({
        user_id: member.user_id,
        status: member.status,
        pin_version: member.pin_version,
      });
    }

    if (path === '/sales' && method === 'GET') return jsonResponse(sales);
    if (path.startsWith('/sales/') && method === 'GET') {
      const id = path.split('/')[2];
      const found = sales.find((s) => s.id === id);
      return found ? jsonResponse(found) : jsonResponse({ ok: false, error: { code: 'SALE_NOT_FOUND', message: 'Not found', request_id: generateUuidV7() } }, 404);
    }

    if (path.startsWith('/sales/') && path.endsWith('/void') && method === 'POST') {
      const id = path.split('/')[2];
      const sale = sales.find((s) => s.id === id);
      if (sale) {
        sale.status = 'VOIDED';
        auditEvents.unshift({
          id: generateUuidV7(),
          tenant_id: tenantId,
          branch_id: sale.branch_id ?? branchAcc01,
          terminal_id: sale.terminal_id ?? termT01,
          actor_user_id: staff[0]!.user_id,
          actor_name: staff[0]!.full_name,
          action: 'SALE_VOIDED',
          entity_type: 'sale',
          entity_id: sale.id,
          metadata_json: { receipt_number: sale.receipt_number, reason: body.reason },
          occurred_at_utc: new Date().toISOString(),
        });
      }
      return jsonResponse({ void_id: generateUuidV7(), sale_id: sale?.id ?? id, status: 'VOIDED' });
    }

    if (path.startsWith('/sales/') && path.endsWith('/returns') && method === 'POST') {
      const id = path.split('/')[2];
      const sale = sales.find((s) => s.id === id);
      if (sale) sale.status = 'PARTIALLY_RETURNED';
      return jsonResponse(
        {
          credit_note_number: `CN-${sale?.branch_code ?? 'ACC01'}-${sale?.terminal_code ?? 'T01'}-20261211-0001`,
          total_refund_minor: 14400,
        },
        201,
      );
    }

    if (path === '/payments' && method === 'GET') return jsonResponse(payments);
    if (path.startsWith('/payments/') && path.endsWith('/status') && method === 'GET') {
      const id = path.split('/')[2];
      const p = payments.find((item) => item.id === id);
      if (p && p.status === 'timed_out') {
        p.status = 'confirmed';
        p.confirmed_at_utc = new Date().toISOString();
      }
      return jsonResponse(p ?? payments[0]);
    }

    if (path.startsWith('/payments/') && path.endsWith('/reconcile') && method === 'POST') {
      const id = path.split('/')[2];
      const p = payments.find((item) => item.id === id);
      if (p) {
        p.reconciliation_status = (body.status as PaymentRecordDto['reconciliation_status']) ?? 'RECONCILED';
      }
      return jsonResponse(p ?? payments[0]);
    }

    if (path === '/audit/events' && method === 'GET') return jsonResponse(auditEvents);

    if (path === '/sync/devices' && method === 'GET') return jsonResponse(syncDevices);
    if (path === '/sync/conflicts' && method === 'GET') return jsonResponse(syncConflicts);
    if (path.startsWith('/sync/conflicts/') && path.endsWith('/resolve') && method === 'POST') {
      const id = path.split('/')[3];
      const c = syncConflicts.find((item) => item.id === id);
      if (c) c.status = 'RESOLVED';
      return jsonResponse({ id: c?.id ?? id, status: 'RESOLVED' });
    }

    if (path === '/sync/quarantine' && method === 'GET') return jsonResponse(quarantineItems);
    if (path.startsWith('/sync/quarantine/') && path.endsWith('/retry') && method === 'POST') {
      const opId = path.split('/')[3];
      const q = quarantineItems.find((item) => item.operation_id === opId);
      if (q) {
        q.status = 'RETRY_PENDING';
        q.attempt_count += 1;
        q.attempt_history.push({
          id: generateUuidV7(),
          outbox_event_id: q.operation_id,
          attempt_no: q.attempt_count,
          status: 'PENDING',
          http_status: null,
          error_code: null,
          error_message: 'Queued for manual controlled retry by admin',
          attempted_at_utc: new Date().toISOString(),
        });
      }
      return jsonResponse(q ?? quarantineItems[0]);
    }

    if (path === '/onboarding/state' && method === 'GET') {
      return jsonResponse({
        onboarding_status: 'completed',
        onboarding_current_step: 'ready_to_sell',
        onboarding_completed_steps: [
          'business_profile',
          'operations_tax',
          'first_branch',
          'register_terminal',
          'team_setup',
          'products_setup',
          'opening_stock',
          'ready_to_sell',
        ],
        onboarding_completed_at_utc: '2026-12-01T10:00:00.000Z',
        inventory_tracking_enabled: true,
        readiness: {
          business_ready: true,
          operations_ready: true,
          branch_ready: true,
          terminal_created: true,
          terminal_paired: true,
          terminal_synced: true,
          terminal_ready: true,
          team_ready: true,
          products_ready: true,
          stock_ready: true,
          inventory_tracking_enabled: true,
          ready_to_sell: true,
          last_terminal_sync_at_utc: '2026-12-11T18:58:00.000Z',
          counts: {
            branches: branches.length,
            registers: registers.length,
            terminals: terminals.length,
            paired_terminals: terminals.length,
            synced_terminals: terminals.length,
            staff_with_pin: staff.filter((s) => s.has_pin).length,
            products: catalogueVariants.length,
            stock_movements: 12,
          },
        },
      });
    }

    if (path === '/subscriptions/current' && method === 'GET') return jsonResponse(subCurrent);
    if (path === '/subscriptions/plans' && method === 'GET') return jsonResponse(plans);
    if (path === '/subscriptions/momo-payments' && method === 'GET') return jsonResponse(subPayments);
    if (path === '/subscriptions/momo-payments' && method === 'POST') {
      const payId = generateUuidV7();
      const created: SubscriptionMomoPaymentDto = {
        id: payId,
        provider: String(body.provider ?? 'hubtel'),
        provider_ref: String(body.provider_ref ?? 'MOMO-REF'),
        amount: String(body.amount ?? '550.00'),
        period_days: Number(body.period_days ?? 30),
        status: 'PENDING_RECONCILIATION',
        created_at_utc: new Date().toISOString(),
      };
      subPayments.unshift(created);
      return jsonResponse(
        {
          payment_id: payId,
          status: created.status,
          provider_ref: created.provider_ref,
          period_days: created.period_days,
        },
        201,
      );
    }

    if (path.startsWith('/subscriptions/momo-payments/') && path.endsWith('/reconcile') && method === 'POST') {
      const payId = path.split('/')[3];
      const target = subPayments.find((p) => p.id === payId);
      if (target) {
        target.status = 'RECONCILED';
        const currentEnd = Date.parse(subCurrent.current_period_end_utc);
        const extended = new Date(currentEnd + target.period_days * 86_400_000).toISOString();
        subCurrent.current_period_end_utc = extended;
        subCurrent.grace_until_utc = new Date(Date.parse(extended) + 7 * 86_400_000).toISOString();
        subCurrent.status = 'active';
      }
      return jsonResponse({
        payment_id: target?.id ?? payId,
        payment_status: 'RECONCILED',
        subscription_status: subCurrent.status,
        current_period_end_utc: subCurrent.current_period_end_utc,
      });
    }

    if (path === '/entitlements/snapshot/issue' && method === 'POST') {
      snapshotSeq += 1;
      const now = new Date();
      const grace = new Date(now.getTime() + 7 * 86_400_000);
      const snapshot: EntitlementSnapshotEnvelope = {
        schema_version: 1,
        key_id: 'esisama-entitlement-ed25519-v1',
        payload: {
          tenant_id: tenantId,
          terminal_id: String(body.terminal_id ?? termT01),
          subscription_status: subCurrent.status,
          plan_code: subCurrent.plan_code,
          limits: subCurrent.limits,
          features: subCurrent.features,
          monotonic_seq: snapshotSeq,
          issued_at_utc: now.toISOString(),
          grace_expires_at_utc: grace.toISOString(),
          revoked_user_ids: staff.filter((s) => s.status === 'revoked').map((s) => s.user_id),
        },
        signature_b64: 'ZGVtb19lZDI1NTE5X3NpZ25hdHVyZV9mb3JfdWlfcHJldmlld19vbmx5X3JlcGxhY2VkX2J5X2FwaQ==',
      };
      return jsonResponse(snapshot);
    }

    return jsonResponse(
      { ok: false, error: { code: 'NOT_FOUND', message: `Demo route ${method} ${path} not mocked`, request_id: generateUuidV7() } },
      404,
    );
  };
}
