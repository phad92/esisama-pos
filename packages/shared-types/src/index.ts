export const RECEIPT_CURRENCY_LABEL = 'GHS' as const;

export type DrawerPin = 'pin2' | 'pin5';

export type ScannerMode = 'keyboard-wedge' | 'usb-com' | 'hid-pos';

export type CashierRole = 'cashier' | 'supervisor' | 'admin';

export type TenantRole = CashierRole | 'manager' | 'owner';

export type FiscalStatus = 'PENDING' | 'SIGNED' | 'FAILED';

export type SyncStatus = 'PENDING' | 'SYNCED' | 'FAILED';

export type OutboxStatus =
  | 'PENDING'
  | 'PROCESSING'
  | 'COMPLETED'
  | 'FAILED'
  | 'QUARANTINED';

export type PaymentMethod = 'CASH' | 'MOMO';

export type MomoPaymentStatus =
  | 'pending'
  | 'confirmed'
  | 'failed'
  | 'timed_out'
  | 'reversed';

export type PaymentProviderId = 'simulator' | 'hubtel' | 'paystack';

export type SubscriptionStatus =
  | 'trialing'
  | 'active'
  | 'past_due'
  | 'grace_period'
  | 'suspended'
  | 'cancelled'
  | 'expired';

export type ConflictType = 'OVERSELL' | 'TOTAL_MISMATCH' | 'VERSION_STALE';

export type ConflictStatus = 'NEEDS_PHYSICAL_AUDIT' | 'OPEN' | 'RESOLVED';

export type TaxClass = 'standard' | 'zero-rate' | 'exempt';

export type StockMovementType =
  | 'SALE_DEDUCTION'
  | 'RETURN_RESTOCK'
  | 'VOID_REVERSAL'
  | 'RESTOCK'
  | 'ADJUSTMENT'
  | 'DAMAGED'
  | 'EXPIRED'
  | 'TRANSFER_IN'
  | 'TRANSFER_OUT'
  | 'STOCK_COUNT_RECONCILIATION';

export const OFFLINE_GRACE_WINDOW_HOURS = 168 as const; // 7 days (ADR-007)

export const ESCPOS_COMMANDS = {
  INIT: '\x1b\x40',
  DRAWER_PIN_2: '\x1b\x70\x00\x19\xfa',
  DRAWER_PIN_5: '\x1b\x70\x01\x19\xfa',
  FEED_AND_CUT: '\x1d\x56\x42\x00',
} as const;
