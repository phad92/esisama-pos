/**
 * RFC 9562 monotonic UUIDv7 generator for correlation IDs (X-Request-ID)
 * and idempotency keys (Idempotency-Key).
 */
let lastTimestampMs = 0;
let lastSeq = 0;

function randomBytes(length: number): Uint8Array {
  const bytes = new Uint8Array(length);
  if (typeof globalThis.crypto !== 'undefined' && typeof globalThis.crypto.getRandomValues === 'function') {
    globalThis.crypto.getRandomValues(bytes);
    return bytes;
  }
  for (let i = 0; i < length; i++) {
    bytes[i] = Math.floor(Math.random() * 256);
  }
  return bytes;
}

export function generateUuidV7(): string {
  const nowMs = Date.now();
  if (nowMs <= lastTimestampMs) {
    lastSeq = (lastSeq + 1) & 0x0fff;
    if (lastSeq === 0) {
      lastTimestampMs += 1;
    }
  } else {
    lastTimestampMs = nowMs;
    const randInit = randomBytes(2);
    lastSeq = (((randInit[0] ?? 0) & 0x0f) << 8) | (randInit[1] ?? 0);
  }

  const ts = lastTimestampMs;
  const rand = randomBytes(8);
  const bytes = new Uint8Array(16);

  // 48-bit big-endian Unix timestamp in ms
  bytes[0] = Math.floor(ts / 0x10000000000) & 0xff;
  bytes[1] = Math.floor(ts / 0x100000000) & 0xff;
  bytes[2] = Math.floor(ts / 0x1000000) & 0xff;
  bytes[3] = Math.floor(ts / 0x10000) & 0xff;
  bytes[4] = Math.floor(ts / 0x100) & 0xff;
  bytes[5] = ts & 0xff;

  // Version 7 (0111) + 12-bit monotonic counter
  bytes[6] = 0x70 | ((lastSeq >> 8) & 0x0f);
  bytes[7] = lastSeq & 0xff;

  // Variant 10xx + 62 random bits
  bytes[8] = 0x80 | ((rand[0] ?? 0) & 0x3f);
  for (let i = 1; i < 8; i++) {
    bytes[8 + i] = rand[i] ?? 0;
  }

  const hex = Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20, 32)}`;
}
