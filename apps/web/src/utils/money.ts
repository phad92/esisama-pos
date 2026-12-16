import { RECEIPT_CURRENCY_LABEL } from '@esisama/shared-types';

/**
 * Exact integer minor-unit (pesewa) formatting & decimal string conversion.
 * Avoids IEEE-754 floating-point arithmetic for monetary values (§13).
 */
export function formatGhsFromMinor(minorUnits: number, currency: string = RECEIPT_CURRENCY_LABEL): string {
  const safeInt = Number.isFinite(minorUnits) ? Math.trunc(minorUnits) : 0;
  const sign = safeInt < 0 ? '-' : '';
  const abs = Math.abs(safeInt);
  const whole = Math.floor(abs / 100);
  const frac = String(abs % 100).padStart(2, '0');
  const formattedWhole = whole.toLocaleString('en-US');
  return `${sign}${currency} ${formattedWhole}.${frac}`;
}

export function decimalStringToMinor(decimalStr: string): number {
  const trimmed = decimalStr.trim();
  if (!/^-?\d+(\.\d{1,2})?$/.test(trimmed)) {
    throw new RangeError(`Invalid monetary decimal value: ${decimalStr}`);
  }
  const negative = trimmed.startsWith('-');
  const unsigned = negative ? trimmed.slice(1) : trimmed;
  const [wholePart = '0', fracPart = ''] = unsigned.split('.');
  const minor = Number.parseInt(wholePart, 10) * 100 + Number.parseInt(fracPart.padEnd(2, '0'), 10);
  return negative ? -minor : minor;
}

export function minorToDecimalString(minorUnits: number): string {
  const safeInt = Number.isFinite(minorUnits) ? Math.trunc(minorUnits) : 0;
  const sign = safeInt < 0 ? '-' : '';
  const abs = Math.abs(safeInt);
  const whole = Math.floor(abs / 100);
  const frac = String(abs % 100).padStart(2, '0');
  return `${sign}${whole}.${frac}`;
}

export function formatGhsFromDecimal(decimalStr: string, currency: string = RECEIPT_CURRENCY_LABEL): string {
  return formatGhsFromMinor(decimalStringToMinor(decimalStr), currency);
}
