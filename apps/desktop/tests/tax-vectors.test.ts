import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import {
  calculateBasketTax,
  calculateReturnBasketTax,
  type TaxClass,
  type TaxConfig,
} from '@esisama/tax-engine';

interface VectorFile {
  schema_version: number;
  rounding_rule: string;
  vectors: Array<{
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
      original_quantity?: number;
      return_quantity?: number;
      discount_minor?: number;
      original_discount_minor?: number;
      tax_class: TaxClass;
    }>;
    expected: {
      lines: Array<{
        subtotal_minor: number;
        discount_minor: number;
        net_minor: number;
        nhil_minor: number;
        getfund_minor: number;
        vat_minor: number;
        line_total_minor: number;
      }>;
      subtotal_minor: number;
      discount_minor: number;
      net_minor: number;
      nhil_minor: number;
      getfund_minor: number;
      vat_minor: number;
      total_minor: number;
    };
  }>;
}

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const vectorsPath = path.resolve(__dirname, '../../../../packages/test-vectors/tax-pricing-vectors.json');

describe('Desktop Verification of Shared packages/test-vectors/tax-pricing-vectors.json', () => {
  it('passes 100% of shared Ghana Act 1151 tax and pricing vectors', () => {
    const raw = fs.readFileSync(vectorsPath, 'utf8');
    const suite = JSON.parse(raw) as VectorFile;
    assert.ok(suite.vectors.length >= 25, `Expected >= 25 vectors, got ${suite.vectors.length}`);

    for (const vec of suite.vectors) {
      const cfg: TaxConfig = {
        code: vec.tax_config.code,
        nhilBps: vec.tax_config.nhil_bps,
        getfundBps: vec.tax_config.getfund_bps,
        vatBps: vec.tax_config.vat_bps,
      };

      const actual =
        vec.mode === 'return'
          ? calculateReturnBasketTax(
              vec.items.map((it) => ({
                unitPriceMinor: it.unit_price_minor,
                originalQuantity: it.original_quantity ?? it.quantity ?? 1,
                returnQuantity: it.return_quantity ?? it.quantity ?? 1,
                originalDiscountMinor: it.original_discount_minor ?? it.discount_minor ?? 0,
                taxClass: it.tax_class,
              })),
              vec.prices_include_tax,
              cfg,
            )
          : calculateBasketTax(
              vec.items.map((it) => ({
                unitPriceMinor: it.unit_price_minor,
                quantity: it.quantity ?? 1,
                discountMinor: it.discount_minor ?? 0,
                taxClass: it.tax_class,
              })),
              vec.prices_include_tax,
              {
                orderDiscountMinor: vec.order_discount_minor,
                taxConfig: cfg,
              },
            );

      assert.equal(actual.subtotalMinor, vec.expected.subtotal_minor, `${vec.id}: subtotalMinor`);
      assert.equal(actual.discountMinor, vec.expected.discount_minor, `${vec.id}: discountMinor`);
      assert.equal(actual.netMinor, vec.expected.net_minor, `${vec.id}: netMinor`);
      assert.equal(actual.nhilMinor, vec.expected.nhil_minor, `${vec.id}: nhilMinor`);
      assert.equal(actual.getfundMinor, vec.expected.getfund_minor, `${vec.id}: getfundMinor`);
      assert.equal(actual.vatMinor, vec.expected.vat_minor, `${vec.id}: vatMinor`);
      assert.equal(actual.totalMinor, vec.expected.total_minor, `${vec.id}: totalMinor`);

      assert.equal(actual.lines.length, vec.expected.lines.length, `${vec.id}: line count`);
      actual.lines.forEach((line, idx) => {
        const exp = vec.expected.lines[idx]!;
        assert.equal(line.netMinor, exp.net_minor, `${vec.id} line[${idx}] net`);
        assert.equal(line.nhilMinor, exp.nhil_minor, `${vec.id} line[${idx}] nhil`);
        assert.equal(line.getfundMinor, exp.getfund_minor, `${vec.id} line[${idx}] getfund`);
        assert.equal(line.vatMinor, exp.vat_minor, `${vec.id} line[${idx}] vat`);
        assert.equal(line.lineTotalMinor, exp.line_total_minor, `${vec.id} line[${idx}] total`);
      });
    }
  });
});
