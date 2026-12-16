import { describe, expect, it } from 'vitest';
import { decimalStringToMinor, formatGhsFromMinor, minorToDecimalString } from '@/utils/money';
import { redactSensitiveFields } from '@/utils/redact';
import { generateUuidV7 } from '@/utils/uuidv7';

describe('money utilities', () => {
  it('converts decimal strings to pesewas without floating point drift', () => {
    expect(decimalStringToMinor('19.99')).toBe(1999);
    expect(decimalStringToMinor('120.5')).toBe(12050);
    expect(decimalStringToMinor('0.01')).toBe(1);
    expect(minorToDecimalString(1999)).toBe('19.99');
    expect(formatGhsFromMinor(1284000)).toBe('GHS 12,840.00');
  });
});

describe('UUIDv7 generator', () => {
  it('generates RFC 9562 monotonic UUIDv7 strings', () => {
    const ids = Array.from({ length: 50 }, () => generateUuidV7());
    for (const id of ids) {
      expect(id).toMatch(/^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
    }
    const sorted = [...ids].sort();
    expect(ids).toEqual(sorted);
  });
});

describe('redactSensitiveFields', () => {
  it('redacts nested secrets, tokens, passwords, and PINs', () => {
    const input = {
      receipt_number: 'ACC01-T01-20261211-0001',
      terminal_secret: 'super-secret-value',
      nested: {
        pos_pin: '1234',
        offline_verifier: 'scrypt:abc',
        safe_amount: 5000,
      },
    };
    const redacted = redactSensitiveFields(input) as Record<string, unknown>;
    expect(redacted.receipt_number).toBe('ACC01-T01-20261211-0001');
    expect(redacted.terminal_secret).toBe('[REDACTED]');
    const nested = redacted.nested as Record<string, unknown>;
    expect(nested.pos_pin).toBe('[REDACTED]');
    expect(nested.offline_verifier).toBe('[REDACTED]');
    expect(nested.safe_amount).toBe(5000);
  });
});
