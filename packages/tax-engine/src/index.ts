import type { TaxClass } from '@esisama/shared-types';

export type { TaxClass };

export interface TaxConfig {
  code: string;
  nhilBps: number;
  getfundBps: number;
  vatBps: number;
  effectiveFromUtc?: string;
  effectiveToUtc?: string | null;
}

export const GH_ACT_1151_DEFAULT_CONFIG: TaxConfig = {
  code: 'GH_ACT_1151_2026',
  nhilBps: 250,
  getfundBps: 250,
  vatBps: 1500,
  effectiveFromUtc: '2026-01-01T00:00:00.000Z',
  effectiveToUtc: null,
};

export const ACT_1151_RATES = {
  NHIL: 0.025,
  GETFUND: 0.025,
  VAT: 0.15,
  TOTAL_EFFECTIVE: 0.2,
} as const;

export interface TaxLineInput {
  unitPriceMinor: number;
  quantity: number;
  discountMinor?: number;
  taxClass?: TaxClass;
}

export interface ReturnLineInput {
  unitPriceMinor: number;
  originalQuantity: number;
  returnQuantity: number;
  originalDiscountMinor?: number;
  taxClass?: TaxClass;
}

export interface TaxLineResult {
  subtotalMinor: number;
  discountMinor: number;
  netMinor: number;
  nhilMinor: number;
  getfundMinor: number;
  vatMinor: number;
  lineTotalMinor: number;
}

export interface BasketTaxOptions {
  orderDiscountMinor?: number;
  taxConfig?: TaxConfig;
}

export interface BasketTaxResult {
  lines: TaxLineResult[];
  subtotalMinor: number;
  discountMinor: number;
  netMinor: number;
  nhilMinor: number;
  getfundMinor: number;
  vatMinor: number;
  totalMinor: number;
}

function assertNonNegativeInt(value: number, label: string): void {
  if (!Number.isInteger(value) || value < 0) {
    throw new RangeError(`${label} must be a non-negative integer in minor units, got ${value}`);
  }
}

/**
 * Deterministic pesewa half-up integer division:
 * roundHalfUp(num, den) = floor((num * 2 + den) / (2 * den))
 * Matches Python integer arithmetic identically.
 */
export function roundHalfUp(numerator: number, denominator: number): number {
  assertNonNegativeInt(numerator, 'numerator');
  if (!Number.isInteger(denominator) || denominator <= 0) {
    throw new RangeError(`denominator must be a positive integer, got ${denominator}`);
  }
  return Math.floor((numerator * 2 + denominator) / (2 * denominator));
}

export function selectEffectiveTaxConfig(
  configs: TaxConfig[],
  atUtc: string,
): TaxConfig {
  const targetMs = Date.parse(atUtc);
  if (!Number.isFinite(targetMs)) {
    throw new RangeError(`Invalid UTC timestamp: ${atUtc}`);
  }

  const matching = configs
    .filter((cfg) => {
      const fromMs = cfg.effectiveFromUtc ? Date.parse(cfg.effectiveFromUtc) : -Infinity;
      const toMs = cfg.effectiveToUtc ? Date.parse(cfg.effectiveToUtc) : Infinity;
      return targetMs >= fromMs && targetMs < toMs;
    })
    .sort((a, b) => {
      const aFrom = a.effectiveFromUtc ? Date.parse(a.effectiveFromUtc) : 0;
      const bFrom = b.effectiveFromUtc ? Date.parse(b.effectiveFromUtc) : 0;
      return bFrom - aFrom;
    });

  if (matching.length === 0) {
    throw new Error(`No effective tax configuration found for ${atUtc}`);
  }
  return matching[0]!;
}

export function calculateLineTax(
  input: TaxLineInput,
  pricesIncludeTax: boolean,
  taxConfig: TaxConfig = GH_ACT_1151_DEFAULT_CONFIG,
): TaxLineResult {
  assertNonNegativeInt(input.unitPriceMinor, 'unitPriceMinor');
  assertNonNegativeInt(input.quantity, 'quantity');
  const discountMinor = input.discountMinor ?? 0;
  assertNonNegativeInt(discountMinor, 'discountMinor');
  assertNonNegativeInt(taxConfig.nhilBps, 'nhilBps');
  assertNonNegativeInt(taxConfig.getfundBps, 'getfundBps');
  assertNonNegativeInt(taxConfig.vatBps, 'vatBps');

  const subtotalMinor = input.unitPriceMinor * input.quantity;
  if (discountMinor > subtotalMinor) {
    throw new RangeError(
      `discountMinor (${discountMinor}) cannot exceed subtotalMinor (${subtotalMinor})`,
    );
  }

  const taxableBaseInput = subtotalMinor - discountMinor;
  const taxClass: TaxClass = input.taxClass ?? 'standard';

  if (taxClass !== 'standard' || taxableBaseInput === 0) {
    return {
      subtotalMinor,
      discountMinor,
      netMinor: taxableBaseInput,
      nhilMinor: 0,
      getfundMinor: 0,
      vatMinor: 0,
      lineTotalMinor: taxableBaseInput,
    };
  }

  const bpsDenom = 10_000;
  const totalRateBps = taxConfig.nhilBps + taxConfig.getfundBps + taxConfig.vatBps;

  if (pricesIncludeTax) {
    const approxNet = roundHalfUp(taxableBaseInput * bpsDenom, bpsDenom + totalRateBps);
    const nhilMinor = roundHalfUp(approxNet * taxConfig.nhilBps, bpsDenom);
    const getfundMinor = roundHalfUp(approxNet * taxConfig.getfundBps, bpsDenom);
    const vatMinor = roundHalfUp(approxNet * taxConfig.vatBps, bpsDenom);
    // Keep exact sum invariant: net + nhil + getfund + vat === lineTotalMinor
    const netMinor = taxableBaseInput - nhilMinor - getfundMinor - vatMinor;

    return {
      subtotalMinor,
      discountMinor,
      netMinor,
      nhilMinor,
      getfundMinor,
      vatMinor,
      lineTotalMinor: taxableBaseInput,
    };
  }

  const netMinor = taxableBaseInput;
  const nhilMinor = roundHalfUp(netMinor * taxConfig.nhilBps, bpsDenom);
  const getfundMinor = roundHalfUp(netMinor * taxConfig.getfundBps, bpsDenom);
  const vatMinor = roundHalfUp(netMinor * taxConfig.vatBps, bpsDenom);
  const lineTotalMinor = netMinor + nhilMinor + getfundMinor + vatMinor;

  return {
    subtotalMinor,
    discountMinor,
    netMinor,
    nhilMinor,
    getfundMinor,
    vatMinor,
    lineTotalMinor,
  };
}

function apportionOrderDiscount(
  postLineDiscounts: number[],
  orderDiscountMinor: number,
): number[] {
  assertNonNegativeInt(orderDiscountMinor, 'orderDiscountMinor');
  const allocations = new Array<number>(postLineDiscounts.length).fill(0);
  if (orderDiscountMinor === 0) {
    return allocations;
  }

  const totalBase = postLineDiscounts.reduce((sum, v) => sum + v, 0);
  if (orderDiscountMinor > totalBase) {
    throw new RangeError(
      `orderDiscountMinor (${orderDiscountMinor}) cannot exceed post-line-discount subtotal (${totalBase})`,
    );
  }
  if (totalBase === 0) {
    return allocations;
  }

  const remainders: Array<{ index: number; rem: number }> = [];
  let allocatedSum = 0;

  for (let i = 0; i < postLineDiscounts.length; i++) {
    const base = postLineDiscounts[i]!;
    if (base === 0) {
      remainders.push({ index: i, rem: -1 });
      continue;
    }
    const product = orderDiscountMinor * base;
    const floorShare = Math.floor(product / totalBase);
    allocations[i] = floorShare;
    allocatedSum += floorShare;
    remainders.push({ index: i, rem: product % totalBase });
  }

  let leftover = orderDiscountMinor - allocatedSum;
  remainders.sort((a, b) => (b.rem !== a.rem ? b.rem - a.rem : a.index - b.index));

  for (const entry of remainders) {
    if (leftover <= 0) break;
    if (entry.rem < 0) continue;
    allocations[entry.index] = allocations[entry.index]! + 1;
    leftover--;
  }

  return allocations;
}

export function calculateBasketTax(
  inputs: TaxLineInput[],
  pricesIncludeTax: boolean,
  options: BasketTaxOptions = {},
): BasketTaxResult {
  const taxConfig = options.taxConfig ?? GH_ACT_1151_DEFAULT_CONFIG;
  const orderDiscountMinor = options.orderDiscountMinor ?? 0;

  const postLineDiscounts = inputs.map((item) => {
    assertNonNegativeInt(item.unitPriceMinor, 'unitPriceMinor');
    assertNonNegativeInt(item.quantity, 'quantity');
    const lineDisc = item.discountMinor ?? 0;
    assertNonNegativeInt(lineDisc, 'discountMinor');
    const subtotal = item.unitPriceMinor * item.quantity;
    if (lineDisc > subtotal) {
      throw new RangeError(`discountMinor (${lineDisc}) cannot exceed subtotalMinor (${subtotal})`);
    }
    return subtotal - lineDisc;
  });

  const orderShares = apportionOrderDiscount(postLineDiscounts, orderDiscountMinor);

  const lines = inputs.map((item, idx) =>
    calculateLineTax(
      {
        ...item,
        discountMinor: (item.discountMinor ?? 0) + (orderShares[idx] ?? 0),
      },
      pricesIncludeTax,
      taxConfig,
    ),
  );

  return aggregateLines(lines);
}

export function calculateReturnLineTax(
  input: ReturnLineInput,
  pricesIncludeTax: boolean,
  taxConfig: TaxConfig = GH_ACT_1151_DEFAULT_CONFIG,
): TaxLineResult {
  assertNonNegativeInt(input.unitPriceMinor, 'unitPriceMinor');
  assertNonNegativeInt(input.originalQuantity, 'originalQuantity');
  assertNonNegativeInt(input.returnQuantity, 'returnQuantity');
  if (input.originalQuantity === 0 || input.returnQuantity > input.originalQuantity) {
    throw new RangeError(
      `Invalid returnQuantity (${input.returnQuantity}) for originalQuantity (${input.originalQuantity})`,
    );
  }
  const origDiscount = input.originalDiscountMinor ?? 0;
  assertNonNegativeInt(origDiscount, 'originalDiscountMinor');

  const proportionalDiscount = roundHalfUp(
    origDiscount * input.returnQuantity,
    input.originalQuantity,
  );

  return calculateLineTax(
    {
      unitPriceMinor: input.unitPriceMinor,
      quantity: input.returnQuantity,
      discountMinor: proportionalDiscount,
      taxClass: input.taxClass,
    },
    pricesIncludeTax,
    taxConfig,
  );
}

export function calculateReturnBasketTax(
  inputs: ReturnLineInput[],
  pricesIncludeTax: boolean,
  taxConfig: TaxConfig = GH_ACT_1151_DEFAULT_CONFIG,
): BasketTaxResult {
  const lines = inputs.map((item) =>
    calculateReturnLineTax(item, pricesIncludeTax, taxConfig),
  );
  return aggregateLines(lines);
}

function aggregateLines(lines: TaxLineResult[]): BasketTaxResult {
  return lines.reduce<BasketTaxResult>(
    (acc, line) => ({
      lines: [...acc.lines, line],
      subtotalMinor: acc.subtotalMinor + line.subtotalMinor,
      discountMinor: acc.discountMinor + line.discountMinor,
      netMinor: acc.netMinor + line.netMinor,
      nhilMinor: acc.nhilMinor + line.nhilMinor,
      getfundMinor: acc.getfundMinor + line.getfundMinor,
      vatMinor: acc.vatMinor + line.vatMinor,
      totalMinor: acc.totalMinor + line.lineTotalMinor,
    }),
    {
      lines: [],
      subtotalMinor: 0,
      discountMinor: 0,
      netMinor: 0,
      nhilMinor: 0,
      getfundMinor: 0,
      vatMinor: 0,
      totalMinor: 0,
    },
  );
}
