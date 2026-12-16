import crypto from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import { generateUuidv7 } from './uuidv7.js';

export const DEFAULT_TAX_CONFIG_ID = '0193b6a0-0001-7000-8000-000000000001';

export interface SqliteMigration {
  version: number;
  name: string;
  up: (db: DatabaseSync) => void;
}

export class MigrationFailedError extends Error {
  constructor(
    public readonly version: number,
    public readonly migrationName: string,
    public readonly backupPath: string | null,
    cause: unknown,
  ) {
    const detail = cause instanceof Error ? cause.message : String(cause);
    super(
      `SQLite migration v${version} (${migrationName}) failed: ${detail}` +
        (backupPath ? `. Pre-migration backup preserved at: ${backupPath}` : ''),
    );
    this.name = 'MigrationFailedError';
  }
}

export interface UpdateGateStatus {
  allowed: boolean;
  reason: string | null;
  openShiftCount: number;
  pendingOutboxCount: number;
  unsyncedSalesCount: number;
}

const BASELINE_SCHEMA_SQL = `
CREATE TABLE IF NOT EXISTS terminal_identity (
  singleton_id INTEGER PRIMARY KEY CHECK (singleton_id = 1),
  tenant_id TEXT NOT NULL,
  branch_id TEXT NOT NULL,
  branch_code TEXT NOT NULL,
  register_id TEXT NOT NULL,
  terminal_id TEXT NOT NULL,
  terminal_code TEXT NOT NULL,
  registered_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS entitlement_snapshots (
  id TEXT PRIMARY KEY,
  monotonic_seq INTEGER NOT NULL UNIQUE,
  key_id TEXT NOT NULL,
  payload_json TEXT NOT NULL,
  signature_b64 TEXT NOT NULL,
  subscription_status TEXT NOT NULL,
  issued_at_utc TEXT NOT NULL,
  grace_expires_at_utc TEXT NOT NULL,
  verified_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cached_cashiers (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  surname TEXT NOT NULL DEFAULT '',
  othernames TEXT NOT NULL DEFAULT '',
  phone TEXT NOT NULL DEFAULT '',
  offline_verifier TEXT NOT NULL,
  salt TEXT NOT NULL,
  pin_version INTEGER NOT NULL DEFAULT 1,
  role TEXT NOT NULL CHECK (role IN ('cashier', 'supervisor', 'admin', 'manager', 'owner')),
  status TEXT NOT NULL CHECK (status IN ('active', 'revoked')),
  failed_attempts INTEGER NOT NULL DEFAULT 0,
  locked_until TEXT DEFAULT NULL,
  cached_at TEXT NOT NULL,
  expires_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS local_tax_configurations (
  id TEXT PRIMARY KEY,
  jurisdiction TEXT NOT NULL DEFAULT 'GH',
  code TEXT NOT NULL,
  name TEXT NOT NULL,
  vat_rate_bps INTEGER NOT NULL,
  nhil_rate_bps INTEGER NOT NULL,
  getfund_rate_bps INTEGER NOT NULL,
  effective_from_utc TEXT NOT NULL,
  effective_to_utc TEXT DEFAULT NULL,
  is_active INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS local_products (
  variant_id TEXT PRIMARY KEY,
  product_id TEXT NOT NULL,
  sku TEXT NOT NULL DEFAULT '',
  barcode TEXT NOT NULL DEFAULT '',
  name TEXT NOT NULL,
  category TEXT NOT NULL DEFAULT '',
  image_url TEXT DEFAULT NULL,
  unit_price_minor INTEGER NOT NULL,
  tax_class TEXT NOT NULL DEFAULT 'standard' CHECK (tax_class IN ('standard', 'zero-rate', 'exempt')),
  track_inventory INTEGER NOT NULL DEFAULT 1,
  status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'draft', 'archived')),
  version INTEGER NOT NULL DEFAULT 1,
  updated_at_utc TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_local_products_product ON local_products (product_id);
CREATE INDEX IF NOT EXISTS idx_local_products_barcode ON local_products (barcode);
CREATE INDEX IF NOT EXISTS idx_local_products_sku ON local_products (sku);

CREATE TABLE IF NOT EXISTS local_product_barcodes (
  id TEXT PRIMARY KEY,
  variant_id TEXT NOT NULL REFERENCES local_products(variant_id) ON DELETE CASCADE,
  barcode TEXT NOT NULL UNIQUE,
  is_primary INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_local_product_barcodes_variant ON local_product_barcodes (variant_id);

CREATE TABLE IF NOT EXISTS local_stock_balances (
  variant_id TEXT PRIMARY KEY,
  quantity_on_hand INTEGER NOT NULL DEFAULT 0,
  negative_flag INTEGER NOT NULL DEFAULT 0,
  updated_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS local_stock_movements (
  id TEXT PRIMARY KEY,
  branch_id TEXT NOT NULL,
  variant_id TEXT NOT NULL,
  movement_type TEXT NOT NULL,
  quantity_delta INTEGER NOT NULL,
  previous_qty INTEGER NOT NULL,
  new_qty INTEGER NOT NULL,
  reference_type TEXT NOT NULL,
  reference_id TEXT NOT NULL,
  oversell_flag INTEGER NOT NULL DEFAULT 0,
  reason TEXT NOT NULL,
  actor_id TEXT NOT NULL,
  occurred_at_utc TEXT NOT NULL,
  sync_status TEXT NOT NULL DEFAULT 'PENDING'
);

CREATE INDEX IF NOT EXISTS idx_stock_movements_variant ON local_stock_movements (variant_id, occurred_at_utc DESC);

CREATE TABLE IF NOT EXISTS local_sequences (
  sequence_key TEXT PRIMARY KEY,
  current_value INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS local_shifts (
  id TEXT PRIMARY KEY,
  tenant_id TEXT NOT NULL DEFAULT '0193b6b0-0001-7000-8000-000000000001',
  branch_id TEXT NOT NULL DEFAULT '0193b6d0-0001-7000-8000-000000000001',
  register_id TEXT NOT NULL DEFAULT '0193b6d1-0001-7000-8000-000000000001',
  terminal_id TEXT NOT NULL,
  cashier_id TEXT NOT NULL,
  opening_float_minor INTEGER NOT NULL DEFAULT 0,
  cash_paid_in_minor INTEGER NOT NULL DEFAULT 0,
  cash_paid_out_minor INTEGER NOT NULL DEFAULT 0,
  cash_dropped_minor INTEGER NOT NULL DEFAULT 0,
  expected_cash_minor INTEGER DEFAULT NULL,
  closing_cash_minor INTEGER DEFAULT NULL,
  variance_minor INTEGER DEFAULT NULL,
  opened_at TEXT NOT NULL,
  closed_at TEXT DEFAULT NULL,
  sync_status TEXT NOT NULL DEFAULT 'PENDING'
);

CREATE TABLE IF NOT EXISTS local_cash_movements (
  id TEXT PRIMARY KEY,
  shift_id TEXT NOT NULL REFERENCES local_shifts(id) ON DELETE CASCADE,
  movement_type TEXT NOT NULL CHECK (movement_type IN ('PAID_IN', 'PAID_OUT', 'DROP')),
  amount_minor INTEGER NOT NULL,
  reason TEXT NOT NULL,
  actor_id TEXT NOT NULL,
  supervisor_id TEXT DEFAULT NULL,
  occurred_at_utc TEXT NOT NULL,
  sync_status TEXT NOT NULL DEFAULT 'PENDING'
);

CREATE INDEX IF NOT EXISTS idx_cash_movements_shift ON local_cash_movements (shift_id, occurred_at_utc DESC);

CREATE TABLE IF NOT EXISTS local_sales (
  id TEXT PRIMARY KEY,
  tenant_id TEXT NOT NULL,
  branch_id TEXT NOT NULL,
  register_id TEXT NOT NULL,
  terminal_id TEXT NOT NULL,
  shift_id TEXT NOT NULL,
  cashier_id TEXT NOT NULL,
  receipt_seq INTEGER NOT NULL UNIQUE,
  receipt_number TEXT NOT NULL UNIQUE,
  prev_hash TEXT NOT NULL,
  row_hash TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'COMPLETED' CHECK (status IN ('COMPLETED', 'VOIDED', 'PARTIALLY_RETURNED', 'RETURNED')),
  currency TEXT NOT NULL DEFAULT 'GHS',
  tax_configuration_id TEXT NOT NULL,
  prices_include_tax INTEGER NOT NULL DEFAULT 1,
  subtotal_minor INTEGER NOT NULL,
  discount_minor INTEGER NOT NULL DEFAULT 0,
  net_minor INTEGER NOT NULL,
  nhil_minor INTEGER NOT NULL,
  getfund_minor INTEGER NOT NULL,
  vat_minor INTEGER NOT NULL,
  total_minor INTEGER NOT NULL,
  oversell_warning INTEGER NOT NULL DEFAULT 0,
  buyer_name TEXT DEFAULT NULL,
  buyer_tin TEXT DEFAULT NULL,
  fiscal_status TEXT NOT NULL DEFAULT 'PENDING',
  fiscal_sdc_id TEXT DEFAULT NULL,
  fiscal_qr TEXT DEFAULT NULL,
  is_simulation INTEGER NOT NULL DEFAULT 0,
  sync_status TEXT NOT NULL DEFAULT 'PENDING',
  created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_local_sales_created_at ON local_sales (created_at DESC);

CREATE TABLE IF NOT EXISTS local_sale_items (
  id TEXT PRIMARY KEY,
  sale_id TEXT NOT NULL REFERENCES local_sales(id) ON DELETE CASCADE,
  line_index INTEGER NOT NULL,
  product_id TEXT NOT NULL,
  variant_id TEXT NOT NULL,
  sku_snapshot TEXT NOT NULL,
  name_snapshot TEXT NOT NULL,
  tax_class TEXT NOT NULL DEFAULT 'standard',
  quantity INTEGER NOT NULL,
  unit_price_minor INTEGER NOT NULL,
  subtotal_minor INTEGER NOT NULL,
  line_discount_minor INTEGER NOT NULL DEFAULT 0,
  apportioned_order_discount_minor INTEGER NOT NULL DEFAULT 0,
  net_minor INTEGER NOT NULL,
  nhil_minor INTEGER NOT NULL,
  getfund_minor INTEGER NOT NULL,
  vat_minor INTEGER NOT NULL,
  line_total_minor INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_sale_items_sale ON local_sale_items (sale_id, line_index);

CREATE TABLE IF NOT EXISTS local_payments (
  id TEXT PRIMARY KEY,
  sale_id TEXT NOT NULL REFERENCES local_sales(id) ON DELETE CASCADE,
  method TEXT NOT NULL CHECK (method IN ('CASH', 'MOMO')),
  provider TEXT DEFAULT NULL,
  provider_ref TEXT DEFAULT NULL,
  status TEXT NOT NULL DEFAULT 'confirmed' CHECK (status IN ('pending', 'confirmed', 'failed', 'timed_out', 'reversed')),
  amount_minor INTEGER NOT NULL,
  received_minor INTEGER NOT NULL,
  change_minor INTEGER NOT NULL,
  phone_masked TEXT DEFAULT NULL,
  goods_released_override INTEGER NOT NULL DEFAULT 0,
  override_by TEXT DEFAULT NULL,
  override_reason TEXT DEFAULT NULL,
  idempotency_key TEXT NOT NULL,
  initiated_at_utc TEXT NOT NULL,
  confirmed_at_utc TEXT DEFAULT NULL
);

CREATE INDEX IF NOT EXISTS idx_local_payments_sale ON local_payments (sale_id);

CREATE TABLE IF NOT EXISTS local_returns (
  id TEXT PRIMARY KEY,
  sale_id TEXT NOT NULL REFERENCES local_sales(id),
  branch_id TEXT NOT NULL,
  terminal_id TEXT NOT NULL,
  credit_note_number TEXT NOT NULL UNIQUE,
  reason TEXT NOT NULL,
  actor_id TEXT NOT NULL,
  approved_by TEXT DEFAULT NULL,
  net_minor INTEGER NOT NULL,
  nhil_minor INTEGER NOT NULL,
  getfund_minor INTEGER NOT NULL,
  vat_minor INTEGER NOT NULL,
  total_refund_minor INTEGER NOT NULL,
  restock INTEGER NOT NULL DEFAULT 1,
  fiscal_status TEXT NOT NULL DEFAULT 'PENDING',
  fiscal_sdc_id TEXT DEFAULT NULL,
  fiscal_qr TEXT DEFAULT NULL,
  created_at_utc TEXT NOT NULL,
  sync_status TEXT NOT NULL DEFAULT 'PENDING'
);

CREATE TABLE IF NOT EXISTS local_return_items (
  id TEXT PRIMARY KEY,
  return_id TEXT NOT NULL REFERENCES local_returns(id) ON DELETE CASCADE,
  sale_item_id TEXT NOT NULL REFERENCES local_sale_items(id),
  variant_id TEXT NOT NULL,
  quantity INTEGER NOT NULL,
  net_minor INTEGER NOT NULL,
  nhil_minor INTEGER NOT NULL,
  getfund_minor INTEGER NOT NULL,
  vat_minor INTEGER NOT NULL,
  line_total_minor INTEGER NOT NULL,
  restock INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS local_voids (
  id TEXT PRIMARY KEY,
  sale_id TEXT NOT NULL UNIQUE REFERENCES local_sales(id),
  reason TEXT NOT NULL,
  actor_id TEXT NOT NULL,
  approved_by TEXT NOT NULL,
  created_at_utc TEXT NOT NULL,
  sync_status TEXT NOT NULL DEFAULT 'PENDING'
);

CREATE TABLE IF NOT EXISTS outbox_events (
  id TEXT PRIMARY KEY,
  idempotency_key TEXT NOT NULL UNIQUE,
  event_type TEXT NOT NULL,
  event_schema_version INTEGER NOT NULL DEFAULT 1,
  aggregate_id TEXT NOT NULL,
  payload TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING', 'PROCESSING', 'COMPLETED', 'FAILED', 'QUARANTINED')),
  attempts INTEGER NOT NULL DEFAULT 0,
  next_attempt_at TEXT NOT NULL,
  locked_until TEXT DEFAULT NULL,
  last_error TEXT DEFAULT NULL,
  created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_outbox_pending ON outbox_events (status, next_attempt_at);

CREATE TABLE IF NOT EXISTS outbox_attempts (
  id TEXT PRIMARY KEY,
  outbox_event_id TEXT NOT NULL REFERENCES outbox_events(id) ON DELETE CASCADE,
  attempt_no INTEGER NOT NULL,
  status TEXT NOT NULL,
  http_status INTEGER DEFAULT NULL,
  error_code TEXT DEFAULT NULL,
  error_message TEXT DEFAULT NULL,
  attempted_at_utc TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_outbox_attempts_event ON outbox_attempts (outbox_event_id, attempt_no);

CREATE TABLE IF NOT EXISTS sync_cursors (
  stream_name TEXT PRIMARY KEY,
  last_cursor TEXT NOT NULL,
  last_success_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS local_settings (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS local_audit_logs (
  id TEXT PRIMARY KEY,
  actor_id TEXT NOT NULL,
  action TEXT NOT NULL,
  payload TEXT DEFAULT NULL,
  created_at TEXT NOT NULL,
  sync_status TEXT NOT NULL DEFAULT 'PENDING'
);

CREATE INDEX IF NOT EXISTS idx_audit_logs_created ON local_audit_logs (created_at DESC);

CREATE TABLE IF NOT EXISTS fiscal_audit_logs (
  id TEXT PRIMARY KEY,
  sale_id TEXT NOT NULL,
  event_type TEXT NOT NULL,
  sdc_id TEXT DEFAULT NULL,
  qr_payload TEXT DEFAULT NULL,
  is_simulation INTEGER NOT NULL DEFAULT 0,
  error_message TEXT DEFAULT NULL,
  created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_fiscal_audit_sale ON fiscal_audit_logs (sale_id);

CREATE TABLE IF NOT EXISTS fiscal_submissions (
  id TEXT PRIMARY KEY,
  submission_ref TEXT NOT NULL UNIQUE,
  document_type TEXT NOT NULL CHECK (document_type IN ('INVOICE', 'CREDIT_NOTE')),
  aggregate_id TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('PENDING', 'SUBMITTING', 'UNKNOWN', 'SIGNED', 'FAILED', 'REQUIRES_RECONCILIATION')),
  sdc_id TEXT DEFAULT NULL,
  qr_payload TEXT DEFAULT NULL,
  is_simulation INTEGER NOT NULL DEFAULT 0,
  error_message TEXT DEFAULT NULL,
  updated_at TEXT NOT NULL,
  created_at TEXT NOT NULL
);
`;

function ensureSingleOpenShiftIndex(db: DatabaseSync): void {
  const duplicateTerminals = db
    .prepare(
      `SELECT terminal_id
       FROM local_shifts
       WHERE closed_at IS NULL
       GROUP BY terminal_id
       HAVING COUNT(*) > 1`,
    )
    .all() as Array<{ terminal_id: string }>;

  if (duplicateTerminals.length === 0) {
    db.exec(`
      CREATE UNIQUE INDEX IF NOT EXISTS idx_one_open_shift_per_terminal
        ON local_shifts (terminal_id)
        WHERE closed_at IS NULL;
    `);
  } else {
    for (const row of duplicateTerminals) {
      const shiftRows = db
        .prepare('SELECT id FROM local_shifts WHERE terminal_id = ? AND closed_at IS NULL ORDER BY opened_at ASC')
        .all(row.terminal_id) as Array<{ id: string }>;
      db.prepare(
        `INSERT INTO local_audit_logs (id, actor_id, action, payload, created_at)
         VALUES (?, 'system', 'MIGRATION_DUPLICATE_OPEN_SHIFTS', ?, ?)`,
      ).run(
        generateUuidv7(),
        JSON.stringify({ terminalId: row.terminal_id, shiftIds: shiftRows.map((s) => s.id) }),
        new Date().toISOString(),
      );
    }
  }
}

export const CORE_MIGRATIONS: SqliteMigration[] = [
  {
    version: 1,
    name: '001_esisama_baseline',
    up: (db) => {
      db.exec(BASELINE_SCHEMA_SQL);
      db.prepare(
        `INSERT OR IGNORE INTO local_tax_configurations (
          id, jurisdiction, code, name, vat_rate_bps, nhil_rate_bps, getfund_rate_bps, effective_from_utc, effective_to_utc, is_active
        ) VALUES (?, 'GH', 'GH_ACT_1151_2026', 'Ghana Act 1151 Standard (VAT 15%, NHIL 2.5%, GETFund 2.5%)', 1500, 250, 250, '2026-01-01T00:00:00.000Z', NULL, 1)`,
      ).run(DEFAULT_TAX_CONFIG_ID);
    },
  },
  {
    version: 2,
    name: '002_shift_integrity_and_indexes',
    up: (db) => {
      ensureSingleOpenShiftIndex(db);
      db.exec(`
        CREATE INDEX IF NOT EXISTS idx_local_sales_shift ON local_sales (shift_id, status);
        CREATE INDEX IF NOT EXISTS idx_local_returns_sale ON local_returns (sale_id);
      `);
    },
  },
];

function computeMigrationChecksum(m: SqliteMigration): string {
  return crypto
    .createHash('sha256')
    .update(`${m.version}:${m.name}:${m.up.toString()}`)
    .digest('hex')
    .slice(0, 16);
}

/**
 * Takes an automatic VACUUM INTO snapshot before applying migrations to an existing DB.
 */
export function createPreMigrationBackup(
  db: DatabaseSync,
  dbPath: string,
  fromVersion: number,
  backupDir?: string,
): string | null {
  if (dbPath === ':memory:' || dbPath.startsWith('file::memory:')) {
    return null;
  }
  const targetDir = backupDir ?? path.join(path.dirname(dbPath), 'pre-migration-backups');
  fs.mkdirSync(targetDir, { recursive: true });
  const stamp = new Date().toISOString().replace(/[:.]/g, '-');
  const destPath = path.join(targetDir, `pre-migration-v${fromVersion}-${stamp}.sqlite`);
  const escaped = destPath.replace(/'/g, "''");
  db.exec(`VACUUM INTO '${escaped}';`);
  return destPath;
}

/**
 * Restores a pre-migration backup cleanly, removing stale WAL/SHM sidecars and verifying integrity.
 */
export function rollbackFromPreMigrationBackup(dbPath: string, backupPath: string): void {
  if (!fs.existsSync(backupPath)) {
    throw new Error(`Pre-migration backup not found at ${backupPath}`);
  }
  const checkDb = new DatabaseSync(backupPath, { readOnly: true });
  try {
    const row = checkDb.prepare('PRAGMA integrity_check(1)').get() as { integrity_check?: string } | undefined;
    if (row?.integrity_check !== 'ok') {
      throw new Error(`Pre-migration backup failed integrity_check: ${row?.integrity_check ?? 'unknown'}`);
    }
  } finally {
    checkDb.close();
  }

  for (const suffix of ['-wal', '-shm']) {
    if (fs.existsSync(`${dbPath}${suffix}`)) {
      fs.unlinkSync(`${dbPath}${suffix}`);
    }
  }
  const staged = `${dbPath}.rollback-tmp`;
  fs.copyFileSync(backupPath, staged);
  fs.renameSync(staged, dbPath);
}

/**
 * Blocks desktop updates/migrations when a shift is open or unsynchronised sales/outbox items exist (ADR-008).
 */
export function canApplyDesktopUpdate(db: DatabaseSync): UpdateGateStatus {
  const shiftRow = db
    .prepare('SELECT COUNT(*) AS cnt FROM local_shifts WHERE closed_at IS NULL')
    .get() as { cnt: number };
  const outboxRow = db
    .prepare("SELECT COUNT(*) AS cnt FROM outbox_events WHERE status != 'COMPLETED'")
    .get() as { cnt: number };
  const salesRow = db
    .prepare("SELECT COUNT(*) AS cnt FROM local_sales WHERE sync_status != 'SYNCED'")
    .get() as { cnt: number };

  const openShiftCount = Number(shiftRow?.cnt ?? 0);
  const pendingOutboxCount = Number(outboxRow?.cnt ?? 0);
  const unsyncedSalesCount = Number(salesRow?.cnt ?? 0);

  if (openShiftCount > 0) {
    return {
      allowed: false,
      reason: `Update blocked: ${openShiftCount} open shift(s) must be closed before updating.`,
      openShiftCount,
      pendingOutboxCount,
      unsyncedSalesCount,
    };
  }
  if (pendingOutboxCount > 0 || unsyncedSalesCount > 0) {
    return {
      allowed: false,
      reason: `Update blocked: ${unsyncedSalesCount} unsynchronised sale(s) and ${pendingOutboxCount} pending outbox operation(s) must sync first.`,
      openShiftCount,
      pendingOutboxCount,
      unsyncedSalesCount,
    };
  }
  return {
    allowed: true,
    reason: null,
    openShiftCount: 0,
    pendingOutboxCount: 0,
    unsyncedSalesCount: 0,
  };
}

export interface OpenPosDatabaseOptions {
  migrations?: SqliteMigration[];
  backupDir?: string;
}

/**
 * Opens a SQLite database with WAL mode, synchronous=FULL, and foreign keys enabled,
 * and applies explicit versioned migrations inside BEGIN IMMEDIATE transactions
 * with automatic pre-migration backups on upgrades.
 */
export function openPosDatabase(dbPath: string, options: OpenPosDatabaseOptions = {}): DatabaseSync {
  const db = new DatabaseSync(dbPath);
  db.exec('PRAGMA journal_mode = WAL;');
  db.exec('PRAGMA synchronous = FULL;');
  db.exec('PRAGMA foreign_keys = ON;');

  db.exec(`
    CREATE TABLE IF NOT EXISTS schema_migrations (
      version INTEGER PRIMARY KEY,
      name TEXT NOT NULL,
      applied_at_utc TEXT NOT NULL,
      checksum TEXT NOT NULL
    );
  `);

  const migrations = [...(options.migrations ?? CORE_MIGRATIONS)].sort((a, b) => a.version - b.version);
  const appliedRows = db
    .prepare('SELECT version FROM schema_migrations ORDER BY version ASC')
    .all() as Array<{ version: number }>;
  const appliedVersions = new Set(appliedRows.map((r) => Number(r.version)));
  const currentVersion = appliedRows.length > 0 ? Math.max(...appliedRows.map((r) => Number(r.version))) : 0;

  const pending = migrations.filter((m) => !appliedVersions.has(m.version));
  if (pending.length === 0) {
    return db;
  }

  // Automatic pre-migration backup whenever upgrading an existing populated database.
  const existingTables = db
    .prepare("SELECT COUNT(*) AS cnt FROM sqlite_master WHERE type='table' AND name != 'schema_migrations'")
    .get() as { cnt: number };
  const hasExistingData = Number(existingTables?.cnt ?? 0) > 0;
  const backupPath = hasExistingData
    ? createPreMigrationBackup(db, dbPath, currentVersion, options.backupDir)
    : null;

  for (const migration of pending) {
    db.exec('BEGIN IMMEDIATE');
    try {
      migration.up(db);
      db.prepare(
        `INSERT INTO schema_migrations (version, name, applied_at_utc, checksum)
         VALUES (?, ?, ?, ?)`,
      ).run(
        migration.version,
        migration.name,
        new Date().toISOString(),
        computeMigrationChecksum(migration),
      );
      db.exec('COMMIT');
    } catch (err) {
      try {
        db.exec('ROLLBACK');
      } catch {
        // ignore rollback error if transaction already rolled back
      }
      try {
        db.close();
      } catch {
        // ignore close error on failed migration
      }
      throw new MigrationFailedError(migration.version, migration.name, backupPath, err);
    }
  }

  return db;
}
