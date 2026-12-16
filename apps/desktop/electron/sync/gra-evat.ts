import crypto from 'node:crypto';
import type { DatabaseSync } from 'node:sqlite';
import type { EsisamaSaleItemPayload } from '@esisama/contracts';
import type { EsisamaLocalSaleRecord } from '../../local-db/types.js';
import { generateUuidv7 } from '../../local-db/uuidv7.js';

export type GraEvatMode = 'mock' | 'sandbox' | 'production';

export interface GraFiscalResponse {
  sdcId: string;
  qrPayload: string;
  signedAt: string;
  isSimulation?: boolean;
}

export interface GraCreditNoteInput {
  returnId: string;
  saleId: string;
  creditNoteNumber: string;
  amountMinor: number;
  reason: string;
  createdAt: string;
}

export interface GraEvatClient {
  submitInvoice(
    sale: EsisamaLocalSaleRecord,
    items: EsisamaSaleItemPayload[],
    buyerName?: string | null,
    buyerTin?: string | null,
    submissionRef?: string,
  ): Promise<GraFiscalResponse>;
  submitCreditNote(creditNote: GraCreditNoteInput, submissionRef?: string): Promise<GraFiscalResponse>;
  reconcileInvoice?(submissionRef: string): Promise<GraFiscalResponse | null>;
  reconcileCreditNote?(submissionRef: string): Promise<GraFiscalResponse | null>;
}

function validateGraResponse(raw: unknown): GraFiscalResponse {
  const data = raw as Partial<GraFiscalResponse> | null;
  if (
    !data ||
    typeof data.sdcId !== 'string' ||
    !data.sdcId.trim() ||
    typeof data.qrPayload !== 'string' ||
    !data.qrPayload.trim()
  ) {
    throw new Error('Invalid GRA E-VAT response: missing sdcId or qrPayload');
  }
  return {
    sdcId: data.sdcId.trim(),
    qrPayload: data.qrPayload.trim(),
    signedAt: typeof data.signedAt === 'string' && data.signedAt ? data.signedAt : new Date().toISOString(),
    isSimulation: Boolean(data.isSimulation),
  };
}

function isProductionEnv(): boolean {
  return (process.env.ESISAMA_ENV || process.env.WOOPOS_ENV) === 'production';
}

/**
 * HTTP client for GRA E-VAT VSDC/VCIS API (sandbox or production when official credentials are configured).
 */
export class HttpGraEvatClient implements GraEvatClient {
  constructor(
    private readonly baseUrl: string,
    private readonly securityKey: string,
    private readonly mode: GraEvatMode = 'sandbox',
    private readonly timeoutMs = 4000,
  ) {}

  async submitInvoice(
    sale: EsisamaLocalSaleRecord,
    items: EsisamaSaleItemPayload[],
    buyerName?: string | null,
    buyerTin?: string | null,
    submissionRef = `GRA-INV-${sale.id}`,
  ): Promise<GraFiscalResponse> {
    const res = await this.post(
      '/invoices',
      {
        submissionRef,
        invoiceNumber: sale.receiptNumber,
        currency: sale.currency,
        netMinor: sale.netMinor,
        nhilMinor: sale.nhilMinor,
        getfundMinor: sale.getfundMinor,
        vatMinor: sale.vatMinor,
        totalMinor: sale.totalMinor,
        buyerName: buyerName ?? undefined,
        buyerTin: buyerTin ?? undefined,
        items,
      },
      submissionRef,
    );
    return {
      ...res,
      isSimulation: this.mode !== 'production' ? true : res.isSimulation,
    };
  }

  async submitCreditNote(
    creditNote: GraCreditNoteInput,
    submissionRef = `GRA-CN-${creditNote.returnId}`,
  ): Promise<GraFiscalResponse> {
    const res = await this.post('/credit-notes', { ...creditNote, submissionRef }, submissionRef);
    return {
      ...res,
      isSimulation: this.mode !== 'production' ? true : res.isSimulation,
    };
  }

  async reconcileInvoice(submissionRef: string): Promise<GraFiscalResponse | null> {
    return this.getByRef(`/invoices/by-ref/${encodeURIComponent(submissionRef)}`);
  }

  async reconcileCreditNote(submissionRef: string): Promise<GraFiscalResponse | null> {
    return this.getByRef(`/credit-notes/by-ref/${encodeURIComponent(submissionRef)}`);
  }

  private async getByRef(routePath: string): Promise<GraFiscalResponse | null> {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), this.timeoutMs);
    try {
      const res = await fetch(`${this.baseUrl.replace(/\/+$/, '')}${routePath}`, {
        method: 'GET',
        headers: {
          'X-GRA-Security-Key': this.securityKey,
        },
        signal: controller.signal,
      });
      if (res.status === 404) {
        return null;
      }
      if (!res.ok) {
        throw new Error(`GRA E-VAT reconcile HTTP ${res.status}`);
      }
      return validateGraResponse(await res.json());
    } finally {
      clearTimeout(timer);
    }
  }

  private async post(routePath: string, body: unknown, idempotencyKey: string): Promise<GraFiscalResponse> {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), this.timeoutMs);
    try {
      const res = await fetch(`${this.baseUrl.replace(/\/+$/, '')}${routePath}`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'X-GRA-Security-Key': this.securityKey,
          'X-Idempotency-Key': idempotencyKey,
        },
        body: JSON.stringify(body),
        signal: controller.signal,
      });
      if (!res.ok) {
        throw new Error(`GRA E-VAT HTTP ${res.status}: ${await res.text()}`);
      }
      return validateGraResponse(await res.json());
    } finally {
      clearTimeout(timer);
    }
  }
}

export class UnconfiguredGraEvatClient implements GraEvatClient {
  async submitInvoice(): Promise<GraFiscalResponse> {
    throw new Error('GRA E-VAT is not configured. Enter GRA E-VAT Endpoint URL and API Key in Settings.');
  }

  async submitCreditNote(): Promise<GraFiscalResponse> {
    throw new Error('GRA E-VAT is not configured. Enter GRA E-VAT Endpoint URL and API Key in Settings.');
  }
}

export class ConfigurableGraEvatClient implements GraEvatClient {
  constructor(private current: GraEvatClient) {}

  setClient(next: GraEvatClient): void {
    this.current = next;
  }

  submitInvoice(
    sale: EsisamaLocalSaleRecord,
    items: EsisamaSaleItemPayload[],
    buyerName?: string | null,
    buyerTin?: string | null,
    submissionRef?: string,
  ): Promise<GraFiscalResponse> {
    return this.current.submitInvoice(sale, items, buyerName, buyerTin, submissionRef);
  }

  submitCreditNote(creditNote: GraCreditNoteInput, submissionRef?: string): Promise<GraFiscalResponse> {
    return this.current.submitCreditNote(creditNote, submissionRef);
  }

  reconcileInvoice(submissionRef: string): Promise<GraFiscalResponse | null> {
    return this.current.reconcileInvoice ? this.current.reconcileInvoice(submissionRef) : Promise.resolve(null);
  }

  reconcileCreditNote(submissionRef: string): Promise<GraFiscalResponse | null> {
    return this.current.reconcileCreditNote ? this.current.reconcileCreditNote(submissionRef) : Promise.resolve(null);
  }
}

/**
 * Deterministic stub GRA client for offline/sandbox simulation (explicitly marks isSimulation=true).
 * Never claims live regulatory compliance.
 */
export class StubGraEvatClient implements GraEvatClient {
  constructor(private readonly simulateOffline = false) {
    if (isProductionEnv()) {
      throw new Error('StubGraEvatClient cannot be constructed in production mode');
    }
  }

  async submitInvoice(sale: EsisamaLocalSaleRecord): Promise<GraFiscalResponse> {
    if (this.simulateOffline) {
      throw new Error('GRA E-VAT unreachable (simulated offline)');
    }
    const digest = crypto.createHash('sha256').update(sale.receiptNumber).digest('hex').slice(0, 12).toUpperCase();
    return {
      sdcId: `SDC-${digest}`,
      qrPayload: `https://evat.gra.gov.gh/verify?sdc=SDC-${digest}&rcpt=${encodeURIComponent(sale.receiptNumber)}&tot=${sale.totalMinor}&mode=SIMULATION`,
      signedAt: new Date().toISOString(),
      isSimulation: true,
    };
  }

  async submitCreditNote(creditNote: GraCreditNoteInput): Promise<GraFiscalResponse> {
    if (this.simulateOffline) {
      throw new Error('GRA E-VAT unreachable (simulated offline)');
    }
    const digest = crypto.createHash('sha256').update(creditNote.creditNoteNumber).digest('hex').slice(0, 10).toUpperCase();
    return {
      sdcId: `SDC-CN-${digest}`,
      qrPayload: `https://evat.gra.gov.gh/verify?cn=${encodeURIComponent(creditNote.creditNoteNumber)}&amt=${creditNote.amountMinor}&mode=SIMULATION`,
      signedAt: new Date().toISOString(),
      isSimulation: true,
    };
  }
}

export type MockGraScenario =
  | 'accepted'
  | 'rejected'
  | 'timeout'
  | 'unavailable'
  | 'uncertain'
  | 'duplicate';

export class MockGraEvatClient implements GraEvatClient {
  private readonly acceptedInvoices = new Map<string, GraFiscalResponse>();
  private readonly acceptedCreditNotes = new Map<string, GraFiscalResponse>();
  public scenario: MockGraScenario;

  constructor(scenario: MockGraScenario = 'accepted') {
    if (isProductionEnv()) {
      throw new Error('MockGraEvatClient cannot be constructed in production mode');
    }
    this.scenario = scenario;
  }

  async submitInvoice(
    sale: EsisamaLocalSaleRecord,
    _items: EsisamaSaleItemPayload[],
    _buyerName?: string | null,
    _buyerTin?: string | null,
    submissionRef = `GRA-INV-${sale.id}`,
  ): Promise<GraFiscalResponse> {
    if (this.scenario === 'rejected') {
      throw new Error('GRA E-VAT HTTP 400: Invalid invoice payload (mock)');
    }
    if (this.scenario === 'unavailable') {
      throw new Error('GRA E-VAT HTTP 503: Service unavailable (mock)');
    }
    if (this.scenario === 'timeout') {
      throw new Error('GRA E-VAT request timed out (mock)');
    }
    const existing = this.acceptedInvoices.get(submissionRef);
    if (existing && this.scenario === 'duplicate') {
      throw new Error(`GRA E-VAT HTTP 409: Duplicate submissionRef ${submissionRef} (mock)`);
    }
    const digest = crypto.createHash('sha256').update(submissionRef).digest('hex').slice(0, 10).toUpperCase();
    const res: GraFiscalResponse = {
      sdcId: `SDC-SIM-${digest}`,
      qrPayload: `https://evat.gra.gov.gh/verify?sdc=SDC-SIM-${digest}&rcpt=${encodeURIComponent(sale.receiptNumber)}&mode=SIMULATION`,
      signedAt: new Date().toISOString(),
      isSimulation: true,
    };
    this.acceptedInvoices.set(submissionRef, res);
    if (this.scenario === 'uncertain') {
      throw new Error('GRA E-VAT connection reset after remote accept (mock)');
    }
    return res;
  }

  async reconcileInvoice(submissionRef: string): Promise<GraFiscalResponse | null> {
    return this.acceptedInvoices.get(submissionRef) ?? null;
  }

  async submitCreditNote(
    creditNote: GraCreditNoteInput,
    submissionRef = `GRA-CN-${creditNote.returnId}`,
  ): Promise<GraFiscalResponse> {
    if (this.scenario === 'rejected') {
      throw new Error('GRA E-VAT HTTP 400: Invalid credit note (mock)');
    }
    if (this.scenario === 'unavailable' || this.scenario === 'timeout') {
      throw new Error(`GRA E-VAT ${this.scenario} (mock)`);
    }
    const digest = crypto.createHash('sha256').update(submissionRef).digest('hex').slice(0, 10).toUpperCase();
    const res: GraFiscalResponse = {
      sdcId: `SDC-SIM-CN-${digest}`,
      qrPayload: `https://evat.gra.gov.gh/verify?cn=${encodeURIComponent(creditNote.creditNoteNumber)}&amt=${creditNote.amountMinor}&mode=SIMULATION`,
      signedAt: new Date().toISOString(),
      isSimulation: true,
    };
    this.acceptedCreditNotes.set(submissionRef, res);
    if (this.scenario === 'uncertain') {
      throw new Error('GRA E-VAT connection reset after credit note accept (mock)');
    }
    return res;
  }

  async reconcileCreditNote(submissionRef: string): Promise<GraFiscalResponse | null> {
    return this.acceptedCreditNotes.get(submissionRef) ?? null;
  }
}

export type FiscalSubmissionStatus =
  | 'PENDING'
  | 'SUBMITTING'
  | 'UNKNOWN'
  | 'SIGNED'
  | 'FAILED'
  | 'REQUIRES_RECONCILIATION';

/**
 * Manages online GRA E-VAT signing, idempotent submission tracking, timeout reconciliation,
 * and durable offline queue fallback in SQLite.
 */
export class GraFiscalService {
  constructor(
    private readonly db: DatabaseSync,
    private readonly client: GraEvatClient,
  ) {}

  private recordFiscalAudit(
    saleId: string,
    eventType:
      | 'ATTEMPT'
      | 'SIGNED'
      | 'OFFLINE_QUEUED'
      | 'ORPHAN_QUARANTINED'
      | 'CREDIT_NOTE'
      | 'RECONCILED'
      | 'REQUIRES_RECONCILIATION',
    details: { sdcId?: string; qrPayload?: string; isSimulation?: boolean; errorMessage?: string } = {},
  ): void {
    this.db
      .prepare(
        `INSERT INTO fiscal_audit_logs (id, sale_id, event_type, sdc_id, qr_payload, is_simulation, error_message, created_at)
         VALUES (?, ?, ?, ?, ?, ?, ?, ?)`,
      )
      .run(
        generateUuidv7(),
        saleId,
        eventType,
        details.sdcId ?? null,
        details.qrPayload ?? null,
        details.isSimulation ? 1 : 0,
        details.errorMessage ?? null,
        new Date().toISOString(),
      );
  }

  private getOrCreateSubmission(
    submissionRef: string,
    documentType: 'INVOICE' | 'CREDIT_NOTE',
    aggregateId: string,
  ): { status: FiscalSubmissionStatus; sdcId: string | null; qrPayload: string | null; isSimulation: boolean } {
    const existing = this.db
      .prepare('SELECT status, sdc_id, qr_payload, is_simulation FROM fiscal_submissions WHERE submission_ref = ?')
      .get(submissionRef) as
      | { status: FiscalSubmissionStatus; sdc_id: string | null; qr_payload: string | null; is_simulation: number }
      | undefined;
    if (existing) {
      return {
        status: existing.status,
        sdcId: existing.sdc_id,
        qrPayload: existing.qr_payload,
        isSimulation: Number(existing.is_simulation) === 1,
      };
    }
    const now = new Date().toISOString();
    this.db
      .prepare(
        `INSERT INTO fiscal_submissions (id, submission_ref, document_type, aggregate_id, status, updated_at, created_at)
         VALUES (?, ?, ?, ?, 'PENDING', ?, ?)`,
      )
      .run(generateUuidv7(), submissionRef, documentType, aggregateId, now, now);
    return { status: 'PENDING', sdcId: null, qrPayload: null, isSimulation: false };
  }

  private setSubmissionStatus(
    submissionRef: string,
    status: FiscalSubmissionStatus,
    details: { sdcId?: string; qrPayload?: string; isSimulation?: boolean; errorMessage?: string } = {},
  ): void {
    this.db
      .prepare(
        `UPDATE fiscal_submissions
         SET status = ?,
             sdc_id = COALESCE(?, sdc_id),
             qr_payload = COALESCE(?, qr_payload),
             is_simulation = MAX(is_simulation, ?),
             error_message = ?,
             updated_at = ?
         WHERE submission_ref = ?`,
      )
      .run(
        status,
        details.sdcId ?? null,
        details.qrPayload ?? null,
        details.isSimulation ? 1 : 0,
        details.errorMessage ?? null,
        new Date().toISOString(),
        submissionRef,
      );
  }

  async submitInvoiceIdempotent(
    sale: EsisamaLocalSaleRecord,
    items: EsisamaSaleItemPayload[],
    buyerName?: string | null,
    buyerTin?: string | null,
  ): Promise<GraFiscalResponse> {
    const submissionRef = `GRA-INV-${sale.id}`;
    const existing = this.getOrCreateSubmission(submissionRef, 'INVOICE', sale.id);

    if (existing.status === 'SIGNED' && existing.sdcId && existing.qrPayload) {
      this.db
        .prepare("UPDATE local_sales SET fiscal_status = 'SIGNED', fiscal_sdc_id = ?, fiscal_qr = ?, is_simulation = ? WHERE id = ?")
        .run(existing.sdcId, existing.qrPayload, existing.isSimulation ? 1 : 0, sale.id);
      return {
        sdcId: existing.sdcId,
        qrPayload: existing.qrPayload,
        signedAt: new Date().toISOString(),
        isSimulation: existing.isSimulation,
      };
    }

    if (
      existing.status === 'SUBMITTING' ||
      existing.status === 'UNKNOWN' ||
      existing.status === 'REQUIRES_RECONCILIATION'
    ) {
      if (this.client.reconcileInvoice) {
        try {
          const reconciled = await this.client.reconcileInvoice(submissionRef);
          if (reconciled) {
            this.persistSignedInvoice(sale.id, submissionRef, reconciled, 'RECONCILED');
            return reconciled;
          }
        } catch (err) {
          const msg = err instanceof Error ? err.message : 'Reconciliation failed';
          this.setSubmissionStatus(submissionRef, 'REQUIRES_RECONCILIATION', { errorMessage: msg });
          this.recordFiscalAudit(sale.id, 'REQUIRES_RECONCILIATION', { errorMessage: msg });
          throw err;
        }
      }
    }

    this.setSubmissionStatus(submissionRef, 'SUBMITTING');
    this.recordFiscalAudit(sale.id, 'ATTEMPT');

    try {
      const res = await this.client.submitInvoice(sale, items, buyerName, buyerTin, submissionRef);
      this.persistSignedInvoice(sale.id, submissionRef, res, 'SIGNED');
      return res;
    } catch (err) {
      const msg = err instanceof Error ? err.message : 'Unknown GRA error';
      const isUncertain =
        /timed?\s*out|abort|ECONNRESET|socket hang up|connection reset|network/i.test(msg);
      if (isUncertain && this.client.reconcileInvoice) {
        this.setSubmissionStatus(submissionRef, 'UNKNOWN', { errorMessage: msg });
        try {
          const reconciled = await this.client.reconcileInvoice(submissionRef);
          if (reconciled) {
            this.persistSignedInvoice(sale.id, submissionRef, reconciled, 'RECONCILED');
            return reconciled;
          }
        } catch {
          // Leave in UNKNOWN / REQUIRES_RECONCILIATION for next retry
        }
        this.setSubmissionStatus(submissionRef, 'REQUIRES_RECONCILIATION', { errorMessage: msg });
        this.recordFiscalAudit(sale.id, 'REQUIRES_RECONCILIATION', { errorMessage: msg });
      } else {
        this.setSubmissionStatus(submissionRef, 'FAILED', { errorMessage: msg });
        this.recordFiscalAudit(sale.id, 'OFFLINE_QUEUED', { errorMessage: msg });
      }
      throw err;
    }
  }

  private persistSignedInvoice(
    saleId: string,
    submissionRef: string,
    res: GraFiscalResponse,
    auditType: 'SIGNED' | 'RECONCILED',
  ): void {
    const isSimulation = Boolean(res.isSimulation) || res.qrPayload.includes('mode=SIMULATION');
    this.setSubmissionStatus(submissionRef, 'SIGNED', {
      sdcId: res.sdcId,
      qrPayload: res.qrPayload,
      isSimulation,
    });
    this.db
      .prepare(
        "UPDATE local_sales SET fiscal_status = 'SIGNED', fiscal_sdc_id = ?, fiscal_qr = ?, is_simulation = ? WHERE id = ?",
      )
      .run(res.sdcId, res.qrPayload, isSimulation ? 1 : 0, saleId);
    this.recordFiscalAudit(saleId, auditType, {
      sdcId: res.sdcId,
      qrPayload: res.qrPayload,
      isSimulation,
    });
  }

  async fiscalizeSale(
    sale: EsisamaLocalSaleRecord,
    items: EsisamaSaleItemPayload[],
    buyerName?: string | null,
    buyerTin?: string | null,
  ): Promise<EsisamaLocalSaleRecord> {
    try {
      const signed = await this.submitInvoiceIdempotent(sale, items, buyerName, buyerTin);
      const isSimulation = Boolean(signed.isSimulation) || signed.qrPayload.includes('mode=SIMULATION');
      return {
        ...sale,
        fiscalStatus: 'SIGNED',
        fiscalSdcId: signed.sdcId,
        fiscalQr: signed.qrPayload,
        isSimulation,
      };
    } catch (err) {
      const errMsg = err instanceof Error ? err.message : 'Unknown GRA E-VAT error';
      const nowIso = new Date().toISOString();
      const existingOutbox = this.db
        .prepare("SELECT id FROM outbox_events WHERE event_type = 'GRA_INVOICE' AND aggregate_id = ? AND status IN ('PENDING', 'FAILED') LIMIT 1")
        .get(sale.id) as { id: string } | undefined;

      if (!existingOutbox) {
        const opId = generateUuidv7();
        this.db
          .prepare(
            `INSERT INTO outbox_events (id, idempotency_key, event_type, event_schema_version, aggregate_id, payload, status, attempts, next_attempt_at, created_at)
             VALUES (?, ?, 'GRA_INVOICE', 1, ?, ?, 'PENDING', 0, ?, ?)`,
          )
          .run(
            opId,
            opId,
            sale.id,
            JSON.stringify({ saleId: sale.id, buyerName, buyerTin, items }),
            nowIso,
            nowIso,
          );
      }

      this.recordFiscalAudit(sale.id, 'OFFLINE_QUEUED', { errorMessage: errMsg });
      return sale;
    }
  }

  async submitCreditNoteIdempotent(creditNote: GraCreditNoteInput): Promise<GraFiscalResponse> {
    const submissionRef = `GRA-CN-${creditNote.returnId}`;
    const existing = this.getOrCreateSubmission(submissionRef, 'CREDIT_NOTE', creditNote.returnId);
    if (existing.status === 'SIGNED' && existing.sdcId && existing.qrPayload) {
      this.db
        .prepare("UPDATE local_returns SET fiscal_status = 'SIGNED', fiscal_sdc_id = ?, fiscal_qr = ? WHERE id = ?")
        .run(existing.sdcId, existing.qrPayload, creditNote.returnId);
      return {
        sdcId: existing.sdcId,
        qrPayload: existing.qrPayload,
        signedAt: new Date().toISOString(),
        isSimulation: existing.isSimulation,
      };
    }

    if (
      (existing.status === 'SUBMITTING' ||
        existing.status === 'UNKNOWN' ||
        existing.status === 'REQUIRES_RECONCILIATION') &&
      this.client.reconcileCreditNote
    ) {
      const reconciled = await this.client.reconcileCreditNote(submissionRef);
      if (reconciled) {
        this.setSubmissionStatus(submissionRef, 'SIGNED', {
          sdcId: reconciled.sdcId,
          qrPayload: reconciled.qrPayload,
          isSimulation: reconciled.isSimulation,
        });
        this.db
          .prepare("UPDATE local_returns SET fiscal_status = 'SIGNED', fiscal_sdc_id = ?, fiscal_qr = ? WHERE id = ?")
          .run(reconciled.sdcId, reconciled.qrPayload, creditNote.returnId);
        this.recordFiscalAudit(creditNote.saleId, 'CREDIT_NOTE', {
          sdcId: reconciled.sdcId,
          qrPayload: reconciled.qrPayload,
          isSimulation: reconciled.isSimulation,
        });
        return reconciled;
      }
    }

    this.setSubmissionStatus(submissionRef, 'SUBMITTING');
    try {
      const res = await this.client.submitCreditNote(creditNote, submissionRef);
      this.setSubmissionStatus(submissionRef, 'SIGNED', {
        sdcId: res.sdcId,
        qrPayload: res.qrPayload,
        isSimulation: res.isSimulation,
      });
      this.db
        .prepare("UPDATE local_returns SET fiscal_status = 'SIGNED', fiscal_sdc_id = ?, fiscal_qr = ? WHERE id = ?")
        .run(res.sdcId, res.qrPayload, creditNote.returnId);
      this.recordFiscalAudit(creditNote.saleId, 'CREDIT_NOTE', {
        sdcId: res.sdcId,
        qrPayload: res.qrPayload,
        isSimulation: res.isSimulation,
      });
      return res;
    } catch (err) {
      const msg = err instanceof Error ? err.message : 'Credit note error';
      this.setSubmissionStatus(submissionRef, 'REQUIRES_RECONCILIATION', { errorMessage: msg });
      this.recordFiscalAudit(creditNote.saleId, 'REQUIRES_RECONCILIATION', { errorMessage: msg });
      throw err;
    }
  }
}
