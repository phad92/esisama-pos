import crypto from 'node:crypto';

let lastMs = 0;
let seqCounter = 0;

const UUIDV7_REGEX = /^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;

/**
 * Generates an RFC 9562 time-sortable UUIDv7 with a monotonic 12-bit sub-millisecond counter
 * so burst offline writes stay strictly lexicographically ordered.
 */
export function generateUuidv7(nowMs: number = Date.now()): string {
  let ts = Math.max(0, Math.floor(nowMs));
  if (ts <= lastMs) {
    seqCounter += 1;
    if (seqCounter > 0x0fff) {
      lastMs += 1;
      seqCounter = 0;
    }
    ts = lastMs;
  } else {
    lastMs = ts;
    seqCounter = crypto.randomInt(0, 0x0100);
  }

  const bytes = crypto.randomBytes(16);
  // 48-bit big-endian Unix timestamp in milliseconds
  bytes[0] = Math.floor(ts / 0x10000000000) & 0xff;
  bytes[1] = Math.floor(ts / 0x100000000) & 0xff;
  bytes[2] = (ts >>> 24) & 0xff;
  bytes[3] = (ts >>> 16) & 0xff;
  bytes[4] = (ts >>> 8) & 0xff;
  bytes[5] = ts & 0xff;

  // Version 7 (0111) + 12-bit monotonic sequence
  bytes[6] = 0x70 | ((seqCounter >>> 8) & 0x0f);
  bytes[7] = seqCounter & 0xff;

  // RFC 4122 variant (10xx)
  bytes[8] = (bytes[8]! & 0x3f) | 0x80;

  const hex = bytes.toString('hex');
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20, 32)}`;
}

/**
 * Validates canonical lowercase RFC 9562 UUIDv7 format.
 */
export function isValidUuidv7(value: string): boolean {
  return UUIDV7_REGEX.test(value);
}
