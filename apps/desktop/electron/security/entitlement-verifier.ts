import crypto from 'node:crypto';
import type { DatabaseSync } from 'node:sqlite';
import type { EntitlementPayload, EntitlementSnapshotEnvelope } from '@esisama/contracts';
import type { SubscriptionStatus } from '@esisama/shared-types';
import type { SqlitePosRepository } from '../../local-db/sqlite-repository.js';
import { generateUuidv7 } from '../../local-db/uuidv7.js';
import type { SecretProtector } from './dpapi.js';
import { ClockTamperError, type MonotonicClockGuard } from './monotonic-clock.js';

const LAST_ENTITLEMENT_SEQ_KEY = 'dpapi_last_entitlement_seq';

const ACTIVE_SUBSCRIPTION_STATUSES = new Set<SubscriptionStatus>([
  'trialing',
  'active',
  'past_due',
  'grace_period',
]);

export type EntitlementErrorCode =
  | 'UNKNOWN_KEY_ID'
  | 'INVALID_SIGNATURE'
  | 'IDENTITY_MISMATCH'
  | 'SEQUENCE_ROLLBACK'
  | 'INVALID_PAYLOAD';

export class EntitlementVerificationError extends Error {
  constructor(
    public readonly code: EntitlementErrorCode,
    message: string,
  ) {
    super(message);
    this.name = 'EntitlementVerificationError';
  }
}

export type TerminalOperatingMode = 'ACTIVE' | 'READ_ONLY_EXPORT' | 'CLOCK_TAMPER_LOCKED';

export interface EntitlementState {
  mode: TerminalOperatingMode;
  canSell: boolean;
  canOpenShift: boolean;
  canExport: boolean;
  canFlushOutbox: boolean;
  reason: string | null;
  graceExpiresAtUtc: string | null;
  graceRemainingHours: number | null;
  monotonicSeq: number | null;
  subscriptionStatus: SubscriptionStatus | null;
  planCode: string | null;
  features: Record<string, boolean>;
}

/**
 * Produces deterministic UTF-8 JSON bytes with recursively sorted keys and zero whitespace,
 * matching Python's `json.dumps(payload, separators=(",", ":"), sort_keys=True)`.
 */
export function canonicalJsonString(value: unknown): string {
  if (value === null || typeof value !== 'object') {
    return JSON.stringify(value);
  }
  if (Array.isArray(value)) {
    return `[${value.map((item) => canonicalJsonString(item)).join(',')}]`;
  }
  const obj = value as Record<string, unknown>;
  const keys = Object.keys(obj)
    .filter((k) => obj[k] !== undefined)
    .sort();
  const entries = keys.map((k) => `${JSON.stringify(k)}:${canonicalJsonString(obj[k])}`);
  return `{${entries.join(',')}}`;
}

export function verifyEd25519Signature(
  payload: EntitlementPayload,
  signatureB64: string,
  publicKeyPem: string,
): boolean {
  try {
    const canonicalBytes = Buffer.from(canonicalJsonString(payload), 'utf8');
    const sigBytes = Buffer.from(signatureB64, 'base64');
    if (sigBytes.length !== 64) {
      return false;
    }
    return crypto.verify(null, canonicalBytes, publicKeyPem, sigBytes);
  } catch {
    return false;
  }
}

export function signEntitlementPayloadForTest(
  payload: EntitlementPayload,
  privateKeyPem: string,
  keyId = 'esisama-entitlement-ed25519-v1',
): EntitlementSnapshotEnvelope {
  const canonicalBytes = Buffer.from(canonicalJsonString(payload), 'utf8');
  const signatureB64 = crypto.sign(null, canonicalBytes, privateKeyPem).toString('base64');
  return {
    schema_version: 1,
    key_id: keyId,
    payload,
    signature_b64: signatureB64,
  };
}

export interface EntitlementServiceOptions {
  publicKeysById?: Record<string, string>;
  requireSnapshotForSelling?: boolean;
  onCashiersRevoked?: (userIds: string[]) => void;
}

/**
 * Verifies Ed25519-signed entitlement snapshots, enforces monotonic sequence + clock-tamper
 * protection, triggers immediate local cashier revocations, and degrades gracefully to
 * read-only export mode without deleting local SQLite data.
 */
export class EntitlementService {
  private readonly publicKeys = new Map<string, string>();
  private readonly requireSnapshotForSelling: boolean;
  private readonly onCashiersRevoked?: (userIds: string[]) => void;

  constructor(
    private readonly db: DatabaseSync,
    private readonly repo: SqlitePosRepository,
    private readonly clockGuard: MonotonicClockGuard,
    private readonly protector: SecretProtector,
    options: EntitlementServiceOptions = {},
  ) {
    if (options.publicKeysById) {
      for (const [k, pem] of Object.entries(options.publicKeysById)) {
        this.publicKeys.set(k, pem);
      }
    }
    this.requireSnapshotForSelling = options.requireSnapshotForSelling ?? false;
    this.onCashiersRevoked = options.onCashiersRevoked;
  }

  registerPublicKey(keyId: string, publicKeyPem: string): void {
    this.publicKeys.set(keyId, publicKeyPem);
  }

  getLastMonotonicSeq(): number {
    const enc = this.repo.getSetting(LAST_ENTITLEMENT_SEQ_KEY);
    if (!enc) return 0;
    const raw = this.protector.unprotect(enc);
    const parsed = Number(raw);
    if (!Number.isInteger(parsed) || parsed < 0) {
      throw new Error('Corrupted monotonic entitlement sequence state in local_settings');
    }
    return parsed;
  }

  applySnapshot(envelope: EntitlementSnapshotEnvelope, nowMs: number = Date.now()): EntitlementState {
    if (!envelope || envelope.schema_version !== 1 || !envelope.payload || !envelope.key_id || !envelope.signature_b64) {
      throw new EntitlementVerificationError('INVALID_PAYLOAD', 'Malformed entitlement snapshot envelope.');
    }

    const publicKeyPem = this.publicKeys.get(envelope.key_id);
    if (!publicKeyPem) {
      throw new EntitlementVerificationError('UNKNOWN_KEY_ID', `Untrusted entitlement key_id: ${envelope.key_id}`);
    }

    if (!verifyEd25519Signature(envelope.payload, envelope.signature_b64, publicKeyPem)) {
      throw new EntitlementVerificationError('INVALID_SIGNATURE', 'Entitlement Ed25519 signature verification failed.');
    }

    const p = envelope.payload;
    if (this.repo.hasRegisteredIdentity()) {
      const id = this.repo.getTerminalIdentity();
      if (p.tenant_id !== id.tenantId || p.terminal_id !== id.terminalId) {
        throw new EntitlementVerificationError(
          'IDENTITY_MISMATCH',
          'Entitlement snapshot tenant_id/terminal_id does not match this terminal.',
        );
      }
    }

    const lastSeq = this.getLastMonotonicSeq();
    if (!Number.isInteger(p.monotonic_seq) || p.monotonic_seq < lastSeq) {
      throw new EntitlementVerificationError(
        'SEQUENCE_ROLLBACK',
        `Entitlement monotonic_seq (${p.monotonic_seq}) is older than last verified sequence (${lastSeq}).`,
      );
    }

    // Advance high-water timestamp from server issued_at_utc and verify current clock.
    this.clockGuard.syncFromServerTime(p.issued_at_utc);
    this.clockGuard.assertAndAdvance(nowMs);

    const verifiedAtUtc = new Date(nowMs).toISOString();
    this.db.exec('BEGIN IMMEDIATE');
    try {
      this.db
        .prepare(
          `INSERT INTO entitlement_snapshots (
            id, monotonic_seq, key_id, payload_json, signature_b64,
            subscription_status, issued_at_utc, grace_expires_at_utc, verified_at_utc
          ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
          ON CONFLICT(monotonic_seq) DO UPDATE SET
            payload_json = excluded.payload_json,
            signature_b64 = excluded.signature_b64,
            subscription_status = excluded.subscription_status,
            issued_at_utc = excluded.issued_at_utc,
            grace_expires_at_utc = excluded.grace_expires_at_utc,
            verified_at_utc = excluded.verified_at_utc`,
        )
        .run(
          generateUuidv7(nowMs),
          p.monotonic_seq,
          envelope.key_id,
          JSON.stringify(p),
          envelope.signature_b64,
          p.subscription_status,
          p.issued_at_utc,
          p.grace_expires_at_utc,
          verifiedAtUtc,
        );
      this.repo.setSetting(LAST_ENTITLEMENT_SEQ_KEY, this.protector.protect(String(p.monotonic_seq)));
      this.db.exec('COMMIT');
    } catch (err) {
      this.db.exec('ROLLBACK');
      throw err;
    }

    if (Array.isArray(p.revoked_user_ids) && p.revoked_user_ids.length > 0) {
      const revoked = this.repo.revokeCashiers(p.revoked_user_ids, 'entitlement_sync');
      if (revoked.length > 0 && this.onCashiersRevoked) {
        this.onCashiersRevoked(revoked);
      }
      // Also always notify callback for all revoked_user_ids in case a session is still open.
      if (this.onCashiersRevoked) {
        this.onCashiersRevoked(p.revoked_user_ids);
      }
    }

    return this.evaluateState(nowMs);
  }

  evaluateState(nowMs: number = Date.now()): EntitlementState {
    const latestRow = this.db
      .prepare('SELECT * FROM entitlement_snapshots ORDER BY monotonic_seq DESC LIMIT 1')
      .get() as Record<string, unknown> | undefined;

    let parsedPayload: EntitlementPayload | null = null;
    if (latestRow) {
      try {
        parsedPayload = JSON.parse(String(latestRow.payload_json)) as EntitlementPayload;
      } catch {
        parsedPayload = null;
      }
    }

    try {
      this.clockGuard.assertAndAdvance(nowMs);
    } catch (err) {
      if (err instanceof ClockTamperError) {
        return {
          mode: 'CLOCK_TAMPER_LOCKED',
          canSell: false,
          canOpenShift: false,
          canExport: true,
          canFlushOutbox: true,
          reason: err.message,
          graceExpiresAtUtc: parsedPayload?.grace_expires_at_utc ?? null,
          graceRemainingHours: 0,
          monotonicSeq: parsedPayload?.monotonic_seq ?? null,
          subscriptionStatus: parsedPayload?.subscription_status ?? null,
          planCode: parsedPayload?.plan_code ?? null,
          features: parsedPayload?.features ?? {},
        };
      }
      throw err;
    }

    if (!parsedPayload) {
      if (this.requireSnapshotForSelling) {
        return {
          mode: 'READ_ONLY_EXPORT',
          canSell: false,
          canOpenShift: false,
          canExport: true,
          canFlushOutbox: true,
          reason: 'No verified entitlement snapshot found. Sync with Esisama Cloud to enable selling.',
          graceExpiresAtUtc: null,
          graceRemainingHours: null,
          monotonicSeq: null,
          subscriptionStatus: null,
          planCode: null,
          features: {},
        };
      }
      return {
        mode: 'ACTIVE',
        canSell: true,
        canOpenShift: true,
        canExport: true,
        canFlushOutbox: true,
        reason: null,
        graceExpiresAtUtc: null,
        graceRemainingHours: null,
        monotonicSeq: null,
        subscriptionStatus: 'trialing',
        planCode: 'dev-local',
        features: { gra_evat_enabled: true, momo_enabled: true, woocommerce_sync: false },
      };
    }

    const graceMs = Date.parse(parsedPayload.grace_expires_at_utc);
    const statusAllowed = ACTIVE_SUBSCRIPTION_STATUSES.has(parsedPayload.subscription_status);
    const remainingMs = graceMs - nowMs;
    const graceRemainingHours = Math.max(0, Math.round((remainingMs / 3600_000) * 10) / 10);

    if (!statusAllowed) {
      return {
        mode: 'READ_ONLY_EXPORT',
        canSell: false,
        canOpenShift: false,
        canExport: true,
        canFlushOutbox: true,
        reason: `Subscription status is "${parsedPayload.subscription_status}". Terminal is in read-only export mode; existing sales and backups remain intact.`,
        graceExpiresAtUtc: parsedPayload.grace_expires_at_utc,
        graceRemainingHours: 0,
        monotonicSeq: parsedPayload.monotonic_seq,
        subscriptionStatus: parsedPayload.subscription_status,
        planCode: parsedPayload.plan_code,
        features: parsedPayload.features ?? {},
      };
    }

    if (!Number.isFinite(graceMs) || nowMs > graceMs) {
      return {
        mode: 'READ_ONLY_EXPORT',
        canSell: false,
        canOpenShift: false,
        canExport: true,
        canFlushOutbox: true,
        reason: '7-day offline entitlement grace window expired. Reconnect to renew snapshot; local data and outbox export remain intact.',
        graceExpiresAtUtc: parsedPayload.grace_expires_at_utc,
        graceRemainingHours: 0,
        monotonicSeq: parsedPayload.monotonic_seq,
        subscriptionStatus: parsedPayload.subscription_status,
        planCode: parsedPayload.plan_code,
        features: parsedPayload.features ?? {},
      };
    }

    return {
      mode: 'ACTIVE',
      canSell: true,
      canOpenShift: true,
      canExport: true,
      canFlushOutbox: true,
      reason: null,
      graceExpiresAtUtc: parsedPayload.grace_expires_at_utc,
      graceRemainingHours,
      monotonicSeq: parsedPayload.monotonic_seq,
      subscriptionStatus: parsedPayload.subscription_status,
      planCode: parsedPayload.plan_code,
      features: parsedPayload.features ?? {},
    };
  }
}
