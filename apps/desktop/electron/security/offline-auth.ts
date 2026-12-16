import crypto from 'node:crypto';
import type { DatabaseSync } from 'node:sqlite';
import { OFFLINE_GRACE_WINDOW_HOURS, type CashierRole, type TenantRole } from '@esisama/shared-types';
import type { MonotonicClockGuard } from './monotonic-clock.js';

export const DEFAULT_OFFLINE_TTL_HOURS = OFFLINE_GRACE_WINDOW_HOURS; // 168h (7 days, ADR-007)
export const MAX_FAILED_PIN_ATTEMPTS = 5;
export const LOCKOUT_DURATION_MS = 15 * 60 * 1000;

export interface OfflineAuthOptions {
  configuredTtlHours?: number;
  graOfflineAllowanceHours?: number;
}

export interface OfflineAuthResult {
  ok: boolean;
  reason?:
    | 'CASHIER_NOT_FOUND'
    | 'CASHIER_REVOKED'
    | 'LOCKED_OUT'
    | 'TTL_EXPIRED'
    | 'INVALID_PIN';
  cashier?: {
    id: string;
    name: string;
    role: TenantRole | CashierRole;
  };
  lockedUntil?: string;
  remainingAttempts?: number;
}

/**
 * Derives an offline PIN verifier using salted scrypt (ADR-007).
 * Rejects legacy weak HMAC-SHA256 derivation.
 */
export function deriveOfflinePinVerifier(
  pin: string,
  salt: string,
  terminalSecret = '',
): string {
  if (salt.startsWith('hmac-sha256:')) {
    throw new Error('Legacy hmac-sha256 offline PIN verifiers are no longer supported; use scrypt.');
  }
  const input = terminalSecret ? `${pin}:${terminalSecret}` : pin;
  const key = crypto.scryptSync(input, salt, 32, { N: 16384, r: 8, p: 1 });
  return terminalSecret ? key.toString('hex') : `scrypt-v1:${key.toString('hex')}`;
}

export function effectiveOfflineTtlMs(options: OfflineAuthOptions = {}): number {
  const configured = options.configuredTtlHours ?? DEFAULT_OFFLINE_TTL_HOURS;
  const graLimit = options.graOfflineAllowanceHours ?? configured;
  const effectiveHours = Math.max(1, Math.min(configured, graLimit));
  return effectiveHours * 60 * 60 * 1000;
}

export class OfflineAuthService {
  private readonly getSecret: () => string;

  constructor(
    private readonly db: DatabaseSync,
    private readonly clockGuard: MonotonicClockGuard,
    terminalSecret: string | (() => string),
    private readonly options: OfflineAuthOptions = {},
  ) {
    this.getSecret = typeof terminalSecret === 'function' ? terminalSecret : () => terminalSecret;
  }

  authenticateOffline(
    cashierId: string,
    pin: string,
    hasOpenShift = false,
    nowMs: number = Date.now(),
  ): OfflineAuthResult {
    // 1. Monotonic clock guard (throws ClockTamperError if clock moved backwards)
    this.clockGuard.assertAndAdvance(nowMs);

    const row = this.db
      .prepare('SELECT * FROM cached_cashiers WHERE id = ?')
      .get(cashierId) as Record<string, unknown> | undefined;

    if (!row) {
      return { ok: false, reason: 'CASHIER_NOT_FOUND' };
    }

    if (row.status !== 'active') {
      return { ok: false, reason: 'CASHIER_REVOKED' };
    }

    const lockedUntil = row.locked_until ? String(row.locked_until) : null;
    if (lockedUntil && Date.parse(lockedUntil) > nowMs) {
      return { ok: false, reason: 'LOCKED_OUT', lockedUntil };
    }

    const cachedAtMs = Date.parse(String(row.cached_at));
    const expiresAtMs = Math.min(
      Date.parse(String(row.expires_at)),
      cachedAtMs + effectiveOfflineTtlMs(this.options),
    );
    if (!hasOpenShift && nowMs > expiresAtMs) {
      return { ok: false, reason: 'TTL_EXPIRED' };
    }

    const salt = String(row.salt);
    const storedVerifier = String(row.offline_verifier);
    if (salt.startsWith('hmac-sha256:') || storedVerifier.startsWith('hmac-sha256:')) {
      return { ok: false, reason: 'INVALID_PIN' };
    }

    let matches = false;
    if (storedVerifier.startsWith('scrypt-v1:')) {
      const candidateHex = deriveOfflinePinVerifier(pin, salt, '').slice('scrypt-v1:'.length);
      const expectedBuf = Buffer.from(storedVerifier.slice('scrypt-v1:'.length), 'hex');
      const candidateBuf = Buffer.from(candidateHex, 'hex');
      matches =
        expectedBuf.length > 0 &&
        expectedBuf.length === candidateBuf.length &&
        crypto.timingSafeEqual(expectedBuf, candidateBuf);
    } else {
      const candidateHex = deriveOfflinePinVerifier(pin, salt, this.getSecret());
      const expectedBuf = Buffer.from(storedVerifier, 'hex');
      const candidateBuf = Buffer.from(candidateHex, 'hex');
      matches =
        expectedBuf.length > 0 &&
        expectedBuf.length === candidateBuf.length &&
        crypto.timingSafeEqual(expectedBuf, candidateBuf);
    }

    if (!matches) {
      const nextAttempts = Number(row.failed_attempts) + 1;
      if (nextAttempts >= MAX_FAILED_PIN_ATTEMPTS) {
        const lockIso = new Date(nowMs + LOCKOUT_DURATION_MS).toISOString();
        this.db
          .prepare('UPDATE cached_cashiers SET failed_attempts = ?, locked_until = ? WHERE id = ?')
          .run(nextAttempts, lockIso, cashierId);
        return { ok: false, reason: 'LOCKED_OUT', lockedUntil: lockIso, remainingAttempts: 0 };
      }

      this.db
        .prepare('UPDATE cached_cashiers SET failed_attempts = ? WHERE id = ?')
        .run(nextAttempts, cashierId);
      return {
        ok: false,
        reason: 'INVALID_PIN',
        remainingAttempts: MAX_FAILED_PIN_ATTEMPTS - nextAttempts,
      };
    }

    this.db
      .prepare('UPDATE cached_cashiers SET failed_attempts = 0, locked_until = NULL WHERE id = ?')
      .run(cashierId);

    return {
      ok: true,
      cashier: {
        id: String(row.id),
        name: String(row.name),
        role: row.role as TenantRole | CashierRole,
      },
    };
  }

  unlockCashierBySupervisor(cashierId: string): void {
    this.db
      .prepare('UPDATE cached_cashiers SET failed_attempts = 0, locked_until = NULL WHERE id = ?')
      .run(cashierId);
  }
}
