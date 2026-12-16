import crypto from 'node:crypto';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import type { DatabaseSync } from 'node:sqlite';
import type { MomoInitiateRequest, MomoPaymentStatusResponse } from '@esisama/contracts';
import type { PaymentProviderId, StockMovementType } from '@esisama/shared-types';
import type { SqlitePosRepository } from '../local-db/sqlite-repository.js';
import { canApplyDesktopUpdate } from '../local-db/schema.js';
import type { CashMovementType } from '../local-db/types.js';
import { generateUuidv7, isValidUuidv7 } from '../local-db/uuidv7.js';
import {
  EntitlementBlockedError,
  MomoConfirmationRequiredError,
  type CartItemInput,
  type HardwareTestAction,
  type PosController,
} from './ipc/pos-controller.js';
import { createPosLogger, type PosLogger } from './logger.js';
import type { PrinterSettings } from './printing/escpos-receipt.js';
import type { EntitlementService } from './security/entitlement-verifier.js';
import { deriveOfflinePinVerifier, type OfflineAuthService } from './security/offline-auth.js';
import {
  createEncryptedSqliteBackupBuffer,
  verifyAndStageSqliteRestore,
} from './security/sqlite-backup.js';
import { SyncHttpError } from './sync/connector-client.js';
import type { GraEvatMode } from './sync/gra-evat.js';

export interface PeriodicBackupSettings {
  frequency: 'off' | 'daily' | 'weekly';
  retainCount: number;
  targetDir: string;
  hasPassphrase: boolean;
  lastBackupAt: string | null;
}

export interface DesktopOnboardingReadiness {
  needsOnboarding: boolean;
  paired: boolean;
  apiUrl: string | null;
  terminalIdentity: ReturnType<SqlitePosRepository['getTerminalIdentity']>;
  syncedCatalogueCount: number;
  syncedCashierCount: number;
  entitlementValid: boolean;
  entitlementMode: string | null;
  hardwareTested: boolean;
  offlineReady: boolean;
  completed: boolean;
}

function validateEsisamaApiUrl(rawUrl: string): string {
  const apiUrl = rawUrl.trim().replace(/\/+$/, '');
  if (!apiUrl) {
    throw new RangeError('Esisama Cloud API URL is required.');
  }
  let parsed: URL;
  try {
    parsed = new URL(apiUrl);
  } catch {
    throw new RangeError('Invalid Esisama API URL format.');
  }
  const isLocal =
    parsed.hostname === 'localhost' || parsed.hostname === '127.0.0.1' || parsed.hostname === '::1';
  const isProd = (process.env.ESISAMA_ENV || process.env.WOOPOS_ENV) === 'production';
  if (parsed.protocol !== 'https:' && !(parsed.protocol === 'http:' && isLocal && !isProd)) {
    throw new RangeError(
      'Remote Esisama API URL must use https:// (plain http:// is only allowed on localhost in development).',
    );
  }
  return apiUrl;
}

export interface UiServerOptions {
  db: DatabaseSync;
  repo: SqlitePosRepository;
  controller: PosController;
  authService?: OfflineAuthService;
  entitlements?: EntitlementService;
  terminalSecret?: string;
  getTerminalSecret?: () => string;
  terminalId?: string;
  getTerminalId?: () => string;
  sessionIdleTimeoutMs?: number;
  now?: () => number;
  uiDir: string;
  dbPath?: string;
  backupDir?: string;
  getPrinterSettings: () => PrinterSettings;
  updatePrinterSettings: (next: Partial<PrinterSettings>) => void;
  getConnectorSettings?: () => { apiUrl: string | null; hasTerminalSecret: boolean };
  updateConnectorSettings?: (next: { apiUrl: string; terminalSecret?: string }) => void;
  getGraSettings?: () => { graMode: GraEvatMode; graUrl: string | null; hasGraKey: boolean };
  updateGraSettings?: (next: { graMode?: GraEvatMode; graUrl: string; graKey?: string }) => void;
  getPeriodicBackupSettings?: () => PeriodicBackupSettings;
  updatePeriodicBackupSettings?: (next: {
    frequency: 'off' | 'daily' | 'weekly';
    retainCount: number;
    targetDir: string;
    passphrase?: string;
  }) => PeriodicBackupSettings;
  onPickBackupFolder?: (currentPath?: string) => Promise<string | null>;
  onTestConnection?: (override?: { apiUrl?: string; terminalSecret?: string }) => Promise<{
    ok: boolean;
    serverTime?: string;
    compatibility?: string;
    error?: string;
  }>;
  onSyncNow?: () => Promise<{ synced: number; quarantined?: number; failed?: number }>;
  onInitiateMomo?: (req: MomoInitiateRequest) => Promise<MomoPaymentStatusResponse>;
  onCheckMomoStatus?: (paymentId: string) => Promise<MomoPaymentStatusResponse>;
  getOnboardingReadiness?: () => DesktopOnboardingReadiness;
  onPairTerminal?: (input: {
    apiUrl: string;
    pairingCode: string;
    deviceName?: string;
  }) => Promise<{
    tenantName: string;
    branchCode: string;
    terminalCode: string;
    terminalId: string;
    pairedAtUtc: string;
  }>;
  onOnboardingSync?: () => Promise<{
    productsCount: number;
    cashiersCount: number;
    entitlementMode: string | null;
  }>;
  onCompleteOnboarding?: () => DesktopOnboardingReadiness;
  logger?: PosLogger;
}

export interface PosUiServer extends http.Server {
  invalidateCashierSessions(userIds: string[]): void;
}

const MAX_BODY_BYTES = 1024 * 1024;
const DEFAULT_SESSION_IDLE_MS = 15 * 60 * 1000;
const SESSION_COOKIE_NAME = 'esisama_session';

class HttpClientError extends Error {
  constructor(
    public readonly status: number,
    message: string,
  ) {
    super(message);
  }
}

interface PosSession {
  id: string;
  csrfToken: string;
  cashier: { id: string; name: string; role: string } | null;
  createdAt: number;
  lastActivityAt: number;
}

function readJson(req: http.IncomingMessage, maxBytes = MAX_BODY_BYTES): Promise<Record<string, unknown>> {
  return new Promise((resolve, reject) => {
    let raw = '';
    let size = 0;
    req.on('data', (chunk: Buffer | string) => {
      size += Buffer.byteLength(chunk);
      if (size > maxBytes) {
        req.destroy();
        reject(new Error('Request body too large'));
        return;
      }
      raw += chunk;
    });
    req.on('end', () => {
      try {
        resolve(raw ? (JSON.parse(raw) as Record<string, unknown>) : {});
      } catch (err) {
        reject(err);
      }
    });
    req.on('error', reject);
  });
}

function isAllowedLoopbackRemote(req: http.IncomingMessage): boolean {
  const remoteAddr = req.socket?.remoteAddress;
  if (!remoteAddr) return true;
  return remoteAddr === '127.0.0.1' || remoteAddr === '::1' || remoteAddr === '::ffff:127.0.0.1';
}

function isAllowedHost(req: http.IncomingMessage): boolean {
  const host = (req.headers.host ?? '').toLowerCase();
  if (!host) return false;
  return /^(127\.0\.0\.1|localhost)(:\d{1,5})?$/.test(host);
}

function isAllowedOrigin(req: http.IncomingMessage): boolean {
  const host = (req.headers.host ?? '').toLowerCase();
  const origin = req.headers.origin;
  if (!host || !origin) return false;
  if (origin.toLowerCase() !== `http://${host}`) return false;
  const fetchSite = req.headers['sec-fetch-site'];
  if (typeof fetchSite === 'string' && fetchSite !== 'same-origin' && fetchSite !== 'none') {
    return false;
  }
  return true;
}

function parseCookies(req: http.IncomingMessage): Record<string, string> {
  const raw = req.headers.cookie;
  if (!raw) return {};
  const out: Record<string, string> = {};
  for (const part of raw.split(';')) {
    const eq = part.indexOf('=');
    if (eq <= 0) continue;
    const key = part.slice(0, eq).trim();
    const val = part.slice(eq + 1).trim();
    if (key) out[key] = val;
  }
  return out;
}

function timingSafeStringEqual(a: string, b: string): boolean {
  if (!a || a.length !== b.length) return false;
  return crypto.timingSafeEqual(Buffer.from(a, 'utf8'), Buffer.from(b, 'utf8'));
}

const SECURITY_HEADERS: Record<string, string> = {
  'X-Content-Type-Options': 'nosniff',
  'X-Frame-Options': 'DENY',
  'Referrer-Policy': 'no-referrer',
};

const UI_CSP =
  "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data: https: http://localhost:* http://127.0.0.1:*; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'";

function sendJson(
  res: http.ServerResponse,
  status: number,
  body: unknown,
  extraHeaders: Record<string, string | string[]> = {},
): void {
  res.writeHead(status, {
    'Content-Type': 'application/json',
    'Cache-Control': 'no-store',
    ...SECURITY_HEADERS,
    ...extraHeaders,
  });
  res.end(JSON.stringify(body));
}

export function createPosUiServer(opts: UiServerOptions): PosUiServer {
  let activeShiftId: string | null = null;
  let integrityIncidentLogged = false;
  const identity = opts.repo.getTerminalIdentity();
  const resolveTerminalId = (): string =>
    (opts.getTerminalId ? opts.getTerminalId() : opts.terminalId ?? identity.terminalId).trim();
  const resolveTerminalSecret = (): string =>
    (opts.getTerminalSecret ? opts.getTerminalSecret() : opts.terminalSecret) ||
    'local-dev-terminal-secret';
  const initialTerminalId = resolveTerminalId();
  if (!/^[a-z0-9][a-z0-9_-]{1,63}$/i.test(initialTerminalId)) {
    throw new Error(`Invalid terminalId "${initialTerminalId}"`);
  }
  const logger = opts.logger ?? createPosLogger();
  const sessionIdleTimeoutMs = opts.sessionIdleTimeoutMs ?? DEFAULT_SESSION_IDLE_MS;
  const now = opts.now ?? Date.now;
  const sessions = new Map<string, PosSession>();
  const verifiedMomoPayments = new Map<string, MomoPaymentStatusResponse>();

  const invalidateCashierSessions = (userIds: string[]): void => {
    if (userIds.length === 0) return;
    const set = new Set(userIds);
    for (const [sid, session] of sessions.entries()) {
      if (session.cashier && set.has(session.cashier.id)) {
        sessions.delete(sid);
        opts.repo.appendAuditLog(session.cashier.id, 'SESSION_REVOKED_ON_SYNC', {
          terminalId: resolveTerminalId(),
        });
      }
    }
  };

  const verifySupervisorCredentials = (
    supervisorId: unknown,
    supervisorPin: unknown,
  ): string | undefined => {
    if (!opts.authService || !supervisorId || !supervisorPin) {
      return undefined;
    }
    const supCheck = opts.authService.authenticateOffline(
      String(supervisorId),
      String(supervisorPin),
      true,
      now(),
    );
    if (
      supCheck.ok &&
      supCheck.cashier &&
      (supCheck.cashier.role === 'supervisor' ||
        supCheck.cashier.role === 'admin' ||
        supCheck.cashier.role === 'manager' ||
        supCheck.cashier.role === 'owner')
    ) {
      return supCheck.cashier.id;
    }
    return undefined;
  };

  const getPersistedOpenShifts = () => {
    return opts.db
      .prepare(
        `SELECT id, terminal_id, cashier_id, opening_float_minor, opened_at
         FROM local_shifts
         WHERE terminal_id = ? AND closed_at IS NULL
         ORDER BY opened_at DESC`,
      )
      .all(resolveTerminalId()) as Array<{
      id: string;
      terminal_id: string;
      cashier_id: string;
      opening_float_minor: number;
      opened_at: string;
    }>;
  };

  const inspectTerminalShiftState = () => {
    const openShifts = getPersistedOpenShifts();
    if (openShifts.length > 1) {
      if (!integrityIncidentLogged) {
        integrityIncidentLogged = true;
        opts.repo.appendAuditLog('system', 'SHIFT_INTEGRITY_INCIDENT', {
          terminalId: resolveTerminalId(),
          shiftIds: openShifts.map((s) => s.id),
        });
      }
      return { integrityError: true, openShift: null };
    }
    integrityIncidentLogged = false;
    return { integrityError: false, openShift: openShifts[0] ?? null };
  };

  inspectTerminalShiftState();

  const createSession = (cashier: { id: string; name: string; role: string } | null): PosSession => {
    const ts = now();
    const session: PosSession = {
      id: crypto.randomBytes(32).toString('hex'),
      csrfToken: crypto.randomBytes(32).toString('hex'),
      cashier,
      createdAt: ts,
      lastActivityAt: ts,
    };
    sessions.set(session.id, session);
    return session;
  };

  const sessionCookieHeader = (sessionId: string): string =>
    `${SESSION_COOKIE_NAME}=${sessionId}; HttpOnly; SameSite=Strict; Path=/`;

  const clearSessionCookieHeader = (): string =>
    `${SESSION_COOKIE_NAME}=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0`;

  const getValidSession = (req: http.IncomingMessage): PosSession | null => {
    const cookies = parseCookies(req);
    const sid = cookies[SESSION_COOKIE_NAME];
    if (!sid) return null;
    const session = sessions.get(sid);
    if (!session) return null;
    const ts = now();
    if (ts - session.lastActivityAt > sessionIdleTimeoutMs) {
      sessions.delete(sid);
      if (session.cashier) {
        opts.repo.appendAuditLog(session.cashier.id, 'SESSION_EXPIRED', {
          terminalId: resolveTerminalId(),
        });
      }
      return null;
    }
    session.lastActivityAt = ts;
    return session;
  };

  const requireCashier = (
    req: http.IncomingMessage,
    res: http.ServerResponse,
  ): { session: PosSession; cashier: { id: string; name: string; role: string } } | null => {
    const session = getValidSession(req);
    if (!session || !session.cashier) {
      sendJson(res, 401, { error: 'Cashier authentication required.' });
      return null;
    }
    // Check live revocation status in SQLite on every authenticated call.
    const row = opts.db
      .prepare('SELECT status FROM cached_cashiers WHERE id = ?')
      .get(session.cashier.id) as { status: string } | undefined;
    if (row && row.status !== 'active') {
      sessions.delete(session.id);
      sendJson(res, 401, { error: 'Cashier account has been revoked.' });
      return null;
    }
    return { session, cashier: session.cashier };
  };

  const isPrivilegedRole = (role: string): boolean =>
    role === 'supervisor' || role === 'admin' || role === 'manager' || role === 'owner';

  const requireSupervisor = (
    req: http.IncomingMessage,
    res: http.ServerResponse,
    action: string,
  ): { id: string; name: string; role: string } | null => {
    const auth = requireCashier(req, res);
    if (!auth) return null;
    const actor = auth.cashier;
    if (!isPrivilegedRole(actor.role)) {
      opts.repo.appendAuditLog(actor.id, 'AUTHORIZATION_DENIED', { action, role: actor.role });
      sendJson(res, 403, { error: 'Supervisor or Admin role required.' });
      return null;
    }
    return actor;
  };

  const server = http.createServer(async (req, res) => {
    if (!isAllowedLoopbackRemote(req) || !isAllowedHost(req)) {
      sendJson(res, 403, { error: 'Forbidden host' });
      return;
    }

    const url = new URL(req.url ?? '/', 'http://127.0.0.1');
    const pathname = url.pathname;
    const isStateChanging = req.method !== 'GET' && req.method !== 'HEAD' && req.method !== 'OPTIONS';

    try {
      if (req.method === 'GET' && (pathname === '/' || pathname === '/index.html')) {
        res.writeHead(200, {
          'Content-Type': 'text/html; charset=utf-8',
          'Content-Security-Policy': UI_CSP,
          ...SECURITY_HEADERS,
        });
        res.end(fs.readFileSync(path.join(opts.uiDir, 'index.html')));
        return;
      }
      if (req.method === 'GET' && pathname === '/styles.css') {
        res.writeHead(200, { 'Content-Type': 'text/css; charset=utf-8', ...SECURITY_HEADERS });
        res.end(fs.readFileSync(path.join(opts.uiDir, 'styles.css')));
        return;
      }
      if (req.method === 'GET' && pathname === '/app.js') {
        res.writeHead(200, { 'Content-Type': 'application/javascript; charset=utf-8', ...SECURITY_HEADERS });
        res.end(fs.readFileSync(path.join(opts.uiDir, 'app.js')));
        return;
      }

      if (isStateChanging) {
        if (!isAllowedOrigin(req)) {
          sendJson(res, 403, { error: 'Forbidden or missing origin' });
          return;
        }
        const csrfSession = getValidSession(req);
        const csrfHeader = req.headers['x-csrf-token'];
        if (
          !csrfSession ||
          typeof csrfHeader !== 'string' ||
          !timingSafeStringEqual(csrfHeader, csrfSession.csrfToken)
        ) {
          sendJson(res, 403, { error: 'Invalid or missing CSRF token' });
          return;
        }
      }

      if (req.method === 'GET' && pathname === '/api/state') {
        let session = getValidSession(req);
        const extraHeaders: Record<string, string> = {};
        if (!session) {
          session = createSession(null);
          extraHeaders['Set-Cookie'] = sessionCookieHeader(session.id);
        }

        const cashiers = opts.db
          .prepare('SELECT id, name, role, status, locked_until FROM cached_cashiers ORDER BY name ASC')
          .all() as Array<Record<string, unknown>>;
        const sanitizedCashiers = cashiers.map((c) => ({
          id: String(c.id),
          name: String(c.name),
          role: String(c.role),
          status: String(c.status),
          lockedUntil: c.locked_until ? String(c.locked_until) : null,
        }));

        const entitlementState = opts.entitlements ? opts.entitlements.evaluateState(now()) : null;
        const onboardingReadiness = opts.getOnboardingReadiness ? opts.getOnboardingReadiness() : null;
        const needsOnboarding = onboardingReadiness ? onboardingReadiness.needsOnboarding : false;

        if (!session.cashier) {
          sendJson(
            res,
            200,
            {
              terminalId: resolveTerminalId(),
              terminalIdentity: opts.repo.getTerminalIdentity(),
              entitlementState,
              needsOnboarding,
              onboardingReadiness,
              products: [],
              pendingOutbox: 0,
              quarantinedCount: 0,
              pricesIncludeTax: true,
              activeShiftId: null,
              activeCashier: null,
              authRequired: true,
              cashiers: sanitizedCashiers,
              csrfToken: session.csrfToken,
            },
            extraHeaders,
          );
          return;
        }

        const products = opts.repo.searchProducts('', 200);
        const outboxDiagnostics = opts.repo.getOutboxDiagnostics();
        const negativeStockAlerts = opts.repo.listNegativeStockAlerts();
        const pricesIncludeTax = opts.repo.getSetting('prices_include_tax') !== 'false';
        const lastCatalogueSyncAt =
          opts.repo.getLastSyncAt('esisama_changes') ?? opts.repo.getSyncCursor('esisama_changes');
        const printerSettings = opts.getPrinterSettings();
        const syncSettings = {
          autoSyncEnabled: opts.repo.getSetting('auto_sync_enabled') !== 'false',
          outboxIntervalSec: Number(opts.repo.getSetting('outbox_interval_sec') ?? 30) || 30,
          catalogueIntervalMin: Number(opts.repo.getSetting('catalogue_interval_min') ?? 5) || 5,
        };
        const shopSettings = {
          shopName: printerSettings.shopName,
          shopTin: printerSettings.shopTin ?? '',
          branchCode: opts.repo.getTerminalIdentity().branchCode,
          terminalCode: opts.repo.getTerminalIdentity().terminalCode,
          cashierPaidOutLimitMinor: Number(opts.repo.getSetting('cashier_paid_out_limit_minor') ?? 5000),
          cashierDiscountLimitMinor: Number(opts.repo.getSetting('cashier_discount_limit_minor') ?? 0),
        };
        const connectorSettings = opts.getConnectorSettings
          ? opts.getConnectorSettings()
          : { apiUrl: null, hasTerminalSecret: Boolean(opts.terminalSecret) };
        const graSettings = opts.getGraSettings
          ? opts.getGraSettings()
          : { graMode: 'mock' as GraEvatMode, graUrl: null, hasGraKey: false };
        const shiftState = inspectTerminalShiftState();
        const effectiveActiveShiftId =
          !shiftState.integrityError &&
          activeShiftId &&
          shiftState.openShift?.id === activeShiftId &&
          shiftState.openShift.cashier_id === session.cashier.id
            ? activeShiftId
            : null;
        const recoverableShift =
          !shiftState.integrityError && shiftState.openShift && !effectiveActiveShiftId
            ? {
                id: shiftState.openShift.id,
                cashierId: shiftState.openShift.cashier_id,
                openedAt: shiftState.openShift.opened_at,
                openingFloatMinor: Number(shiftState.openShift.opening_float_minor),
                requiresSupervisorOverride: shiftState.openShift.cashier_id !== session.cashier.id,
              }
            : null;

        sendJson(
          res,
          200,
          {
            terminalId: resolveTerminalId(),
            terminalIdentity: opts.repo.getTerminalIdentity(),
            entitlementState,
            needsOnboarding,
            onboardingReadiness,
            outboxDiagnostics,
            negativeStockCount: negativeStockAlerts.length,
            updateGate: canApplyDesktopUpdate(opts.db),
            taxConfig: opts.repo.getActiveTaxConfig().config,
            products,
            pendingOutbox: outboxDiagnostics.pendingCount + outboxDiagnostics.failedCount,
            quarantinedCount: outboxDiagnostics.quarantinedCount,
            pricesIncludeTax,
            lastCatalogueSyncAt,
            printerName: printerSettings.printerName,
            syncSettings,
            shopSettings,
            connectorSettings,
            graSettings,
            activeShiftId: effectiveActiveShiftId,
            recoverableShift,
            shiftIntegrityError: shiftState.integrityError,
            activeCashier: session.cashier,
            authRequired: true,
            cashiers: sanitizedCashiers,
            csrfToken: session.csrfToken,
          },
          extraHeaders,
        );
        return;
      }

      if (req.method === 'POST' && pathname === '/api/auth/login') {
        const preSession = getValidSession(req);
        if (!opts.authService) {
          sendJson(res, 503, { error: 'Authentication service unavailable.' });
          return;
        }
        const body = await readJson(req);
        const loginCashierId = String(body.cashierId ?? '');
        const shiftState = inspectTerminalShiftState();
        const cashierRow = opts.db
          .prepare('SELECT role FROM cached_cashiers WHERE id = ?')
          .get(loginCashierId) as { role?: string } | undefined;
        const isSupRole = cashierRow?.role ? isPrivilegedRole(cashierRow.role) : false;
        const allowOpenShiftTtl = Boolean(
          !shiftState.integrityError &&
            shiftState.openShift &&
            (shiftState.openShift.cashier_id === loginCashierId || isSupRole),
        );
        const result = opts.authService.authenticateOffline(
          loginCashierId,
          String(body.pin ?? ''),
          allowOpenShiftTtl,
          now(),
        );
        if (!result.ok || !result.cashier) {
          sendJson(res, 401, result);
          return;
        }
        if (preSession) {
          sessions.delete(preSession.id);
        }
        const rotated = createSession(result.cashier);
        opts.repo.appendAuditLog(result.cashier.id, 'CASHIER_LOGIN', {
          terminalId: resolveTerminalId(),
        });
        sendJson(
          res,
          200,
          { ...result, csrfToken: rotated.csrfToken },
          { 'Set-Cookie': sessionCookieHeader(rotated.id) },
        );
        return;
      }

      if (req.method === 'POST' && pathname === '/api/auth/logout') {
        const session = getValidSession(req);
        if (session) {
          if (session.cashier) {
            opts.repo.appendAuditLog(session.cashier.id, 'CASHIER_LOCK', {
              terminalId: resolveTerminalId(),
            });
          }
          sessions.delete(session.id);
        }
        sendJson(res, 200, { ok: true }, { 'Set-Cookie': clearSessionCookieHeader() });
        return;
      }

      if (req.method === 'POST' && pathname === '/api/auth/unlock') {
        if (!opts.authService) {
          sendJson(res, 200, { ok: true });
          return;
        }
        const body = await readJson(req);
        const supId = verifySupervisorCredentials(body.supervisorId, body.supervisorPin);
        if (!supId) {
          sendJson(res, 403, { error: 'Invalid supervisor PIN.' });
          return;
        }
        opts.authService.unlockCashierBySupervisor(String(body.targetCashierId ?? ''));
        opts.repo.appendAuditLog(supId, 'SUPERVISOR_UNLOCK', {
          targetCashierId: String(body.targetCashierId ?? ''),
        });
        sendJson(res, 200, { ok: true });
        return;
      }

      if (req.method === 'GET' && pathname === '/api/users') {
        if (!requireSupervisor(req, res, 'GET /api/users')) return;
        const users = opts.repo.listCashiers().map((u) => ({
          id: u.id,
          name: u.name,
          surname: u.surname,
          othernames: u.othernames,
          phone: u.phone,
          role: u.role,
          status: u.status,
          failedAttempts: u.failedAttempts,
          lockedUntil: u.lockedUntil,
        }));
        sendJson(res, 200, { users });
        return;
      }

      if (req.method === 'POST' && pathname === '/api/users') {
        const actor = requireSupervisor(req, res, 'POST /api/users');
        if (!actor) return;
        const body = await readJson(req);
        const surname = String(body.surname ?? '').trim();
        const othernames = String(body.othernames ?? '').trim();
        const phone = String(body.phone ?? '').trim();
        const name = `${othernames} ${surname}`.trim();
        const role = body.role === 'supervisor' ? 'supervisor' : 'cashier';
        const pin = String(body.pin ?? '').trim();
        if (!surname || !othernames || !phone || !/^\d{4,6}$/.test(pin)) {
          sendJson(res, 400, { error: 'Surname, other names, phone number, and a 4–6 digit numeric PIN are required.' });
          return;
        }
        const id = generateUuidv7();
        const salt = crypto.randomBytes(16).toString('hex');
        const secret = resolveTerminalSecret();
        const nowIso = new Date().toISOString();
        const expiresIso = new Date(Date.now() + 168 * 3600 * 1000).toISOString();
        opts.repo.upsertCashiers(
          [
            {
              user_id: id,
              name,
              surname,
              othernames,
              phone,
              role,
              status: 'active',
              offline_verifier: deriveOfflinePinVerifier(pin, salt, secret),
              salt,
              pin_version: 1,
              expires_at_utc: expiresIso,
            },
          ],
          nowIso,
        );
        opts.repo.appendAuditLog(actor.id, 'CASHIER_CREATED', { id, surname, othernames, phone, role }, true);
        sendJson(res, 201, { id, name, surname, othernames, phone, role, status: 'active' });
        return;
      }

      const userEditMatch = pathname.match(/^\/api\/users\/([^/]+)$/);
      if (req.method === 'PUT' && userEditMatch) {
        const actor = requireSupervisor(req, res, 'PUT /api/users/:id');
        if (!actor) return;
        const targetId = decodeURIComponent(userEditMatch[1]!);
        const existing = opts.db
          .prepare('SELECT id FROM cached_cashiers WHERE id = ?')
          .get(targetId) as { id: string } | undefined;
        if (!existing) {
          sendJson(res, 404, { error: 'Cashier not found.' });
          return;
        }
        const body = await readJson(req);
        const surname = String(body.surname ?? '').trim();
        const othernames = String(body.othernames ?? '').trim();
        const phone = String(body.phone ?? '').trim();
        const name = `${othernames} ${surname}`.trim();
        const role = body.role === 'supervisor' ? 'supervisor' : 'cashier';
        const pin = typeof body.pin === 'string' ? body.pin.trim() : '';
        if (!surname || !othernames || !phone) {
          sendJson(res, 400, { error: 'Surname, other names, and phone number are required.' });
          return;
        }
        if (pin !== '' && !/^\d{4,6}$/.test(pin)) {
          sendJson(res, 400, { error: 'PIN must be a 4–6 digit number.' });
          return;
        }
        if (pin !== '') {
          const salt = crypto.randomBytes(16).toString('hex');
          const secret = resolveTerminalSecret();
          const verifier = deriveOfflinePinVerifier(pin, salt, secret);
          opts.db
            .prepare(
              `UPDATE cached_cashiers
               SET name = ?, surname = ?, othernames = ?, phone = ?, role = ?, salt = ?, offline_verifier = ?, pin_version = pin_version + 1, failed_attempts = 0, locked_until = NULL
               WHERE id = ?`,
            )
            .run(name, surname, othernames, phone, role, salt, verifier, targetId);
        } else {
          opts.db
            .prepare(
              `UPDATE cached_cashiers
               SET name = ?, surname = ?, othernames = ?, phone = ?, role = ?
               WHERE id = ?`,
            )
            .run(name, surname, othernames, phone, role, targetId);
        }
        opts.repo.appendAuditLog(
          actor.id,
          'CASHIER_UPDATED',
          { targetId, surname, othernames, phone, role, pinChanged: pin !== '' },
          true,
        );
        sendJson(res, 200, { id: targetId, name, surname, othernames, phone, role });
        return;
      }

      const userStatusMatch = pathname.match(/^\/api\/users\/([^/]+)\/status$/);
      if (req.method === 'POST' && userStatusMatch) {
        const actor = requireSupervisor(req, res, 'POST /api/users/:id/status');
        if (!actor) return;
        const targetId = decodeURIComponent(userStatusMatch[1]!);
        const body = await readJson(req);
        const status = body.status === 'revoked' ? 'revoked' : 'active';
        opts.db
          .prepare('UPDATE cached_cashiers SET status = ?, failed_attempts = 0, locked_until = NULL WHERE id = ?')
          .run(status, targetId);
        if (status === 'revoked') {
          invalidateCashierSessions([targetId]);
        }
        opts.repo.appendAuditLog(actor.id, 'CASHIER_STATUS_CHANGED', { targetId, status }, true);
        sendJson(res, 200, { ok: true });
        return;
      }

      if (req.method === 'GET' && pathname === '/api/products') {
        if (!requireCashier(req, res)) return;
        const q = (url.searchParams.get('q') ?? '').trim();
        const page = Math.max(1, Math.floor(Number(url.searchParams.get('page') ?? 1) || 1));
        const limit = Math.min(200, Math.max(1, Math.floor(Number(url.searchParams.get('limit') ?? 50) || 50)));
        const offset = (page - 1) * limit;
        const products = opts.repo.searchProducts(q, limit, offset);
        const total = opts.repo.countProducts(q);
        sendJson(res, 200, { products, total, page, limit });
        return;
      }

      if (req.method === 'GET' && pathname === '/api/products/negative-stock') {
        if (!requireCashier(req, res)) return;
        sendJson(res, 200, { items: opts.repo.listNegativeStockAlerts() });
        return;
      }

      if (req.method === 'GET' && pathname === '/api/products/stock-movements') {
        if (!requireSupervisor(req, res, 'GET /api/products/stock-movements')) return;
        sendJson(res, 200, { movements: opts.repo.listStockMovements(200) });
        return;
      }

      if (req.method === 'POST' && pathname === '/api/products/stock-adjust') {
        const actor = requireSupervisor(req, res, 'POST /api/products/stock-adjust');
        if (!actor) return;
        const body = await readJson(req);
        const variantId = typeof body.variantId === 'string' ? body.variantId.trim() : '';
        const movementType = String(body.movementType ?? '') as StockMovementType;
        const deltaQty = Math.round(Number(body.deltaQty));
        const reason = typeof body.reason === 'string' ? body.reason.trim().slice(0, 200) : '';
        if (!variantId) {
          throw new RangeError('variantId is required.');
        }
        if (
          !['RESTOCK', 'ADJUSTMENT', 'DAMAGED', 'EXPIRED', 'STOCK_COUNT_RECONCILIATION'].includes(movementType)
        ) {
          throw new RangeError('Invalid movementType.');
        }
        const movement = opts.repo.adjustStock({
          variantId,
          movementType,
          deltaQty,
          reason,
          actorId: actor.id,
        });
        sendJson(res, 201, { movement });
        return;
      }

      const barcodeMatch = pathname.match(/^\/api\/products\/barcode\/([^/]+)$/);
      if (req.method === 'GET' && barcodeMatch) {
        if (!requireCashier(req, res)) return;
        const product = opts.repo.findProductByBarcode(decodeURIComponent(barcodeMatch[1]!));
        if (!product) {
          sendJson(res, 404, { error: 'Product not found' });
          return;
        }
        sendJson(res, 200, { product });
        return;
      }

      if (req.method === 'POST' && pathname === '/api/payments/momo/initiate') {
        if (!requireCashier(req, res)) return;
        if (!opts.onInitiateMomo) {
          sendJson(res, 503, {
            code: 'OFFLINE_MOMO_UNAVAILABLE',
            error:
              'Offline mode: live Mobile Money confirmation is unavailable. Accept Cash or use Supervisor Override with verified customer SMS proof.',
          });
          return;
        }
        const body = await readJson(req);
        const amountMinor = Math.round(Number(body.amountMinor ?? 0));
        const customerPhone = typeof body.customerPhone === 'string' ? body.customerPhone.trim() : '';
        const provider = (
          body.provider === 'hubtel' || body.provider === 'paystack' ? body.provider : 'simulator'
        ) as PaymentProviderId;
        if (!Number.isInteger(amountMinor) || amountMinor <= 0 || !customerPhone) {
          throw new RangeError('Valid positive amountMinor and customerPhone are required.');
        }
        const paymentId = generateUuidv7();
        const statusRes = await opts.onInitiateMomo({
          sale_id: typeof body.saleId === 'string' && isValidUuidv7(body.saleId) ? body.saleId : generateUuidv7(),
          payment_id: paymentId,
          provider,
          amount_minor: amountMinor,
          currency: 'GHS',
          customer_phone: customerPhone,
          idempotency_key: generateUuidv7(),
        });
        verifiedMomoPayments.set(statusRes.payment_id, statusRes);
        sendJson(res, 200, statusRes);
        return;
      }

      const momoStatusMatch = pathname.match(/^\/api\/payments\/([^/]+)\/status$/);
      if (req.method === 'GET' && momoStatusMatch) {
        if (!requireCashier(req, res)) return;
        if (!opts.onCheckMomoStatus) {
          sendJson(res, 503, {
            code: 'OFFLINE_MOMO_UNAVAILABLE',
            error: 'Offline mode: live Mobile Money verification is unavailable.',
          });
          return;
        }
        const paymentId = decodeURIComponent(momoStatusMatch[1]!);
        const statusRes = await opts.onCheckMomoStatus(paymentId);
        verifiedMomoPayments.set(statusRes.payment_id, statusRes);
        sendJson(res, 200, statusRes);
        return;
      }

      if (req.method === 'GET' && pathname === '/api/outbox') {
        if (!requireCashier(req, res)) return;
        const diagnostics = opts.repo.getOutboxDiagnostics();
        const events = opts.repo.listOutboxEvents(100).map((ev) => ({
          ...ev,
          attemptHistory: opts.repo.listOutboxAttempts(ev.id),
        }));
        sendJson(res, 200, { diagnostics, events });
        return;
      }

      const outboxRetryMatch = pathname.match(/^\/api\/outbox\/([^/]+)\/retry$/);
      if (req.method === 'POST' && outboxRetryMatch) {
        const actor = requireSupervisor(req, res, 'POST /api/outbox/:id/retry');
        if (!actor) return;
        const opId = decodeURIComponent(outboxRetryMatch[1]!);
        const requeued = opts.repo.retryQuarantinedOperation(opId, actor.id);
        if (!requeued) {
          sendJson(res, 404, { error: 'Quarantined outbox operation not found.' });
          return;
        }
        const syncRes = opts.onSyncNow ? await opts.onSyncNow() : { synced: 0 };
        sendJson(res, 200, { requeued: 1, ...syncRes });
        return;
      }

      if (req.method === 'GET' && pathname === '/api/dashboard/analytics') {
        const auth = requireCashier(req, res);
        if (!auth) return;
        const isPrivileged = isPrivilegedRole(auth.cashier.role);
        const cashierFilter = isPrivileged ? '' : 'AND s.cashier_id = ?';
        const cashierArgs = isPrivileged ? [] : [auth.cashier.id];

        const topProducts = opts.db
          .prepare(
            `SELECT i.sku_snapshot AS sku,
                    i.name_snapshot AS name,
                    SUM(i.quantity) AS unitsSold,
                    SUM(i.line_total_minor) AS revenueMinor
             FROM local_sale_items i
             JOIN local_sales s ON s.id = i.sale_id
             WHERE s.status != 'VOIDED' ${cashierFilter}
             GROUP BY i.variant_id, i.name_snapshot
             ORDER BY unitsSold DESC, revenueMinor DESC
             LIMIT 5`,
          )
          .all(...cashierArgs) as Array<{ sku: string; name: string; unitsSold: number; revenueMinor: number }>;

        const paymentMix = opts.db
          .prepare(
            `SELECT COALESCE(p.method, 'CASH') AS method,
                    COUNT(DISTINCT s.id) AS orders,
                    COALESCE(SUM(s.total_minor), 0) AS totalMinor
             FROM local_sales s
             LEFT JOIN local_payments p ON p.sale_id = s.id
             WHERE s.status != 'VOIDED' ${cashierFilter}
             GROUP BY COALESCE(p.method, 'CASH')
             ORDER BY totalMinor DESC`,
          )
          .all(...cashierArgs) as Array<{ method: string; orders: number; totalMinor: number }>;

        const weekStartIso = new Date(Date.now() - 6 * 24 * 3600 * 1000).toISOString().slice(0, 10);
        const dailyTrend = opts.db
          .prepare(
            `SELECT substr(s.created_at, 1, 10) AS day,
                    COUNT(*) AS orders,
                    COALESCE(SUM(s.total_minor), 0) AS totalMinor
             FROM local_sales s
             WHERE s.status != 'VOIDED' AND substr(s.created_at, 1, 10) >= ? ${cashierFilter}
             GROUP BY substr(s.created_at, 1, 10)
             ORDER BY day ASC`,
          )
          .all(weekStartIso, ...cashierArgs) as Array<{ day: string; orders: number; totalMinor: number }>;

        const summaryRow = opts.db
          .prepare(
            `SELECT COUNT(*) AS totalOrders,
                    COALESCE(SUM(s.total_minor), 0) AS totalRevenueMinor
             FROM local_sales s
             WHERE s.status != 'VOIDED' ${cashierFilter}`,
          )
          .get(...cashierArgs) as { totalOrders: number; totalRevenueMinor: number };

        const unitsRow = opts.db
          .prepare(
            `SELECT COALESCE(SUM(i.quantity), 0) AS totalUnitsSold
             FROM local_sale_items i
             JOIN local_sales s ON s.id = i.sale_id
             WHERE s.status != 'VOIDED' ${cashierFilter}`,
          )
          .get(...cashierArgs) as { totalUnitsSold: number };

        const totalOrders = Number(summaryRow?.totalOrders ?? 0);
        const totalRevenueMinor = Number(summaryRow?.totalRevenueMinor ?? 0);
        const avgBasketMinor = totalOrders > 0 ? Math.round(totalRevenueMinor / totalOrders) : 0;

        sendJson(res, 200, {
          topProducts,
          paymentMix,
          dailyTrend,
          summary: {
            totalOrders,
            totalRevenueMinor,
            avgBasketMinor,
            totalUnitsSold: Number(unitsRow?.totalUnitsSold ?? 0),
          },
        });
        return;
      }

      if (req.method === 'GET' && pathname === '/api/sales') {
        const auth = requireCashier(req, res);
        if (!auth) return;
        const isPrivileged = isPrivilegedRole(auth.cashier.role);
        const quarantinedRows = opts.db
          .prepare("SELECT aggregate_id, last_error FROM outbox_events WHERE event_type = 'SALE_COMPLETED' AND status = 'QUARANTINED'")
          .all() as Array<{ aggregate_id: string; last_error: string | null }>;
        const quarantinedMap = new Map(quarantinedRows.map((r) => [r.aggregate_id, r.last_error ?? 'Quarantined']));

        const paymentsBySale = new Map<string, { method: string; status: string; goodsReleasedOverride: boolean }>();
        const payRows = opts.db
          .prepare('SELECT sale_id, method, status, goods_released_override FROM local_payments')
          .all() as Array<{ sale_id: string; method: string; status: string; goods_released_override: number }>;
        for (const p of payRows) {
          paymentsBySale.set(p.sale_id, {
            method: p.method,
            status: p.status,
            goodsReleasedOverride: Number(p.goods_released_override) === 1,
          });
        }

        const allSales = opts.repo.listSales().map((s) => {
          const qReason = quarantinedMap.get(s.id);
          const isQ = Boolean(qReason) && s.syncStatus !== 'SYNCED';
          const pay = paymentsBySale.get(s.id);
          return {
            ...s,
            paymentMethod: pay?.method ?? 'CASH',
            paymentStatus: pay?.status ?? 'confirmed',
            goodsReleasedOverride: pay?.goodsReleasedOverride ?? false,
            syncStatus: isQ ? ('QUARANTINED' as const) : s.syncStatus,
            ...(isQ ? { quarantineReason: qReason } : {}),
          };
        });
        const sales = isPrivileged ? allSales : allSales.filter((s) => s.cashierId === auth.cashier.id);
        sendJson(res, 200, { sales });
        return;
      }

      const saleDetailMatch = pathname.match(/^\/api\/sales\/([^/]+)$/);
      if (req.method === 'GET' && saleDetailMatch) {
        const auth = requireCashier(req, res);
        if (!auth) return;
        const saleId = decodeURIComponent(saleDetailMatch[1]!);
        const sale = opts.repo.listSales().find((s) => s.id === saleId);
        if (!sale) {
          sendJson(res, 404, { error: 'Sale not found' });
          return;
        }
        const isPrivileged = isPrivilegedRole(auth.cashier.role);
        if (!isPrivileged && sale.cashierId !== auth.cashier.id) {
          opts.repo.appendAuditLog(auth.cashier.id, 'AUTHORIZATION_DENIED', {
            action: 'GET /api/sales/:id',
            saleId: sale.id,
          });
          sendJson(res, 403, { error: 'Forbidden: you can only view your own sales.' });
          return;
        }
        const itemRows = opts.db
          .prepare('SELECT * FROM local_sale_items WHERE sale_id = ? ORDER BY line_index ASC')
          .all(sale.id) as Array<Record<string, unknown>>;
        const payment = opts.db
          .prepare(
            'SELECT method, received_minor, change_minor, provider, provider_ref, status, goods_released_override, override_reason FROM local_payments WHERE sale_id = ? LIMIT 1',
          )
          .get(sale.id) as Record<string, unknown> | undefined;
        const returns = opts.repo.listReturns().filter((r) => r.saleId === sale.id);

        sendJson(res, 200, {
          sale,
          items: itemRows.map((r) => ({
            id: String(r.id),
            variantId: String(r.variant_id),
            name: String(r.name_snapshot),
            sku: String(r.sku_snapshot),
            taxClass: String(r.tax_class),
            quantity: Number(r.quantity),
            unitPriceMinor: Number(r.unit_price_minor),
            lineDiscountMinor: Number(r.line_discount_minor ?? 0),
            lineTotalMinor: Number(r.line_total_minor),
          })),
          paymentMethod: payment?.method === 'MOMO' ? 'MOMO' : 'CASH',
          paymentProvider: payment?.provider ? String(payment.provider) : undefined,
          paymentReference: payment?.provider_ref ? String(payment.provider_ref) : undefined,
          paymentStatus: payment?.status ? String(payment.status) : 'confirmed',
          goodsReleasedOverride: Number(payment?.goods_released_override ?? 0) === 1,
          overrideReason: payment?.override_reason ? String(payment.override_reason) : undefined,
          receivedMinor: payment ? Number(payment.received_minor) : sale.totalMinor,
          changeMinor: payment ? Number(payment.change_minor) : 0,
          returns,
          printerSettings: opts.getPrinterSettings(),
        });
        return;
      }

      if (req.method === 'POST' && pathname === '/api/sales') {
        const auth = requireCashier(req, res);
        if (!auth) return;
        const shiftState = inspectTerminalShiftState();
        if (shiftState.integrityError) {
          sendJson(res, 409, { error: 'Multiple open shifts detected for terminal. Supervisor reconciliation required.' });
          return;
        }
        if (
          !activeShiftId ||
          !shiftState.openShift ||
          shiftState.openShift.id !== activeShiftId ||
          shiftState.openShift.cashier_id !== auth.cashier.id
        ) {
          sendJson(res, 400, { error: 'Open or resume your shift before completing a sale.' });
          return;
        }

        const body = await readJson(req);
        if (!Array.isArray(body.items) || body.items.length === 0) {
          throw new RangeError('items must be a non-empty array.');
        }
        const validatedItems: CartItemInput[] = body.items.map((raw, idx) => {
          if (!raw || typeof raw !== 'object') {
            throw new RangeError(`items[${idx}] must be an object.`);
          }
          const item = raw as Record<string, unknown>;
          const variantId = typeof item.variantId === 'string' ? item.variantId.trim() : '';
          const quantity = Number(item.quantity);
          const discountMinor = item.discountMinor === undefined ? 0 : Number(item.discountMinor);
          if (!variantId) {
            throw new RangeError(`items[${idx}].variantId is required.`);
          }
          if (!Number.isInteger(quantity) || quantity <= 0) {
            throw new RangeError(`items[${idx}].quantity must be a positive integer.`);
          }
          if (!Number.isInteger(discountMinor) || discountMinor < 0) {
            throw new RangeError(`items[${idx}].discountMinor must be a non-negative integer.`);
          }
          return { variantId, quantity, discountMinor };
        });

        const orderDiscountMinor = body.orderDiscountMinor === undefined ? 0 : Math.round(Number(body.orderDiscountMinor));
        if (!Number.isInteger(orderDiscountMinor) || orderDiscountMinor < 0) {
          throw new RangeError('orderDiscountMinor must be a non-negative integer.');
        }

        const paymentMethod: 'CASH' | 'MOMO' = body.paymentMethod === 'MOMO' ? 'MOMO' : 'CASH';
        const paymentProvider =
          typeof body.paymentProvider === 'string' && body.paymentProvider.trim()
            ? body.paymentProvider.trim().slice(0, 64)
            : paymentMethod === 'MOMO'
              ? 'simulator'
              : undefined;
        const paymentReference =
          typeof body.paymentReference === 'string' && body.paymentReference.trim()
            ? body.paymentReference.trim().slice(0, 64)
            : undefined;
        const paymentId = typeof body.paymentId === 'string' && body.paymentId.trim() ? body.paymentId.trim() : undefined;

        let momoStatus: MomoPaymentStatusResponse['status'] = 'confirmed';
        let goodsReleasedOverride = false;
        let overrideBy: string | undefined;
        let overrideReason: string | undefined;

        if (paymentMethod === 'MOMO') {
          if (!paymentReference) {
            throw new RangeError('Mobile Money transaction reference is required.');
          }
          const cachedVerified = paymentId ? verifiedMomoPayments.get(paymentId) : undefined;
          const isServerConfirmed = cachedVerified?.status === 'confirmed';

          if (isServerConfirmed) {
            momoStatus = 'confirmed';
          } else if (body.goodsReleasedOverride === true) {
            overrideReason = typeof body.overrideReason === 'string' ? body.overrideReason.trim().slice(0, 240) : '';
            if (!overrideReason) {
              throw new RangeError('Non-empty override reason is required for MoMo supervisor override.');
            }
            if (isPrivilegedRole(auth.cashier.role)) {
              overrideBy = auth.cashier.id;
            } else {
              overrideBy = verifySupervisorCredentials(body.supervisorId, body.supervisorPin);
            }
            if (!overrideBy) {
              opts.repo.appendAuditLog(auth.cashier.id, 'AUTHORIZATION_DENIED', {
                action: 'POST /api/sales#momo-override',
                paymentReference,
              });
              sendJson(res, 403, {
                error: 'Supervisor approval (ID & PIN) is required to release goods before live MoMo confirmation.',
              });
              return;
            }
            momoStatus = cachedVerified?.status ?? 'pending';
            goodsReleasedOverride = true;
          } else {
            const offlineMsg = !opts.onInitiateMomo
              ? 'Offline mode: live Mobile Money confirmation is unavailable. Use Cash or Supervisor Override.'
              : 'Mobile Money payment is not yet confirmed by the provider. Wait for confirmation or authorize Supervisor Override.';
            sendJson(res, 409, {
              code: 'MOMO_CONFIRMATION_REQUIRED',
              error: offlineMsg,
            });
            return;
          }
        }

        const receivedMinor = paymentMethod === 'MOMO' ? 0 : Number(body.receivedMinor);
        if (paymentMethod === 'CASH' && (!Number.isInteger(receivedMinor) || receivedMinor < 0)) {
          throw new RangeError('receivedMinor must be a non-negative integer in minor units.');
        }

        const buyerName =
          typeof body.buyerName === 'string' && body.buyerName.trim()
            ? body.buyerName.trim().slice(0, 120)
            : undefined;
        const buyerTin =
          typeof body.buyerTin === 'string' && body.buyerTin.trim()
            ? body.buyerTin.trim().slice(0, 32)
            : undefined;

        const totalDiscountMinor =
          validatedItems.reduce((sum, it) => sum + (it.discountMinor ?? 0), 0) + orderDiscountMinor;
        let discountReason: string | undefined;
        let discountAuthorizedBy: string | undefined;
        if (totalDiscountMinor > 0) {
          discountReason = typeof body.discountReason === 'string' ? body.discountReason.trim().slice(0, 200) : '';
          if (!discountReason) {
            throw new RangeError('Discount reason is required when applying a discount.');
          }
          const discountLimitMinor = Number(opts.repo.getSetting('cashier_discount_limit_minor') ?? 0);
          if (isPrivilegedRole(auth.cashier.role)) {
            discountAuthorizedBy = auth.cashier.id;
          } else if (totalDiscountMinor > discountLimitMinor) {
            discountAuthorizedBy = verifySupervisorCredentials(body.supervisorId, body.supervisorPin);
            if (!discountAuthorizedBy) {
              opts.repo.appendAuditLog(auth.cashier.id, 'AUTHORIZATION_DENIED', {
                action: 'POST /api/sales#discount',
                shiftId: activeShiftId,
                totalDiscountMinor,
                limitMinor: discountLimitMinor,
              });
              sendJson(res, 403, {
                error: `Supervisor approval (ID & PIN) is required for discounts above GHS ${(discountLimitMinor / 100).toFixed(2)}.`,
              });
              return;
            }
          } else {
            discountAuthorizedBy = auth.cashier.id;
          }
        }

        const pricesIncludeTax = opts.repo.getSetting('prices_include_tax') !== 'false';
        const result = await opts.controller.completeSale({
          terminalId: resolveTerminalId(),
          cashierId: auth.cashier.id,
          shiftId: activeShiftId,
          pricesIncludeTax,
          items: validatedItems,
          orderDiscountMinor,
          receivedMinor,
          buyerName,
          buyerTin,
          paymentMethod,
          paymentProvider,
          paymentReference,
          paymentId,
          momoStatus,
          goodsReleasedOverride,
          overrideBy,
          overrideReason,
          discountReason,
          discountAuthorizedBy,
        });
        sendJson(res, 201, result);
        return;
      }

      const voidMatch = pathname.match(/^\/api\/sales\/([^/]+)\/void$/);
      if (req.method === 'POST' && voidMatch) {
        const actor = requireSupervisor(req, res, 'POST /api/sales/:id/void');
        if (!actor) return;
        const saleId = decodeURIComponent(voidMatch[1]!);
        const body = await readJson(req);
        const reason = typeof body.reason === 'string' ? body.reason.trim() : '';
        const result = opts.controller.voidSale({
          saleId,
          reason,
          actorId: actor.id,
          approvedBy: actor.id,
        });
        sendJson(res, 200, { ok: true, ...result });
        return;
      }

      const returnMatch = pathname.match(/^\/api\/sales\/([^/]+)\/returns$/);
      if (req.method === 'POST' && returnMatch) {
        const actor = requireSupervisor(req, res, 'POST /api/sales/:id/returns');
        if (!actor) return;
        const saleId = decodeURIComponent(returnMatch[1]!);
        const body = await readJson(req);
        const reason = typeof body.reason === 'string' ? body.reason.trim() : '';
        const restock = body.restock !== false;
        if (!Array.isArray(body.items) || body.items.length === 0) {
          throw new RangeError('Return items must be a non-empty array.');
        }
        const items = body.items.map((raw, idx) => {
          if (!raw || typeof raw !== 'object') {
            throw new RangeError(`items[${idx}] must be an object.`);
          }
          const obj = raw as Record<string, unknown>;
          return {
            saleItemId: String(obj.saleItemId ?? ''),
            quantity: Number(obj.quantity),
          };
        });
        const ret = await opts.controller.createReturn({
          saleId,
          reason,
          actorId: actor.id,
          approvedBy: actor.id,
          items,
          restock,
        });
        sendJson(res, 201, { return: ret });
        return;
      }

      const reprintMatch = pathname.match(/^\/api\/sales\/([^/]+)\/reprint$/);
      if (req.method === 'POST' && reprintMatch) {
        const auth = requireCashier(req, res);
        if (!auth) return;
        const saleId = decodeURIComponent(reprintMatch[1]!);
        const sale = opts.repo.listSales().find((s) => s.id === saleId);
        if (!sale) {
          sendJson(res, 404, { error: 'Sale not found' });
          return;
        }
        if (!isPrivilegedRole(auth.cashier.role) && sale.cashierId !== auth.cashier.id) {
          opts.repo.appendAuditLog(auth.cashier.id, 'AUTHORIZATION_DENIED', {
            action: 'POST /api/sales/:id/reprint',
            saleId: sale.id,
          });
          sendJson(res, 403, { error: 'Forbidden: you can only reprint your own sales.' });
          return;
        }
        try {
          await opts.controller.reprintReceipt(saleId, auth.cashier.id);
          sendJson(res, 200, { ok: true, printStatus: 'PRINTED' });
        } catch (err) {
          const printError = err instanceof Error ? err.message : 'Printer unavailable';
          logger.warn('RECEIPT_REPRINT_FAILED', { saleId: sale.id, error: printError });
          sendJson(res, 200, { ok: false, printStatus: 'FAILED', printError });
        }
        return;
      }

      if (req.method === 'POST' && pathname === '/api/shifts/open') {
        const auth = requireCashier(req, res);
        if (!auth) return;
        const shiftState = inspectTerminalShiftState();
        if (shiftState.integrityError) {
          sendJson(res, 409, { error: 'Multiple open shifts detected for terminal. Supervisor reconciliation required.' });
          return;
        }
        if (shiftState.openShift) {
          sendJson(res, 409, {
            error: 'An open shift already exists for this terminal. Resume or close it before opening another.',
            shiftId: shiftState.openShift.id,
          });
          return;
        }
        const body = await readJson(req);
        activeShiftId = opts.controller.openShift(
          resolveTerminalId(),
          auth.cashier.id,
          Number(body.openingFloatMinor ?? 0),
        );
        sendJson(res, 201, { shiftId: activeShiftId });
        return;
      }

      if (req.method === 'POST' && pathname === '/api/shifts/resume') {
        const auth = requireCashier(req, res);
        if (!auth) return;
        const shiftState = inspectTerminalShiftState();
        if (shiftState.integrityError) {
          sendJson(res, 409, { error: 'Multiple open shifts detected for terminal. Supervisor reconciliation required.' });
          return;
        }
        if (!shiftState.openShift) {
          sendJson(res, 404, { error: 'No open shift found to resume on this terminal.' });
          return;
        }
        const shift = shiftState.openShift;
        if (shift.cashier_id === auth.cashier.id) {
          activeShiftId = shift.id;
          opts.repo.appendAuditLog(auth.cashier.id, 'SHIFT_RESUMED', {
            shiftId: shift.id,
            terminalId: resolveTerminalId(),
          });
          sendJson(res, 200, { shiftId: shift.id, cashierId: auth.cashier.id, resumed: true });
          return;
        }

        const body = await readJson(req);
        let supervisorId: string | null = null;
        if (isPrivilegedRole(auth.cashier.role) && body.supervisorOverride === true) {
          supervisorId = auth.cashier.id;
        }
        if (!supervisorId) {
          supervisorId = verifySupervisorCredentials(body.supervisorId, body.supervisorPin) ?? null;
        }
        if (!supervisorId) {
          opts.repo.appendAuditLog(auth.cashier.id, 'AUTHORIZATION_DENIED', {
            action: 'POST /api/shifts/resume',
            shiftId: shift.id,
            ownerCashierId: shift.cashier_id,
          });
          sendJson(res, 403, { error: 'Shift belongs to another cashier. Supervisor override required.' });
          return;
        }

        opts.db
          .prepare('UPDATE local_shifts SET cashier_id = ? WHERE id = ? AND closed_at IS NULL')
          .run(auth.cashier.id, shift.id);
        activeShiftId = shift.id;
        opts.repo.appendAuditLog(supervisorId, 'SHIFT_RECOVERY_OVERRIDE', {
          shiftId: shift.id,
          terminalId: resolveTerminalId(),
          previousCashierId: shift.cashier_id,
          newCashierId: auth.cashier.id,
        });
        sendJson(res, 200, { shiftId: shift.id, cashierId: auth.cashier.id, reassigned: true });
        return;
      }

      if (req.method === 'GET' && pathname === '/api/shifts/paid-outs') {
        const auth = requireCashier(req, res);
        if (!auth) return;
        const isPrivileged = isPrivilegedRole(auth.cashier.role);
        const rows = (
          isPrivileged
            ? opts.db
                .prepare(
                  `SELECT m.id, m.shift_id, m.movement_type, m.amount_minor, m.reason, m.actor_id, m.occurred_at_utc, c.name AS actor_name
                   FROM local_cash_movements m
                   LEFT JOIN cached_cashiers c ON c.id = m.actor_id
                   ORDER BY m.occurred_at_utc DESC
                   LIMIT 1000`,
                )
                .all()
            : opts.db
                .prepare(
                  `SELECT m.id, m.shift_id, m.movement_type, m.amount_minor, m.reason, m.actor_id, m.occurred_at_utc, c.name AS actor_name
                   FROM local_cash_movements m
                   LEFT JOIN cached_cashiers c ON c.id = m.actor_id
                   WHERE m.actor_id = ?
                   ORDER BY m.occurred_at_utc DESC
                   LIMIT 1000`,
                )
                .all(auth.cashier.id)
        ) as Array<Record<string, unknown>>;

        sendJson(res, 200, {
          records: rows.map((r) => ({
            id: String(r.id),
            shiftId: String(r.shift_id),
            movementType: String(r.movement_type),
            amountMinor: Number(r.amount_minor),
            reference: String(r.reason),
            actorId: String(r.actor_id),
            actorName: r.actor_name ? String(r.actor_name) : String(r.actor_id),
            createdAt: String(r.occurred_at_utc),
          })),
        });
        return;
      }

      if (req.method === 'POST' && pathname === '/api/shifts/paid-out') {
        const auth = requireCashier(req, res);
        if (!auth) return;
        const shiftState = inspectTerminalShiftState();
        if (shiftState.integrityError) {
          sendJson(res, 409, { error: 'Multiple open shifts detected for terminal. Supervisor reconciliation required.' });
          return;
        }
        if (!activeShiftId || !shiftState.openShift || shiftState.openShift.id !== activeShiftId) {
          sendJson(res, 400, { error: 'No active shift.' });
          return;
        }
        const body = await readJson(req);
        const movementType: CashMovementType =
          body.movementType === 'PAID_IN' || body.movementType === 'DROP' ? body.movementType : 'PAID_OUT';
        const amountMinor = Math.round(Number(body.amountMinor ?? 0));
        const reference = typeof body.reference === 'string' ? body.reference.trim() : '';
        if (!reference) {
          throw new RangeError('Reference / reason is required for cash movements.');
        }

        const limitMinor = Number(opts.repo.getSetting('cashier_paid_out_limit_minor') ?? 5000);
        const isSup = isPrivilegedRole(auth.cashier.role);
        const needsSupervisor = !isSup && movementType !== 'PAID_IN' && amountMinor > limitMinor;

        let supervisorId: string | undefined;
        if (isSup) {
          supervisorId = auth.cashier.id;
        } else if (needsSupervisor) {
          supervisorId = verifySupervisorCredentials(body.supervisorId, body.supervisorPin);
        }
        if (needsSupervisor && !supervisorId) {
          opts.repo.appendAuditLog(auth.cashier.id, 'AUTHORIZATION_DENIED', {
            action: 'POST /api/shifts/paid-out',
            shiftId: activeShiftId,
            amountMinor,
            limitMinor,
          });
          sendJson(res, 403, {
            error: `Supervisor approval (ID & PIN) is required for cash paid out above GHS ${(limitMinor / 100).toFixed(2)}.`,
          });
          return;
        }

        const movement = opts.controller.recordCashMovement({
          shiftId: activeShiftId,
          movementType,
          amountMinor,
          reason: reference,
          actorId: auth.cashier.id,
          supervisorId: supervisorId ?? null,
        });
        sendJson(res, 200, { ok: true, movement });
        return;
      }

      if (req.method === 'POST' && pathname === '/api/shifts/close') {
        const auth = requireCashier(req, res);
        if (!auth) return;
        const shiftState = inspectTerminalShiftState();
        if (shiftState.integrityError) {
          sendJson(res, 409, { error: 'Multiple open shifts detected for terminal. Supervisor reconciliation required.' });
          return;
        }
        if (!activeShiftId || !shiftState.openShift || shiftState.openShift.id !== activeShiftId) {
          sendJson(res, 400, { error: 'No active shift.' });
          return;
        }
        if (shiftState.openShift.cashier_id !== auth.cashier.id && !isPrivilegedRole(auth.cashier.role)) {
          opts.repo.appendAuditLog(auth.cashier.id, 'AUTHORIZATION_DENIED', {
            action: 'POST /api/shifts/close',
            shiftId: activeShiftId,
          });
          sendJson(res, 403, { error: 'Only the shift owner or a supervisor can close this shift.' });
          return;
        }
        const body = await readJson(req);
        const z = opts.controller.closeShift(activeShiftId, auth.cashier.id, Number(body.closingCashMinor ?? 0));
        activeShiftId = null;
        sendJson(res, 200, z);
        return;
      }

      if (req.method === 'GET' && pathname === '/api/backups') {
        if (!requireSupervisor(req, res, 'GET /api/backups')) return;
        const integrityRow = opts.db.prepare('PRAGMA integrity_check(1)').get() as { integrity_check?: string } | undefined;
        const integrityOk = integrityRow?.integrity_check === 'ok';
        const periodicSettings = opts.getPeriodicBackupSettings ? opts.getPeriodicBackupSettings() : null;
        sendJson(res, 200, { integrityOk, ...(periodicSettings ? { periodicSettings } : {}) });
        return;
      }

      if (req.method === 'POST' && pathname === '/api/backups/schedule') {
        const actor = requireSupervisor(req, res, 'POST /api/backups/schedule');
        if (!actor) return;
        if (!opts.updatePeriodicBackupSettings || !opts.getPeriodicBackupSettings) {
          sendJson(res, 400, { error: 'Periodic backup scheduling is not configured on this server.' });
          return;
        }
        const body = await readJson(req);
        const frequency = body.frequency === 'daily' || body.frequency === 'weekly' ? body.frequency : 'off';
        const retainCount = Math.round(Number(body.retainCount ?? 7));
        if (!Number.isInteger(retainCount) || retainCount < 1 || retainCount > 90) {
          throw new RangeError('Retention count must be between 1 and 90.');
        }
        const current = opts.getPeriodicBackupSettings();
        const targetDir =
          typeof body.targetDir === 'string' && body.targetDir.trim() ? body.targetDir.trim() : current.targetDir;
        const passphrase =
          typeof body.passphrase === 'string' && body.passphrase.length > 0 ? body.passphrase : undefined;
        if (passphrase !== undefined && passphrase.length < 8) {
          throw new RangeError('Backup passphrase must be at least 8 characters.');
        }
        if (frequency !== 'off' && !passphrase && !current.hasPassphrase) {
          throw new RangeError('Set an encryption passphrase (min 8 characters) to enable scheduled backups.');
        }
        const updated = opts.updatePeriodicBackupSettings({ frequency, retainCount, targetDir, passphrase });
        opts.repo.appendAuditLog(actor.id, 'BACKUP_SCHEDULE_UPDATED', {
          frequency: updated.frequency,
          retainCount: updated.retainCount,
          targetDir: updated.targetDir,
          passphraseUpdated: Boolean(passphrase),
        });
        sendJson(res, 200, { ok: true, periodicSettings: updated });
        return;
      }

      if (req.method === 'POST' && pathname === '/api/backups/pick-folder') {
        if (!requireSupervisor(req, res, 'POST /api/backups/pick-folder')) return;
        if (!opts.onPickBackupFolder) {
          sendJson(res, 400, { error: 'Folder picker is not available on this server.' });
          return;
        }
        const body = await readJson(req);
        const currentPath = typeof body.currentPath === 'string' ? body.currentPath.trim() : undefined;
        const selected = await opts.onPickBackupFolder(currentPath);
        sendJson(res, 200, { canceled: !selected, path: selected });
        return;
      }

      if (req.method === 'POST' && pathname === '/api/backups/export') {
        const actor = requireSupervisor(req, res, 'POST /api/backups/export');
        if (!actor) return;
        const body = await readJson(req);
        const passphrase = typeof body.passphrase === 'string' ? body.passphrase : '';
        const { fileName, buffer } = createEncryptedSqliteBackupBuffer(opts.db, passphrase);
        opts.repo.appendAuditLog(actor.id, 'BACKUP_EXPORTED', { fileName, sizeBytes: buffer.length, encrypted: true });
        res.writeHead(200, {
          'Content-Type': 'application/octet-stream',
          'Content-Disposition': `attachment; filename="${fileName}"`,
          'Content-Length': String(buffer.length),
          'X-Backup-Filename': fileName,
          'Cache-Control': 'no-store',
        });
        res.end(buffer);
        return;
      }

      if (req.method === 'POST' && pathname === '/api/backups/restore-upload') {
        const actor = requireSupervisor(req, res, 'POST /api/backups/restore-upload');
        if (!actor) return;
        if (!opts.dbPath) {
          sendJson(res, 400, { error: 'Backup restore is not configured on this server.' });
          return;
        }
        const body = await readJson(req, 64 * 1024 * 1024);
        const fileName = typeof body.fileName === 'string' ? path.basename(body.fileName.trim()) : 'uploaded.esisamabak';
        const passphrase = typeof body.passphrase === 'string' ? body.passphrase : '';
        const dataBase64 = typeof body.dataBase64 === 'string' ? body.dataBase64 : '';
        if (!dataBase64 || !passphrase) {
          throw new RangeError('Encrypted backup file and passphrase are required.');
        }
        const encryptedPayload = Buffer.from(dataBase64, 'base64');
        verifyAndStageSqliteRestore(encryptedPayload, passphrase, opts.dbPath);
        opts.repo.appendAuditLog(actor.id, 'BACKUP_RESTORE_STAGED', { fileName, encrypted: true });
        sendJson(res, 200, { ok: true, fileName, restartRequired: true });
        return;
      }

      if (req.method === 'POST' && pathname === '/api/hardware/settings') {
        if (!requireSupervisor(req, res, 'POST /api/hardware/settings')) return;
        const body = await readJson(req);
        opts.updatePrinterSettings(body as Partial<PrinterSettings>);
        sendJson(res, 200, opts.getPrinterSettings());
        return;
      }

      if (req.method === 'POST' && pathname === '/api/hardware/test') {
        const actor = requireSupervisor(req, res, 'POST /api/hardware/test');
        if (!actor) return;
        const body = await readJson(req);
        await opts.controller.runHardwareTest(body.action as HardwareTestAction, actor.id);
        sendJson(res, 200, { ok: true });
        return;
      }

      if (req.method === 'POST' && pathname === '/api/sync/settings') {
        const actor = requireSupervisor(req, res, 'POST /api/sync/settings');
        if (!actor) return;
        const body = await readJson(req);
        const autoSyncEnabled = body.autoSyncEnabled !== false;
        const outboxIntervalSec = Math.round(Number(body.outboxIntervalSec ?? 30));
        const catalogueIntervalMin = Math.round(Number(body.catalogueIntervalMin ?? 5));
        if (!Number.isInteger(outboxIntervalSec) || outboxIntervalSec < 10 || outboxIntervalSec > 3600) {
          throw new RangeError('Outbox sync interval must be between 10 and 3600 seconds.');
        }
        if (!Number.isInteger(catalogueIntervalMin) || catalogueIntervalMin < 1 || catalogueIntervalMin > 1440) {
          throw new RangeError('Catalogue sync interval must be between 1 and 1440 minutes.');
        }

        opts.repo.setSetting('auto_sync_enabled', String(autoSyncEnabled));
        opts.repo.setSetting('outbox_interval_sec', String(outboxIntervalSec));
        opts.repo.setSetting('catalogue_interval_min', String(catalogueIntervalMin));
        if (body.cashierPaidOutLimitMinor !== undefined) {
          const limitMinor = Math.round(Number(body.cashierPaidOutLimitMinor));
          if (!Number.isInteger(limitMinor) || limitMinor < 0) {
            throw new RangeError('Cashier cash-out limit must be 0 or greater.');
          }
          opts.repo.setSetting('cashier_paid_out_limit_minor', String(limitMinor));
        }
        if (body.cashierDiscountLimitMinor !== undefined) {
          const discountLimitMinor = Math.round(Number(body.cashierDiscountLimitMinor));
          if (!Number.isInteger(discountLimitMinor) || discountLimitMinor < 0) {
            throw new RangeError('Cashier discount limit must be 0 or greater.');
          }
          opts.repo.setSetting('cashier_discount_limit_minor', String(discountLimitMinor));
        }

        const nextShopName = typeof body.shopName === 'string' ? body.shopName.trim() : '';
        const nextShopTin = typeof body.shopTin === 'string' ? body.shopTin.trim() : '';
        const nextBranchCode = typeof body.branchCode === 'string' ? body.branchCode.trim() : '';
        const nextTerminalCode = typeof body.terminalCode === 'string' ? body.terminalCode.trim() : '';
        if (nextBranchCode || nextTerminalCode) {
          const curId = opts.repo.getTerminalIdentity();
          opts.repo.setTerminalIdentity({
            ...curId,
            ...(nextBranchCode ? { branchCode: nextBranchCode } : {}),
            ...(nextTerminalCode ? { terminalCode: nextTerminalCode } : {}),
          });
        }
        if (nextShopName || nextShopTin || nextBranchCode || nextTerminalCode) {
          const curId = opts.repo.getTerminalIdentity();
          opts.updatePrinterSettings({
            ...(nextShopName ? { shopName: nextShopName } : {}),
            ...(nextShopTin ? { shopTin: nextShopTin } : {}),
            branchCode: curId.branchCode,
            terminalCode: curId.terminalCode,
          });
        }

        opts.repo.appendAuditLog(actor.id, 'SYNC_SETTINGS_UPDATED', {
          autoSyncEnabled,
          outboxIntervalSec,
          catalogueIntervalMin,
        });

        const updatedPrinter = opts.getPrinterSettings();
        const curId = opts.repo.getTerminalIdentity();
        sendJson(res, 200, {
          syncSettings: { autoSyncEnabled, outboxIntervalSec, catalogueIntervalMin },
          shopSettings: {
            shopName: updatedPrinter.shopName,
            shopTin: updatedPrinter.shopTin ?? '',
            branchCode: curId.branchCode,
            terminalCode: curId.terminalCode,
            cashierPaidOutLimitMinor: Number(opts.repo.getSetting('cashier_paid_out_limit_minor') ?? 5000),
          },
        });
        return;
      }

      if (req.method === 'POST' && pathname === '/api/sync/connection') {
        const actor = requireSupervisor(req, res, 'POST /api/sync/connection');
        if (!actor) return;
        const body = await readJson(req);
        const apiUrl = typeof body.apiUrl === 'string' ? body.apiUrl.trim() : '';
        if (!apiUrl) {
          throw new RangeError('Esisama Cloud API URL is required.');
        }
        let parsed: URL;
        try {
          parsed = new URL(apiUrl);
        } catch {
          throw new RangeError('Invalid Esisama API URL format.');
        }
        const isLocal =
          parsed.hostname === 'localhost' || parsed.hostname === '127.0.0.1' || parsed.hostname === '::1';
        const isProd = (process.env.ESISAMA_ENV || process.env.WOOPOS_ENV) === 'production';
        if (parsed.protocol !== 'https:' && !(parsed.protocol === 'http:' && isLocal && !isProd)) {
          throw new RangeError(
            'Remote Esisama API URL must use https:// (plain http:// is only allowed on localhost in development).',
          );
        }
        const terminalSecret =
          typeof body.terminalSecret === 'string' && body.terminalSecret.trim()
            ? body.terminalSecret.trim()
            : undefined;
        opts.updateConnectorSettings?.({ apiUrl: apiUrl.replace(/\/+$/, ''), terminalSecret });
        opts.repo.appendAuditLog(actor.id, 'CONNECTOR_SETTINGS_UPDATED', {
          apiUrl: apiUrl.replace(/\/+$/, ''),
          secretUpdated: Boolean(terminalSecret),
        });
        sendJson(res, 200, {
          connectorSettings: opts.getConnectorSettings
            ? opts.getConnectorSettings()
            : { apiUrl: apiUrl.replace(/\/+$/, ''), hasTerminalSecret: Boolean(terminalSecret || opts.terminalSecret) },
        });
        return;
      }

      if (req.method === 'POST' && pathname === '/api/gra/settings') {
        const actor = requireSupervisor(req, res, 'POST /api/gra/settings');
        if (!actor) return;
        const body = await readJson(req);
        const graMode: GraEvatMode =
          body.graMode === 'production' || body.graMode === 'sandbox' ? body.graMode : 'mock';
        const graUrl = typeof body.graUrl === 'string' ? body.graUrl.trim() : '';
        if (graMode !== 'mock' && !graUrl) {
          throw new RangeError('GRA E-VAT Endpoint URL is required for sandbox or production mode.');
        }
        if (graUrl) {
          let parsed: URL;
          try {
            parsed = new URL(graUrl);
          } catch {
            throw new RangeError('Invalid GRA E-VAT URL format.');
          }
          const isLocal =
            parsed.hostname === 'localhost' || parsed.hostname === '127.0.0.1' || parsed.hostname === '::1';
          const isProd = (process.env.ESISAMA_ENV || process.env.WOOPOS_ENV) === 'production';
          if (parsed.protocol !== 'https:' && !(parsed.protocol === 'http:' && isLocal && !isProd)) {
            throw new RangeError(
              'Remote GRA E-VAT URL must use https:// (plain http:// is only allowed on localhost in development).',
            );
          }
        }
        const graKey = typeof body.graKey === 'string' && body.graKey.trim() ? body.graKey.trim() : undefined;
        const normalizedUrl = graUrl.replace(/\/+$/, '');
        opts.updateGraSettings?.({ graMode, graUrl: normalizedUrl, graKey });
        opts.repo.appendAuditLog(actor.id, 'GRA_SETTINGS_UPDATED', {
          graMode,
          graUrl: normalizedUrl,
          keyUpdated: Boolean(graKey),
        });
        sendJson(res, 200, {
          graSettings: opts.getGraSettings
            ? opts.getGraSettings()
            : { graMode, graUrl: normalizedUrl || null, hasGraKey: Boolean(graKey) },
        });
        return;
      }

      if (req.method === 'POST' && pathname === '/api/sync/test') {
        const actor = requireSupervisor(req, res, 'POST /api/sync/test');
        if (!actor) return;
        if (!opts.onTestConnection) {
          sendJson(res, 400, { ok: false, error: 'Esisama API connection is not configured.' });
          return;
        }
        const body = await readJson(req);
        const apiUrl =
          typeof body.apiUrl === 'string' && body.apiUrl.trim()
            ? body.apiUrl.trim().replace(/\/+$/, '')
            : undefined;
        if (apiUrl) {
          let parsed: URL;
          try {
            parsed = new URL(apiUrl);
          } catch {
            throw new RangeError('Invalid Esisama API URL format.');
          }
          const isLocal =
            parsed.hostname === 'localhost' || parsed.hostname === '127.0.0.1' || parsed.hostname === '::1';
          const isProd = (process.env.ESISAMA_ENV || process.env.WOOPOS_ENV) === 'production';
          if (parsed.protocol !== 'https:' && !(parsed.protocol === 'http:' && isLocal && !isProd)) {
            throw new RangeError('Remote Esisama API URL must use https://.');
          }
        }
        const terminalSecret =
          typeof body.terminalSecret === 'string' && body.terminalSecret.trim()
            ? body.terminalSecret.trim()
            : undefined;
        const result = await opts.onTestConnection({ apiUrl, terminalSecret });
        sendJson(res, result.ok ? 200 : 400, result);
        return;
      }

      if (req.method === 'POST' && pathname === '/api/sync/retry-quarantined') {
        const actor = requireSupervisor(req, res, 'POST /api/sync/retry-quarantined');
        if (!actor) return;
        const requeued = opts.repo.retryAllQuarantined(actor.id);
        const syncRes = opts.onSyncNow ? await opts.onSyncNow() : { synced: 0 };
        sendJson(res, 200, { requeued, ...syncRes });
        return;
      }

      if (req.method === 'POST' && pathname === '/api/sync') {
        if (!requireCashier(req, res)) return;
        const result = opts.onSyncNow ? await opts.onSyncNow() : { synced: 0 };
        sendJson(res, 200, result);
        return;
      }

      if (req.method === 'GET' && pathname === '/api/onboarding/readiness') {
        const readiness = opts.getOnboardingReadiness
          ? opts.getOnboardingReadiness()
          : {
              needsOnboarding: false,
              paired: Boolean(opts.terminalSecret),
              apiUrl: opts.getConnectorSettings?.().apiUrl ?? null,
              terminalIdentity: opts.repo.getTerminalIdentity(),
              syncedCatalogueCount: opts.repo.countProducts(''),
              syncedCashierCount: opts.repo.listCashiers().length,
              entitlementValid: true,
              entitlementMode: opts.entitlements ? opts.entitlements.evaluateState(now()).mode : 'ACTIVE',
              hardwareTested: Boolean(opts.repo.getSetting('onboarding_hardware_tested_at')),
              offlineReady: opts.repo.listCashiers().length > 0,
              completed: opts.repo.getSetting('esisama_onboarding_completed') === 'true',
            };
        sendJson(res, 200, readiness);
        return;
      }

      if (req.method === 'POST' && pathname === '/api/onboarding/pair') {
        const curReadiness = opts.getOnboardingReadiness?.();
        const existingCashiers = opts.repo.listCashiers().length;
        if (curReadiness?.completed && existingCashiers > 0) {
          if (!requireSupervisor(req, res, 'POST /api/onboarding/pair')) return;
        }
        if (!opts.onPairTerminal) {
          sendJson(res, 503, { error: 'Terminal pairing handler is not configured.' });
          return;
        }
        const body = await readJson(req);
        const apiUrl = validateEsisamaApiUrl(typeof body.apiUrl === 'string' ? body.apiUrl : '');
        const pairingCode = typeof body.pairingCode === 'string' ? body.pairingCode.trim() : '';
        const deviceName = typeof body.deviceName === 'string' ? body.deviceName.trim() : undefined;
        if (!pairingCode) {
          throw new RangeError('Pairing code is required.');
        }
        const pairedMeta = await opts.onPairTerminal({ apiUrl, pairingCode, deviceName });
        const readiness = opts.getOnboardingReadiness ? opts.getOnboardingReadiness() : null;
        sendJson(res, 200, { paired: pairedMeta, readiness });
        return;
      }

      if (req.method === 'POST' && pathname === '/api/onboarding/sync') {
        const curReadiness = opts.getOnboardingReadiness?.();
        if (curReadiness?.completed && opts.repo.listCashiers().length > 0) {
          if (!requireCashier(req, res)) return;
        }
        if (!opts.onOnboardingSync) {
          sendJson(res, 503, { error: 'Onboarding sync handler is not configured.' });
          return;
        }
        const result = await opts.onOnboardingSync();
        const readiness = opts.getOnboardingReadiness ? opts.getOnboardingReadiness() : null;
        sendJson(res, 200, { ...result, readiness });
        return;
      }

      if (req.method === 'POST' && pathname === '/api/onboarding/hardware-test') {
        const curReadiness = opts.getOnboardingReadiness?.();
        if (curReadiness?.completed && opts.repo.listCashiers().length > 0) {
          if (!requireSupervisor(req, res, 'POST /api/onboarding/hardware-test')) return;
        }
        const body = await readJson(req);
        if (typeof body.printerName === 'string' && body.printerName.trim()) {
          opts.updatePrinterSettings({
            printerName: body.printerName.trim(),
            ...(body.paperWidth === '58mm' || body.paperWidth === '80mm'
              ? { paperWidth: body.paperWidth }
              : {}),
          });
        }
        const action: HardwareTestAction =
          body.action === 'open-drawer' ? 'open-drawer' : 'test-print';
        await opts.controller.runHardwareTest(action, 'onboarding-setup');
        const testedAt = new Date().toISOString();
        opts.repo.setSetting('onboarding_hardware_tested_at', testedAt);
        opts.repo.appendAuditLog('system', 'ONBOARDING_HARDWARE_TEST', { action, testedAt });
        const readiness = opts.getOnboardingReadiness ? opts.getOnboardingReadiness() : null;
        sendJson(res, 200, { ok: true, testedAt, readiness });
        return;
      }

      if (req.method === 'POST' && pathname === '/api/onboarding/complete') {
        const current = opts.getOnboardingReadiness ? opts.getOnboardingReadiness() : null;
        if (current && (!current.paired || current.syncedCashierCount === 0 || !current.offlineReady)) {
          throw new HttpClientError(
            409,
            'Terminal must be paired and have synced staff + valid offline entitlement before continuing.',
          );
        }
        if (!opts.onCompleteOnboarding) {
          opts.repo.setSetting('esisama_onboarding_completed', 'true');
          sendJson(res, 200, { completed: true });
          return;
        }
        try {
          const readiness = opts.onCompleteOnboarding();
          sendJson(res, 200, { completed: true, readiness });
        } catch (err) {
          if (err instanceof RangeError) {
            throw new HttpClientError(409, err.message);
          }
          throw err;
        }
        return;
      }

      sendJson(res, 404, { error: 'Not found' });
    } catch (err) {
      if (err instanceof HttpClientError) {
        sendJson(res, err.status, { error: err.message });
        return;
      }
      if (err instanceof EntitlementBlockedError) {
        sendJson(res, 403, { code: 'ENTITLEMENT_READ_ONLY', error: err.message });
        return;
      }
      if (err instanceof MomoConfirmationRequiredError) {
        sendJson(res, 409, { code: 'MOMO_CONFIRMATION_REQUIRED', error: err.message });
        return;
      }
      if (err instanceof SyncHttpError) {
        logger.error(`${req.method ?? 'HTTP'} ${pathname}`, err);
        sendJson(res, err.status >= 400 && err.status < 500 ? err.status : 502, { error: err.message });
        return;
      }
      if (err instanceof SyntaxError) {
        sendJson(res, 400, { error: 'Invalid JSON request body.' });
        return;
      }
      if (err instanceof RangeError) {
        sendJson(res, 400, { error: err.message });
        return;
      }
      if (
        err instanceof Error &&
        /^(Insufficient cash tender|Cannot complete sale|Active open shift|Shift |Product .* not (found|sellable)|Terminal .* already has an open shift|Sale .* not found)/.test(
          err.message,
        )
      ) {
        sendJson(res, 400, { error: err.message });
        return;
      }
      logger.error(`${req.method ?? 'HTTP'} ${pathname}`, err);
      sendJson(res, 500, { error: 'Internal server error' });
    }
  }) as PosUiServer;

  server.invalidateCashierSessions = invalidateCashierSessions;
  return server;
}
