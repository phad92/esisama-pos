import crypto from 'node:crypto';
import path from 'node:path';

export const E2E_ENV = {
  apiBaseUrl: (process.env.API_BASE_URL ?? 'http://127.0.0.1:8000').replace(/\/+$/, ''),
  webBaseUrl: (process.env.WEB_BASE_URL ?? 'http://127.0.0.1:5173').replace(/\/+$/, ''),
  desktopUiUrl: (
    process.env.DESKTOP_BASE_URL ??
    process.env.DESKTOP_UI_URL ??
    'http://127.0.0.1:4173'
  ).replace(/\/+$/, ''),
  adminEmail:
    process.env.ESISAMA_ADMIN_EMAIL ??
    process.env.E2E_ADMIN_EMAIL ??
    'admin@esisama.local',
  adminPassword:
    process.env.ESISAMA_ADMIN_PASSWORD ??
    process.env.E2E_ADMIN_PASSWORD ??
    'EsisamaAdmin!2026',
  cashierEmail:
    process.env.ESISAMA_CASHIER_EMAIL ??
    process.env.E2E_CASHIER_EMAIL ??
    'cashier@esisama.local',
  cashierPin:
    process.env.ESISAMA_CASHIER_PIN ??
    process.env.E2E_CASHIER_PIN ??
    '1234',
  ownerPin: process.env.ESISAMA_OWNER_PIN ?? '9999',
  terminalId: process.env.ESISAMA_TERMINAL_ID ?? '',
  terminalSecret: process.env.ESISAMA_TERMINAL_SECRET ?? '',
  secondaryTenantEmail: process.env.E2E_TENANT_B_EMAIL ?? 'admin@tenant-b.esisama.test',
  secondaryTenantPassword: process.env.E2E_TENANT_B_PASSWORD ?? 'EsisamaTenantB#2026',
  momoWebhookSecret:
    process.env.ESISAMA_MOMO_WEBHOOK_SECRET ??
    process.env.MOMO_WEBHOOK_SECRET ??
    'dev-momo-webhook-secret',
  platformOperatorEmail:
    process.env.ESISAMA_PLATFORM_OPERATOR_EMAIL ??
    process.env.E2E_PLATFORM_OPERATOR_EMAIL ??
    'ops@esisama.local',
  platformOperatorPassword:
    process.env.ESISAMA_PLATFORM_OPERATOR_PASSWORD ??
    process.env.E2E_PLATFORM_OPERATOR_PASSWORD ??
    'EsisamaOps!2026',
  clientVersion: process.env.E2E_CLIENT_VERSION ?? '1.0.0',
  schemaVersion: process.env.E2E_SCHEMA_VERSION ?? '1',
  screenshotDir:
    process.env.E2E_SCREENSHOT_DIR ??
    path.resolve(process.cwd(), 'test-results', 'screenshots'),
};

let lastTimestampMs = 0;
let seqCounter = 0;

/**
 * Generates an RFC 9562 compliant UUIDv7 string with monotonic intra-ms ordering.
 */
export function generateUuidV7(): string {
  let nowMs = Date.now();
  if (nowMs <= lastTimestampMs) {
    nowMs = lastTimestampMs;
    seqCounter = (seqCounter + 1) & 0x0fff;
    if (seqCounter === 0) {
      nowMs += 1;
      lastTimestampMs = nowMs;
    }
  } else {
    lastTimestampMs = nowMs;
    seqCounter = crypto.randomInt(0, 0x0fff);
  }

  const bytes = crypto.randomBytes(16);
  // 48-bit big-endian timestamp
  bytes[0] = (nowMs / 2 ** 40) & 0xff;
  bytes[1] = (nowMs / 2 ** 32) & 0xff;
  bytes[2] = (nowMs / 2 ** 24) & 0xff;
  bytes[3] = (nowMs / 2 ** 16) & 0xff;
  bytes[4] = (nowMs / 2 ** 8) & 0xff;
  bytes[5] = nowMs & 0xff;
  // Version 7 (0111) + high 4 bits of seqCounter
  bytes[6] = 0x70 | ((seqCounter >> 8) & 0x0f);
  bytes[7] = seqCounter & 0xff;
  // Variant 10xx
  bytes[8] = (bytes[8] & 0x3f) | 0x80;

  const hex = bytes.toString('hex');
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

export function sha256Hex(input: string): string {
  return crypto.createHash('sha256').update(input, 'utf8').digest('hex');
}
