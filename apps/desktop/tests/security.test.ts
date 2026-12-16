import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import crypto from 'node:crypto';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import type { EntitlementPayload } from '@esisama/contracts';
import { openPosDatabase } from '../local-db/schema.js';
import { DEFAULT_TERMINAL_IDENTITY, SqlitePosRepository } from '../local-db/sqlite-repository.js';
import { generateUuidv7 } from '../local-db/uuidv7.js';
import {
  assertAllowedEventChannel,
  assertAllowedInvokeChannel,
  buildHardenedWebPreferences,
  isNavigationOriginAllowed,
  validateBarcodeScanPayload,
} from '../electron/preload-validators.js';
import { InMemoryTestProtector } from '../electron/security/dpapi.js';
import {
  EntitlementService,
  EntitlementVerificationError,
  signEntitlementPayloadForTest,
} from '../electron/security/entitlement-verifier.js';
import { ClockTamperError, MonotonicClockGuard } from '../electron/security/monotonic-clock.js';
import {
  deriveOfflinePinVerifier,
  LOCKOUT_DURATION_MS,
  OfflineAuthService,
} from '../electron/security/offline-auth.js';

function makeTempDbPath(): string {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'esisama-sec-'));
  return path.join(dir, 'pos.sqlite');
}

describe('Security: Ed25519 Entitlements, Clock Tamper, Offline PINs & Electron Preload', () => {
  it('blocks backwards system clock tampering beyond NTP jitter tolerance', () => {
    const db = openPosDatabase(makeTempDbPath());
    const repo = new SqlitePosRepository(db);
    const guard = new MonotonicClockGuard(repo, new InMemoryTestProtector());

    const t0 = Date.parse('2026-12-11T12:00:00.000Z');
    guard.assertAndAdvance(t0);
    guard.assertAndAdvance(t0 + 60_000);

    assert.throws(
      () => guard.assertAndAdvance(t0 - 24 * 3600 * 1000),
      (err: unknown) => err instanceof ClockTamperError,
    );
    db.close();
  });

  it('enforces scrypt PINs, 5-attempt lockout, rejects legacy hmac-sha256, and respects 7-day TTL', () => {
    const db = openPosDatabase(makeTempDbPath());
    const repo = new SqlitePosRepository(db);
    const guard = new MonotonicClockGuard(repo, new InMemoryTestProtector());
    const terminalSecret = 'terminal-secret-123';
    const salt = 'cashier-salt-1';
    const cachedAt = Date.parse('2026-12-11T08:00:00.000Z');
    const cashierId = generateUuidv7(cachedAt);

    assert.throws(() => deriveOfflinePinVerifier('1234', 'hmac-sha256:legacy', terminalSecret));

    repo.upsertCashiers(
      [
        {
          user_id: cashierId,
          name: 'Ama Mensah',
          surname: 'Mensah',
          othernames: 'Ama',
          phone: '0240000001',
          role: 'cashier',
          status: 'active',
          offline_verifier: deriveOfflinePinVerifier('1234', salt, terminalSecret),
          salt,
          pin_version: 1,
          expires_at_utc: new Date(cachedAt + 168 * 3600 * 1000).toISOString(),
        },
      ],
      new Date(cachedAt).toISOString(),
    );

    const auth = new OfflineAuthService(db, guard, terminalSecret, {
      configuredTtlHours: 168,
    });

    const ok = auth.authenticateOffline(cashierId, '1234', false, cachedAt + 3600_000);
    assert.equal(ok.ok, true);

    for (let i = 1; i <= 4; i++) {
      const bad = auth.authenticateOffline(cashierId, '9999', false, cachedAt + 3600_000 + i * 1000);
      assert.equal(bad.ok, false);
      assert.equal(bad.reason, 'INVALID_PIN');
      assert.equal(bad.remainingAttempts, 5 - i);
    }
    const locked = auth.authenticateOffline(cashierId, '9999', false, cachedAt + 3600_000 + 5000);
    assert.equal(locked.ok, false);
    assert.equal(locked.reason, 'LOCKED_OUT');

    auth.unlockCashierBySupervisor(cashierId);
    const unlocked = auth.authenticateOffline(
      cashierId,
      '1234',
      false,
      cachedAt + 3600_000 + LOCKOUT_DURATION_MS + 1000,
    );
    assert.equal(unlocked.ok, true);

    const after7Days = cachedAt + 169 * 3600 * 1000;
    const expired = auth.authenticateOffline(cashierId, '1234', false, after7Days);
    assert.equal(expired.ok, false);
    assert.equal(expired.reason, 'TTL_EXPIRED');

    db.close();
  });

  it('verifies Ed25519 entitlement snapshots, rejects tampering/rollback, revokes cashiers, and degrades to read-only export without data loss', () => {
    const db = openPosDatabase(makeTempDbPath());
    const repo = new SqlitePosRepository(db);
    const protector = new InMemoryTestProtector();
    const clock = new MonotonicClockGuard(repo, protector);
    const { publicKey, privateKey } = crypto.generateKeyPairSync('ed25519', {
      publicKeyEncoding: { type: 'spki', format: 'pem' },
      privateKeyEncoding: { type: 'pkcs8', format: 'pem' },
    });

    const revokedCashierId = generateUuidv7();
    const revokedSessions: string[] = [];
    const entService = new EntitlementService(db, repo, clock, protector, {
      publicKeysById: { 'esisama-entitlement-ed25519-v1': publicKey },
      requireSnapshotForSelling: true,
      onCashiersRevoked: (ids) => revokedSessions.push(...ids),
    });

    repo.upsertCashiers(
      [
        {
          user_id: revokedCashierId,
          name: 'Revoked Cashier',
          role: 'cashier',
          status: 'active',
          offline_verifier: deriveOfflinePinVerifier('1234', 's-rev', 'sec'),
          salt: 's-rev',
          pin_version: 1,
        },
      ],
      '2026-12-11T10:00:00.000Z',
    );

    const issuedMs = Date.parse('2026-12-11T10:00:00.000Z');
    const graceMs = issuedMs + 7 * 24 * 3600 * 1000;
    const basePayload: EntitlementPayload = {
      tenant_id: DEFAULT_TERMINAL_IDENTITY.tenantId,
      terminal_id: DEFAULT_TERMINAL_IDENTITY.terminalId,
      subscription_status: 'active',
      plan_code: 'retail-pro-gh',
      limits: { max_branches: 2, max_terminals: 4, max_users: 15 },
      features: { gra_evat_enabled: true, momo_enabled: true, woocommerce_sync: false },
      monotonic_seq: 10,
      issued_at_utc: new Date(issuedMs).toISOString(),
      grace_expires_at_utc: new Date(graceMs).toISOString(),
      revoked_user_ids: [revokedCashierId],
    };

    const signed = signEntitlementPayloadForTest(basePayload, privateKey);

    // 1-byte tamper must fail signature verification
    const tampered = {
      ...signed,
      payload: { ...signed.payload, plan_code: 'enterprise-free' },
    };
    assert.throws(
      () => entService.applySnapshot(tampered, issuedMs + 1000),
      (err: unknown) => err instanceof EntitlementVerificationError && err.code === 'INVALID_SIGNATURE',
    );

    // Valid snapshot activates terminal & immediately revokes listed user
    const activeState = entService.applySnapshot(signed, issuedMs + 2000);
    assert.equal(activeState.mode, 'ACTIVE');
    assert.equal(activeState.canSell, true);
    assert.ok(revokedSessions.includes(revokedCashierId));
    assert.equal(repo.listCashiers()[0]!.status, 'revoked');

    // Monotonic sequence rollback rejected
    const rollbackPayload = { ...basePayload, monotonic_seq: 9 };
    assert.throws(
      () =>
        entService.applySnapshot(
          signEntitlementPayloadForTest(rollbackPayload, privateKey),
          issuedMs + 3000,
        ),
      (err: unknown) => err instanceof EntitlementVerificationError && err.code === 'SEQUENCE_ROLLBACK',
    );

    // Expired 7-day grace window degrades cleanly to READ_ONLY_EXPORT without deleting data
    repo.enqueueOutboxInTx('AUDIT_EVENT_RECORDED', generateUuidv7(), { ok: true });
    const expiredState = entService.evaluateState(graceMs + 60_000);
    assert.equal(expiredState.mode, 'READ_ONLY_EXPORT');
    assert.equal(expiredState.canSell, false);
    assert.equal(expiredState.canOpenShift, false);
    assert.equal(expiredState.canExport, true);
    assert.equal(expiredState.canFlushOutbox, true);
    assert.equal(repo.getPendingOutboxCount(), 1);

    // Clock rollback degrades to CLOCK_TAMPER_LOCKED
    const tamperState = entService.evaluateState(issuedMs - 10_000);
    assert.equal(tamperState.mode, 'CLOCK_TAMPER_LOCKED');
    assert.equal(tamperState.canSell, false);
    assert.equal(tamperState.canExport, true);

    db.close();
  });

  it('validates Electron hardened webPreferences, navigation origin pinning, and preload IPC inputs', () => {
    const prefs = buildHardenedWebPreferences('/app/preload.js');
    assert.equal(prefs.contextIsolation, true);
    assert.equal(prefs.nodeIntegration, false);
    assert.equal(prefs.sandbox, true);
    assert.equal(prefs.webSecurity, true);
    assert.equal(prefs.allowRunningInsecureContent, false);

    assert.equal(isNavigationOriginAllowed('http://127.0.0.1:4173/index.html', 'http://127.0.0.1:4173'), true);
    assert.equal(isNavigationOriginAllowed('https://evil.example.com/', 'http://127.0.0.1:4173'), false);
    assert.equal(isNavigationOriginAllowed('javascript:alert(1)', 'http://127.0.0.1:4173'), false);

    assert.equal(assertAllowedInvokeChannel('esisama:get-runtime-info'), 'esisama:get-runtime-info');
    assert.throws(() => assertAllowedInvokeChannel('fs:readFile'));
    assert.equal(assertAllowedEventChannel('esisama:barcode-scan'), 'esisama:barcode-scan');
    assert.throws(() => assertAllowedEventChannel('shell:exec'));

    const scan = validateBarcodeScanPayload({ barcode: ' 6031234567890 ', source: 'keyboard-wedge' });
    assert.equal(scan.barcode, '6031234567890');
    assert.throws(() => validateBarcodeScanPayload({ barcode: 'bad\x00code' }));
    assert.throws(() => validateBarcodeScanPayload(null));
  });
});
