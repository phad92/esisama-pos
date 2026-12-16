import { execFile } from 'node:child_process';
import crypto from 'node:crypto';
import fs from 'node:fs';
import { createRequire } from 'node:module';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { promisify } from 'node:util';
import { canApplyDesktopUpdate, openPosDatabase, type UpdateGateStatus } from '../local-db/schema.js';
import { SqlitePosRepository } from '../local-db/sqlite-repository.js';
import { PosController } from './ipc/pos-controller.js';
import { createPosLogger } from './logger.js';
import type { PrinterSettings } from './printing/escpos-receipt.js';
import { createRuntimeAdapters, loadEnvFiles, resolveRuntimeConfig } from './runtime-config.js';
import { EntitlementService } from './security/entitlement-verifier.js';
import { MonotonicClockGuard } from './security/monotonic-clock.js';
import { deriveOfflinePinVerifier, OfflineAuthService } from './security/offline-auth.js';
import { applyPendingRestoreIfPresent, runPeriodicEncryptedBackup } from './security/sqlite-backup.js';
import { CatalogueSyncService } from './sync/catalogue-sync.js';
import { EsisamaSyncClient, pairTerminalWithCode } from './sync/connector-client.js';
import {
  ConfigurableGraEvatClient,
  HttpGraEvatClient,
  MockGraEvatClient,
  StubGraEvatClient,
  UnconfiguredGraEvatClient,
  type GraEvatMode,
} from './sync/gra-evat.js';
import { OutboxWorker } from './sync/outbox-worker.js';
import {
  createPosUiServer,
  type DesktopOnboardingReadiness,
  type PosUiServer,
} from './ui-server.js';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
loadEnvFiles([
  ...(process.env.ESISAMA_ENV_FILE ? [process.env.ESISAMA_ENV_FILE] : []),
  ...(process.env.WOOPOS_ENV_FILE ? [process.env.WOOPOS_ENV_FILE] : []),
  ...(process.env.ESISAMA_DB_PATH ? [path.join(path.dirname(process.env.ESISAMA_DB_PATH), '.env')] : []),
  path.resolve(__dirname, '../../.env'),
  path.resolve(__dirname, '../../../../.env'),
  path.join(process.cwd(), '.env'),
]);

const cfg = resolveRuntimeConfig(process.env);
const dbPath =
  process.env.ESISAMA_DB_PATH ??
  process.env.WOOPOS_DB_PATH ??
  path.resolve(__dirname, '../../esisama-local.sqlite');

applyPendingRestoreIfPresent(dbPath);

const logger = createPosLogger(path.join(path.dirname(dbPath), 'logs'));
const { protector, printer, graClient } = createRuntimeAdapters(cfg);
const uiDir = path.resolve(__dirname, '../../src/ui');

const db = openPosDatabase(dbPath);
const repo = new SqlitePosRepository(db);
const configurableGraClient = new ConfigurableGraEvatClient(graClient);
const graFiscal = new (await import('./sync/gra-evat.js')).GraFiscalService(db, configurableGraClient);

export function getUpdateGateStatus(): UpdateGateStatus {
  return canApplyDesktopUpdate(db);
}

const identity = repo.getTerminalIdentity();
const defaultPrinterSettings: PrinterSettings = {
  printerName: cfg.printerName,
  paperWidth: '80mm',
  drawerPin: 'pin2',
  qrMode: 'native',
  autoCut: true,
  shopName: cfg.shopName,
  branchCode: identity.branchCode,
  terminalCode: identity.terminalCode,
  ...(cfg.shopTin ? { shopTin: cfg.shopTin } : {}),
};

let printerSettings: PrinterSettings = { ...defaultPrinterSettings };
const savedPrinterJson = repo.getSetting('printer_settings');
if (savedPrinterJson) {
  try {
    const parsed = JSON.parse(savedPrinterJson) as Partial<PrinterSettings>;
    printerSettings = { ...defaultPrinterSettings, ...parsed };
  } catch {
    // Keep defaults on malformed saved JSON
  }
}

if (cfg.allowDemoSeeding) {
  if (repo.searchProducts('', 1).length === 0) {
    const nowIso = new Date().toISOString();
    repo.upsertProducts([
      {
        product_id: '0193b6f1-0001-7000-8000-000000000001',
        variant_id: '0193b6f1-0001-7000-8000-000000000101',
        sku: 'BEV-MALT-330',
        barcodes: ['6031234567890'],
        name: 'Malta Guinness 330ml',
        category: 'Beverages',
        image_url: null,
        unit_price_minor: 1200,
        tax_class: 'standard',
        track_inventory: true,
        quantity_on_hand: 24,
        status: 'active',
        version: 1,
        updated_at_utc: nowIso,
      },
      {
        product_id: '0193b6f1-0002-7000-8000-000000000002',
        variant_id: '0193b6f1-0002-7000-8000-000000000102',
        sku: 'FOOD-RICE-5KG',
        barcodes: ['6039876543210'],
        name: 'Jasmine Rice 5kg Bag',
        category: 'Pantry',
        image_url: null,
        unit_price_minor: 14500,
        tax_class: 'standard',
        track_inventory: true,
        quantity_on_hand: 8,
        status: 'active',
        version: 1,
        updated_at_utc: nowIso,
      },
      {
        product_id: '0193b6f1-0003-7000-8000-000000000003',
        variant_id: '0193b6f1-0003-7000-8000-000000000103',
        sku: 'WATER-750ML',
        barcodes: ['6035555555555'],
        name: 'Voltic Mineral Water 750ml',
        category: 'Beverages',
        image_url: null,
        unit_price_minor: 500,
        tax_class: 'exempt',
        track_inventory: true,
        quantity_on_hand: 2,
        status: 'active',
        version: 1,
        updated_at_utc: nowIso,
      },
    ]);
  }

  const existingCashiers = db.prepare('SELECT COUNT(*) AS cnt FROM cached_cashiers').get() as { cnt: number };
  if (existingCashiers.cnt === 0) {
    const nowIso = new Date().toISOString();
    const expiresIso = new Date(Date.now() + 168 * 3600 * 1000).toISOString();
    repo.upsertCashiers(
      [
        {
          user_id: '0193b6c0-0001-7000-8000-000000000001',
          name: 'Ama Mensah',
          surname: 'Mensah',
          othernames: 'Ama',
          phone: '0240000001',
          role: 'cashier',
          status: 'active',
          offline_verifier: deriveOfflinePinVerifier('1234', 'salt-c1', cfg.terminalSecret),
          salt: 'salt-c1',
          pin_version: 1,
          expires_at_utc: expiresIso,
        },
        {
          user_id: '0193b6c0-0002-7000-8000-000000000002',
          name: 'Kwame Boateng',
          surname: 'Boateng',
          othernames: 'Kwame',
          phone: '0240000002',
          role: 'supervisor',
          status: 'active',
          offline_verifier: deriveOfflinePinVerifier('9999', 'salt-s1', cfg.terminalSecret),
          salt: 'salt-s1',
          pin_version: 1,
          expires_at_utc: expiresIso,
        },
      ],
      nowIso,
    );
  }
}

const clockGuard = new MonotonicClockGuard(repo, protector);
let serverRef: PosUiServer | null = null;
const entitlements = new EntitlementService(db, repo, clockGuard, protector, {
  ...(cfg.entitlementPublicKeyPem
    ? { publicKeysById: { 'esisama-entitlement-ed25519-v1': cfg.entitlementPublicKeyPem } }
    : {}),
  requireSnapshotForSelling: cfg.env === 'production',
  onCashiersRevoked: (ids) => serverRef?.invalidateCashierSessions(ids),
});

let activeTerminalId: string =
  repo.getSetting('esisama_terminal_id')?.trim() ||
  (repo.hasRegisteredIdentity() ? identity.terminalId : cfg.terminalId);
let activeApiUrl: string | null = repo.getSetting('esisama_api_url')?.trim() || cfg.apiUrl;
let activeTerminalSecret: string = cfg.terminalSecret;
const savedEncSecret = repo.getSetting('esisama_terminal_secret_enc');
if (savedEncSecret) {
  try {
    activeTerminalSecret = protector.unprotect(savedEncSecret);
  } catch {
    // Fall back to runtime env secret
  }
}
const savedEntitlementPubPem = repo.getSetting('esisama_entitlement_public_key_pem')?.trim();
if (savedEntitlementPubPem) {
  entitlements.registerPublicKey('esisama-entitlement-ed25519-v1', savedEntitlementPubPem);
}

const authService = new OfflineAuthService(db, clockGuard, () => activeTerminalSecret);

let syncClient: EsisamaSyncClient | null = null;
let catalogueSync: CatalogueSyncService | null = null;
let outboxWorker: OutboxWorker | null = null;

let activeGraMode: GraEvatMode = (repo.getSetting('gra_mode') as GraEvatMode | null) || cfg.graMode;
let activeGraUrl: string | null = repo.getSetting('gra_url')?.trim() || cfg.graUrl;
let activeGraKey: string | null = cfg.graKey;
const savedEncGraKey = repo.getSetting('gra_key_enc');
if (savedEncGraKey) {
  try {
    activeGraKey = protector.unprotect(savedEncGraKey);
  } catch {
    // Fall back to runtime env key
  }
}
if (activeGraUrl && activeGraKey) {
  configurableGraClient.setClient(new HttpGraEvatClient(activeGraUrl, activeGraKey, activeGraMode));
}

function rebuildConnector(
  apiUrl: string | null,
  terminalSecret: string,
  terminalId: string = activeTerminalId,
): void {
  activeApiUrl = apiUrl;
  activeTerminalSecret = terminalSecret;
  activeTerminalId = terminalId;
  syncClient = apiUrl
    ? new EsisamaSyncClient({ baseUrl: apiUrl, terminalId, terminalSecret })
    : null;
  catalogueSync = syncClient
    ? new CatalogueSyncService(syncClient, repo, clockGuard, db, entitlements, (ids) =>
        serverRef?.invalidateCashierSessions(ids),
      )
    : null;
  outboxWorker = syncClient
    ? new OutboxWorker(db, repo, syncClient, configurableGraClient, entitlements)
    : null;
}

rebuildConnector(activeApiUrl, activeTerminalSecret, activeTerminalId);

function computeOnboardingReadiness(): DesktopOnboardingReadiness {
  const paired =
    Boolean(repo.getSetting('esisama_terminal_paired_at')) ||
    Boolean(repo.getSetting('esisama_terminal_secret_enc')) ||
    Boolean(
      cfg.apiUrl &&
        cfg.terminalSecret &&
        cfg.terminalSecret !== 'local-dev-terminal-secret',
    );
  const completed = repo.getSetting('esisama_onboarding_completed') === 'true';
  const forceOnboarding = process.env.ESISAMA_FORCE_ONBOARDING === '1';
  const needsOnboarding =
    !completed &&
    (forceOnboarding || (!paired && !cfg.allowDemoSeeding));
  const syncedCatalogueCount = repo.countProducts('');
  const syncedCashierCount = repo.listCashiers().length;
  const entState = entitlements.evaluateState(Date.now());
  const entitlementValid = entState.canSell && entState.mode !== 'CLOCK_TAMPER_LOCKED';
  const hardwareTested = Boolean(repo.getSetting('onboarding_hardware_tested_at'));
  const offlineReady =
    paired &&
    syncedCashierCount > 0 &&
    entitlementValid &&
    Boolean(repo.getSetting('esisama_terminal_secret_enc') || activeTerminalSecret);

  return {
    needsOnboarding,
    paired,
    apiUrl: activeApiUrl,
    terminalIdentity: repo.getTerminalIdentity(),
    syncedCatalogueCount,
    syncedCashierCount,
    entitlementValid,
    entitlementMode: entState.mode,
    hardwareTested,
    offlineReady,
    completed,
  };
}

const DEFAULT_PERIODIC_BACKUP_DIR = path.join(os.homedir(), 'Desktop', 'Esisama POS Backups');

function readPeriodicPassphrase(): string | null {
  const enc = repo.getSetting('periodic_backup_passphrase_enc');
  if (!enc) return null;
  try {
    return protector.unprotect(enc);
  } catch {
    return null;
  }
}

const execFileAsync = promisify(execFile);

async function pickBackupFolder(currentPath?: string): Promise<string | null> {
  const defaultPath = currentPath && fs.existsSync(currentPath) ? currentPath : DEFAULT_PERIODIC_BACKUP_DIR;
  if (process.versions.electron) {
    try {
      const req = createRequire(import.meta.url);
      const { dialog } = req('electron') as {
        dialog: {
          showOpenDialog(opts: Record<string, unknown>): Promise<{ canceled: boolean; filePaths: string[] }>;
        };
      };
      const res = await dialog.showOpenDialog({
        title: 'Select Esisama POS Backup Folder',
        defaultPath,
        properties: ['openDirectory', 'createDirectory'],
      });
      return res.canceled || res.filePaths.length === 0 ? null : res.filePaths[0]!;
    } catch {
      return null;
    }
  }
  const escaped = defaultPath.replace(/'/g, "''");
  const script = [
    'Add-Type -AssemblyName System.Windows.Forms;',
    '$d = New-Object System.Windows.Forms.FolderBrowserDialog;',
    "$d.Description = 'Select Esisama POS Backup Folder';",
    `$d.SelectedPath = '${escaped}';`,
    'if ($d.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) { $d.SelectedPath }',
  ].join(' ');
  const { stdout } = await execFileAsync('powershell.exe', ['-NoProfile', '-NonInteractive', '-STA', '-Command', script]);
  const chosen = stdout.trim();
  return chosen || null;
}

function getPeriodicBackupSettingsState() {
  const rawFreq = repo.getSetting('periodic_backup_frequency');
  const frequency: 'off' | 'daily' | 'weekly' =
    rawFreq === 'daily' || rawFreq === 'weekly' ? rawFreq : 'off';
  const retainCount = Math.max(1, Math.min(90, Number(repo.getSetting('periodic_backup_retain') ?? 7) || 7));
  const targetDir = repo.getSetting('periodic_backup_dir')?.trim() || DEFAULT_PERIODIC_BACKUP_DIR;
  const lastBackupAt = repo.getSetting('periodic_backup_last_at') || null;
  return {
    frequency,
    retainCount,
    targetDir,
    hasPassphrase: Boolean(readPeriodicPassphrase()),
    lastBackupAt,
  };
}

function maybeRunPeriodicBackup(): void {
  const s = getPeriodicBackupSettingsState();
  if (s.frequency === 'off') return;
  const passphrase = readPeriodicPassphrase();
  if (!passphrase) return;
  const intervalMs = s.frequency === 'weekly' ? 7 * 24 * 3600 * 1000 : 24 * 3600 * 1000;
  const lastMs = s.lastBackupAt ? Date.parse(s.lastBackupAt) : 0;
  if (Number.isFinite(lastMs) && lastMs > 0 && Date.now() - lastMs < intervalMs) {
    return;
  }
  try {
    const result = runPeriodicEncryptedBackup(db, s.targetDir, passphrase, s.retainCount);
    const nowIso = new Date().toISOString();
    repo.setSetting('periodic_backup_last_at', nowIso);
    repo.appendAuditLog('system', 'PERIODIC_BACKUP_CREATED', {
      frequency: s.frequency,
      fileName: result.fileName,
      targetDir: s.targetDir,
      sizeBytes: result.sizeBytes,
    });
  } catch (err) {
    logger.warn('PERIODIC_BACKUP_FAILED', { error: err instanceof Error ? err.message : String(err) });
  }
}

const controller = new PosController(db, repo, graFiscal, printer, () => printerSettings, entitlements);
const server = createPosUiServer({
  db,
  repo,
  controller,
  authService,
  entitlements,
  terminalSecret: cfg.terminalSecret,
  getTerminalSecret: () => activeTerminalSecret,
  terminalId: activeTerminalId,
  getTerminalId: () => activeTerminalId,
  uiDir,
  dbPath,
  backupDir: path.join(path.dirname(dbPath), 'backups'),
  logger,
  getPrinterSettings: () => printerSettings,
  updatePrinterSettings: (next) => {
    printerSettings = { ...printerSettings, ...next };
    repo.setSetting('printer_settings', JSON.stringify(printerSettings));
  },
  getConnectorSettings: () => ({
    apiUrl: activeApiUrl,
    hasTerminalSecret: Boolean(activeTerminalSecret),
  }),
  updateConnectorSettings: (next) => {
    repo.setSetting('esisama_api_url', next.apiUrl);
    if (next.terminalSecret) {
      repo.setSetting('esisama_terminal_secret_enc', protector.protect(next.terminalSecret));
    }
    rebuildConnector(next.apiUrl, next.terminalSecret ?? activeTerminalSecret);
  },
  getGraSettings: () => ({
    graMode: activeGraMode,
    graUrl: activeGraUrl,
    hasGraKey: Boolean(activeGraKey),
  }),
  updateGraSettings: (next) => {
    activeGraMode = next.graMode ?? activeGraMode;
    activeGraUrl = next.graUrl || null;
    repo.setSetting('gra_mode', activeGraMode);
    repo.setSetting('gra_url', activeGraUrl ?? '');
    if (next.graKey) {
      activeGraKey = next.graKey;
      repo.setSetting('gra_key_enc', protector.protect(next.graKey));
    }
    if (activeGraUrl && activeGraKey) {
      configurableGraClient.setClient(new HttpGraEvatClient(activeGraUrl, activeGraKey, activeGraMode));
    } else if (cfg.env === 'production') {
      configurableGraClient.setClient(new UnconfiguredGraEvatClient());
    } else {
      configurableGraClient.setClient(
        activeGraMode === 'mock' ? new MockGraEvatClient('accepted') : new StubGraEvatClient(false),
      );
    }
  },
  getPeriodicBackupSettings: () => getPeriodicBackupSettingsState(),
  updatePeriodicBackupSettings: (next) => {
    repo.setSetting('periodic_backup_frequency', next.frequency);
    repo.setSetting('periodic_backup_retain', String(next.retainCount));
    repo.setSetting('periodic_backup_dir', next.targetDir);
    if (next.passphrase) {
      repo.setSetting('periodic_backup_passphrase_enc', protector.protect(next.passphrase));
    }
    return getPeriodicBackupSettingsState();
  },
  onPickBackupFolder: pickBackupFolder,
  onTestConnection: async (override) => {
    const testUrl = override?.apiUrl ?? activeApiUrl;
    const testSecret = override?.terminalSecret ?? activeTerminalSecret;
    const client = testUrl
      ? new EsisamaSyncClient({ baseUrl: testUrl, terminalId: activeTerminalId, terminalSecret: testSecret })
      : syncClient;
    if (!client) {
      return { ok: false, error: 'Esisama Cloud API URL is not configured.' };
    }
    try {
      const compat = await client.checkCompatibility();
      return { ok: true, serverTime: new Date().toISOString(), compatibility: compat.status };
    } catch (err) {
      return { ok: false, error: err instanceof Error ? err.message : 'Connection failed' };
    }
  },
  onInitiateMomo: (req) => {
    if (!syncClient) throw new Error('Esisama Cloud connector is not configured.');
    return syncClient.initiateMomoPayment(req);
  },
  onCheckMomoStatus: (paymentId) => {
    if (!syncClient) throw new Error('Esisama Cloud connector is not configured.');
    return syncClient.getMomoPaymentStatus(paymentId);
  },
  getOnboardingReadiness: () => computeOnboardingReadiness(),
  onPairTerminal: async ({ apiUrl, pairingCode, deviceName }) => {
    const res = await pairTerminalWithCode(apiUrl, pairingCode, deviceName);
    repo.setSetting('esisama_api_url', apiUrl);
    repo.setSetting('esisama_terminal_secret_enc', protector.protect(res.terminal_secret));
    repo.setSetting('esisama_terminal_id', res.terminal_id);
    repo.setSetting('esisama_terminal_paired_at', res.paired_at_utc);
    repo.setSetting('esisama_entitlement_public_key_pem', res.entitlement_public_key_pem);
    repo.setSetting('esisama_onboarding_completed', 'false');
    repo.setTerminalIdentity({
      tenantId: res.tenant_id,
      branchId: res.branch_id,
      branchCode: res.branch_code,
      registerId: res.register_id,
      terminalId: res.terminal_id,
      terminalCode: res.terminal_code,
      registeredAtUtc: res.paired_at_utc,
    });
    printerSettings = {
      ...printerSettings,
      shopName: res.tenant_name || printerSettings.shopName,
      branchCode: res.branch_code,
      terminalCode: res.terminal_code,
    };
    repo.setSetting('printer_settings', JSON.stringify(printerSettings));
    entitlements.registerPublicKey('esisama-entitlement-ed25519-v1', res.entitlement_public_key_pem);
    rebuildConnector(apiUrl, res.terminal_secret, res.terminal_id);
    repo.appendAuditLog('system', 'TERMINAL_PAIRED', {
      tenantId: res.tenant_id,
      branchCode: res.branch_code,
      terminalId: res.terminal_id,
      terminalCode: res.terminal_code,
      keyPrefix: res.key_prefix,
      pairedAtUtc: res.paired_at_utc,
    });
    return {
      tenantName: res.tenant_name,
      branchCode: res.branch_code,
      terminalCode: res.terminal_code,
      terminalId: res.terminal_id,
      pairedAtUtc: res.paired_at_utc,
    };
  },
  onOnboardingSync: async () => {
    if (!catalogueSync) {
      throw new Error('Pair this terminal with Esisama Cloud before syncing store data.');
    }
    await catalogueSync.syncOnce();
    const readiness = computeOnboardingReadiness();
    return {
      productsCount: readiness.syncedCatalogueCount,
      cashiersCount: readiness.syncedCashierCount,
      entitlementMode: readiness.entitlementMode,
    };
  },
  onCompleteOnboarding: () => {
    const r = computeOnboardingReadiness();
    if (!r.paired || r.syncedCashierCount === 0 || !r.offlineReady) {
      throw new RangeError(
        'Terminal must be paired and have synced staff + valid offline entitlement before continuing.',
      );
    }
    repo.setSetting('esisama_onboarding_completed', 'true');
    repo.appendAuditLog('system', 'DESKTOP_ONBOARDING_COMPLETED', {
      terminalId: activeTerminalId,
      productsCount: r.syncedCatalogueCount,
      cashiersCount: r.syncedCashierCount,
    });
    return computeOnboardingReadiness();
  },
  onSyncNow: async () => {
    logger.info('SYNC_MANUAL_START', { terminalId: activeTerminalId });
    let synced = 0;
    let quarantined = 0;
    let failed = 0;
    if (catalogueSync) {
      const cat = await catalogueSync.syncOnce();
      logger.info('SYNC_CATALOGUE_DONE', { mode: cat.mode, productsUpserted: cat.productsUpserted });
    }
    if (outboxWorker) {
      const res = await outboxWorker.runOnce();
      synced = res.synced;
      quarantined = res.quarantined;
      failed = res.failed;
      logger.info('SYNC_OUTBOX_DONE', { synced, failed, quarantined });
    }
    return { synced, quarantined, failed };
  },
});
serverRef = server;

let isSyncRunning = false;
let lastOutboxRunAt = 0;
let lastCatalogueRunAt = 0;

setInterval(async () => {
  if (!catalogueSync && !outboxWorker) return;
  if (isSyncRunning) return;
    if (repo.getSetting('auto_sync_enabled') === 'false') return;

    const outboxMs = Math.max(10, Number(repo.getSetting('outbox_interval_sec') ?? 30) || 30) * 1000;
    const catalogueMs = Math.max(1, Number(repo.getSetting('catalogue_interval_min') ?? 5) || 5) * 60_000;
    const nowMs = Date.now();

    const dueCatalogue = Boolean(catalogueSync) && nowMs - lastCatalogueRunAt >= catalogueMs;
    const dueOutbox = Boolean(outboxWorker) && nowMs - lastOutboxRunAt >= outboxMs;
    if (!dueCatalogue && !dueOutbox) return;

    isSyncRunning = true;
    try {
      if (dueCatalogue && catalogueSync) {
        lastCatalogueRunAt = nowMs;
        await catalogueSync.syncOnce();
      }
      if (dueOutbox && outboxWorker) {
        lastOutboxRunAt = nowMs;
        await outboxWorker.runOnce();
      }
    } catch (err) {
      logger.warn('AUTO_SYNC_ERROR', { error: err instanceof Error ? err.message : String(err) });
  } finally {
    isSyncRunning = false;
  }
}, 5000);

setTimeout(maybeRunPeriodicBackup, 3000);
setInterval(maybeRunPeriodicBackup, 60_000);

server.listen(cfg.port, '127.0.0.1', () => {
  logger.info('SERVER_STARTED', {
    env: cfg.env,
    terminalId: activeTerminalId,
    port: cfg.port,
    logFile: logger.getLogFilePath(),
  });
  if (catalogueSync) {
    const cashierCount = (db.prepare('SELECT COUNT(*) AS cnt FROM cached_cashiers').get() as { cnt: number }).cnt;
    if (cashierCount === 0) {
      lastCatalogueRunAt = Date.now();
      catalogueSync.syncOnce().catch((err) => {
        logger.warn('STARTUP_SYNC_ERROR', { error: err instanceof Error ? err.message : String(err) });
      });
    }
  }
});

void crypto;
