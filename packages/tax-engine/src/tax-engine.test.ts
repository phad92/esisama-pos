import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';
import {
  calculateBasketTax,
  calculateLineTax,
  calculateReturnBasketTax,
  selectEffectiveTaxConfig,
  type TaxClass,
  type TaxConfig,
} from './index.js';

interface VectorLineExpected {
  subtotal_minor: number;
  discount_minor: number;
  net_minor: number;
  nhil_minor: number;
  getfund_minor: number;
  vat_minor: number;
  line_total_minor: number;
}

interface SharedTaxVector {
  id: string;
  description: string;
  mode: 'sale' | 'return';
  tax_config: {
    code: string;
    nhil_bps: number;
    getfund_bps: number;
    vat_bps: number;
  };
  prices_include_tax: boolean;
  order_discount_minor: number;
  items: Array<{
    unit_price_minor: number;
    quantity?: number;
    discount_minor?: number;
    original_quantity?: number;
    return_quantity?: number;
    original_discount_minor?: number;
    tax_class: TaxClass;
  }>;
  expected: {
    lines: VectorLineExpected[];
    subtotal_minor: number;
    discount_minor: number;
    net_minor: number;
    nhil_minor: number;
    getfund_minor: number;
    vat_minor: number;
    total_minor: number;
  };
}

interface VectorFile {
  schema_version: number;
  rounding_rule: string;
  vectors: SharedTaxVector[];
}

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const vectorsPath = path.resolve(__dirname, '../../test-vectors/tax-pricing-vectors.json');
const vectorFile = JSON.parse(fs.readFileSync(vectorsPath, 'utf8')) as VectorFile;

describe('Shared Tax & Pricing Vectors (packages/test-vectors/tax-pricing-vectors.json)', () => {
  it('contains at least 25 shared vectors', () => {
    expect(vectorFile.vectors.length).toBeGreaterThanOrEqual(25);
  });

  for (const vec of vectorFile.vectors) {
    it(`${vec.id}: ${vec.description}`, () => {
      const taxConfig: TaxConfig = {
        code: vec.tax_config.code,
        nhilBps: vec.tax_config.nhil_bps,
        getfundBps: vec.tax_config.getfund_bps,
        vatBps: vec.tax_config.vat_bps,
      };

      const result =
        vec.mode === 'return'
          ? calculateReturnBasketTax(
              vec.items.map((item) => ({
                unitPriceMinor: item.unit_price_minor,
                originalQuantity: item.original_quantity!,
                returnQuantity: item.return_quantity!,
                originalDiscountMinor: item.original_discount_minor ?? 0,
                taxClass: item.tax_class,
              })),
              vec.prices_include_tax,
              taxConfig,
            )
          : calculateBasketTax(
              vec.items.map((item) => ({
                unitPriceMinor: item.unit_price_minor,
                quantity: item.quantity!,
                discountMinor: item.discount_minor ?? 0,
                taxClass: item.tax_class,
              })),
              vec.prices_include_tax,
              {
                orderDiscountMinor: vec.order_discount_minor,
                taxConfig,
              },
            );

      expect(result.subtotalMinor).toBe(vec.expected.subtotal_minor);
      expect(result.discountMinor).toBe(vec.expected.discount_minor);
      expect(result.netMinor).toBe(vec.expected.net_minor);
      expect(result.nhilMinor).toBe(vec.expected.nhil_minor);
      expect(result.getfundMinor).toBe(vec.expected.getfund_minor);
      expect(result.vatMinor).toBe(vec.expected.vat_minor);
      expect(result.totalMinor).toBe(vec.expected.total_minor);
      expect(
        result.netMinor + result.nhilMinor + result.getfundMinor + result.vatMinor,
      ).toBe(result.totalMinor);

      expect(result.lines.length).toBe(vec.expected.lines.length);
      result.lines.forEach((line, idx) => {
        const exp = vec.expected.lines[idx]!;
        expect(line).toEqual({
          subtotalMinor: exp.subtotal_minor,
          discountMinor: exp.discount_minor,
          netMinor: exp.net_minor,
          nhilMinor: exp.nhil_minor,
          getfundMinor: exp.getfund_minor,
          vatMinor: exp.vat_minor,
          lineTotalMinor: exp.line_total_minor,
        });
      });
    });
  }
});

describe('Effective-dated tax config selection & guards', () => {
  it('selects the active effective-dated config for a timestamp', () => {
    const configs: TaxConfig[] = [
      {
        code: 'GH_2025',
        nhilBps: 250,
        getfundBps: 250,
        vatBps: 1250,
        effectiveFromUtc: '2025-01-01T00:00:00.000Z',
        effectiveToUtc: '2026-01-01T00:00:00.000Z',
      },
      {
        code: 'GH_ACT_1151_2026',
        nhilBps: 250,
        getfundBps: 250,
        vatBps: 1500,
        effectiveFromUtc: '2026-01-01T00:00:00.000Z',
        effectiveToUtc: null,
      },
    ];

    expect(selectEffectiveTaxConfig(configs, '2025-06-01T12:00:00.000Z').code).toBe('GH_2025');
    expect(selectEffectiveTaxConfig(configs, '2026-12-11T19:00:00.000Z').code).toBe(
      'GH_ACT_1151_2026',
    );
  });

  it('rejects negative inputs or discounts exceeding subtotal', () => {
    expect(() =>
      calculateLineTax({ unitPriceMinor: -10, quantity: 1 }, false),
    ).toThrow(RangeError);
    expect(() =>
      calculateLineTax({ unitPriceMinor: 100, quantity: 1, discountMinor: 200 }, false),
    ).toThrow(RangeError);
  });
});
