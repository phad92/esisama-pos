import crypto from 'node:crypto';
import type { DatabaseSync } from 'node:sqlite';
import type {
  EsisamaSaleItemPayload,
  EsisamaSalePayload,
  SyncOutboxEventType,
  SyncPushOperation,
} from '@esisama/contracts';
import type { SqlitePosRepository } from '../../local-db/sqlite-repository.js';
import { generateUuidv7 } from '../../local-db/uuidv7.js';
import type { EntitlementService } from '../security/entitlement-verifier.js';
import { SyncHttpError, type EsisamaSyncClient } from './connector-client.js';
import { GraFiscalService, type GraEvatClient } from './gra-evat.js';

export const MAX_OUTBOX_ATTEMPTS = 8;
const OUTBOX_LEASE_MS = 60_000;
const BASE_BACKOFF_MS = 2_000;
const MAX_BACKOFF_MS = 5 * 60_000;

const CLOUD_EVENT_TYPES = new Set<SyncOutboxEventType>([
  'SHIFT_OPENED',
  'SHIFT_CLOSED',
  'CASH_MOVEMENT_RECORDED',
  'SALE_COMPLETED',
  'SALE_VOIDED',
  'RETURN_CREATED',
  'PAYMENT_OVERRIDE_RECORDED',
  'STOCK_MOVEMENT_RECORDED',
  'AUDIT_EVENT_RECORDED',
]);

export interface OutboxRunResult {
  processed: number;
  synced: number;
  failed: number;
  quarantined: number;
}

/**
 * Computes exponential backoff with deterministic/bounded random jitter (ADR-001).
 */
export function computeBackoffWithJitterMs(
  attemptNo: number,
  jitterFn: () => number = () => crypto.randomInt(0, 1000) / 1000,
): number {
  const exp = Math.min(MAX_BACKOFF_MS, BASE_BACKOFF_MS * 2 ** Math.max(0, attemptNo - 1));
  const jitter = Math.floor(exp * 0.25 * Math.max(0, Math.min(1, jitterFn())));
  return Math.min(MAX_BACKOFF_MS, exp + jitter);
}

/**
 * Durable outbox worker implementing PENDING -> PROCESSING -> COMPLETED | FAILED | QUARANTINED
 * with exponential backoff + jitter, idempotency keys, preserved outbox_attempts history,
 * and offline GRA E-VAT invoice/credit-note retries.
 */
export class OutboxWorker {
  private readonly fiscalService: GraFiscalService;
  private inFlightRun: Promise<OutboxRunResult> | null = null;

  constructor(
    private readonly db: DatabaseSync,
    private readonly repo: SqlitePosRepository,
    private readonly syncClient: EsisamaSyncClient,
    private readonly graClient: GraEvatClient,
    private readonly entitlements?: EntitlementService,
    private readonly jitterFn?: () => number,
  ) {
    this.fiscalService = new GraFiscalService(db, graClient);
  }

  async runOnce(nowMs: number = Date.now()): Promise<OutboxRunResult> {
    if (this.inFlightRun) {
      return this.inFlightRun;
    }
    this.inFlightRun = this.executeRunOnce(nowMs).finally(() => {
      this.inFlightRun = null;
    });
    return this.inFlightRun;
  }

  private async executeRunOnce(nowMs: number): Promise<OutboxRunResult> {
    const nowIso = new Date(nowMs).toISOString();
    const leaseUntilIso = new Date(nowMs + OUTBOX_LEASE_MS).toISOString();

    let events: Array<Record<string, unknown>> = [];
    this.db.exec('BEGIN IMMEDIATE');
    try {
      events = this.db
        .prepare(
          `SELECT * FROM outbox_events
           WHERE status IN ('PENDING', 'FAILED')
             AND next_attempt_at <= ?
             AND (locked_until IS NULL OR locked_until <= ?)
           ORDER BY created_at ASC
           LIMIT 50`,
        )
        .all(nowIso, nowIso) as Array<Record<string, unknown>>;

      if (events.length > 0) {
        const lockStmt = this.db.prepare(
          "UPDATE outbox_events SET status = 'PROCESSING', locked_until = ? WHERE id = ?",
        );
        for (const ev of events) {
          lockStmt.run(leaseUntilIso, String(ev.id));
        }
      }
      this.db.exec('COMMIT');
    } catch (err) {
      this.db.exec('ROLLBACK');
      throw err;
    }

    if (events.length === 0) {
      return { processed: 0, synced: 0, failed: 0, quarantined: 0 };
    }

    let processed = 0;
    let synced = 0;
    let failed = 0;
    let quarantined = 0;

    const cloudBatch: Array<{
      row: Record<string, unknown>;
      op: SyncPushOperation;
    }> = [];

    for (const ev of events) {
      const id = String(ev.id);
      const eventType = String(ev.event_type);
      const attempts = Number(ev.attempts);

      if (eventType === 'GRA_INVOICE' || eventType === 'GRA_CREDIT_NOTE') {
        processed++;
        const outcome = await this.processLocalFiscalEvent(ev, nowMs);
        if (outcome === 'COMPLETED') synced++;
        else if (outcome === 'QUARANTINED') quarantined++;
        else failed++;
        continue;
      }

      if (!CLOUD_EVENT_TYPES.has(eventType as SyncOutboxEventType)) {
        processed++;
        this.quarantineOperation(id, attempts + 1, null, 'UNKNOWN_EVENT_TYPE', `Unsupported outbox event type: ${eventType}`, nowMs);
        quarantined++;
        continue;
      }

      let parsedPayload: Record<string, unknown>;
      try {
        parsedPayload = JSON.parse(String(ev.payload)) as Record<string, unknown>;
      } catch {
        processed++;
        this.quarantineOperation(id, attempts + 1, null, 'MALFORMED_JSON', 'Corrupted JSON payload in outbox_events', nowMs);
        quarantined++;
        continue;
      }

      cloudBatch.push({
        row: ev,
        op: {
          operation_id: id,
          idempotency_key: String(ev.idempotency_key),
          event_type: eventType as SyncOutboxEventType,
          event_schema_version: Number(ev.event_schema_version ?? 1),
          occurred_at_utc: String(ev.created_at),
          payload: parsedPayload,
        },
      });
    }

    if (cloudBatch.length > 0) {
      const identity = this.repo.getTerminalIdentity();
      const batchIdempotencyKey = generateUuidv7(nowMs);
      try {
        const pushRes = await this.syncClient.pushOutbox(
          {
            terminal_id: identity.terminalId,
            client_time_utc: nowIso,
            operations: cloudBatch.map((b) => b.op),
          },
          batchIdempotencyKey,
        );

        if (pushRes.data.entitlement_snapshot && this.entitlements) {
          this.entitlements.applySnapshot(pushRes.data.entitlement_snapshot, nowMs);
        }

        const resultMap = new Map(
          (pushRes.data.results ?? []).map((r) => [r.operation_id, r]),
        );

        for (const entry of cloudBatch) {
          processed++;
          const id = String(entry.row.id);
          const eventType = String(entry.row.event_type);
          const aggregateId = String(entry.row.aggregate_id);
          const nextAttemptNo = Number(entry.row.attempts) + 1;
          const itemResult = resultMap.get(id);

          if (!itemResult) {
            this.markRetryableFailure(
              id,
              nextAttemptNo,
              502,
              'MISSING_RESULT',
              'Server omitted operation from /sync/push results',
              nowMs,
            );
            failed++;
            continue;
          }

          if (itemResult.status === 'ACCEPTED' || itemResult.status === 'DUPLICATE') {
            this.repo.markAggregateSynced(eventType, aggregateId, id);
            this.repo.recordOutboxAttempt({
              outboxEventId: id,
              attemptNo: nextAttemptNo,
              status: 'COMPLETED',
              httpStatus: 200,
              attemptedAtUtc: nowIso,
            });
            synced++;
          } else if (itemResult.status === 'QUARANTINED') {
            this.quarantineOperation(
              id,
              nextAttemptNo,
              422,
              itemResult.error_code ?? 'SERVER_QUARANTINED',
              itemResult.error_message ?? 'Operation quarantined by Esisama Cloud',
              nowMs,
            );
            quarantined++;
          } else {
            const outcome = this.markRetryableFailure(
              id,
              nextAttemptNo,
              503,
              itemResult.error_code ?? 'RETRYABLE_ERROR',
              itemResult.error_message ?? 'Transient server error',
              nowMs,
            );
            if (outcome === 'QUARANTINED') quarantined++;
            else failed++;
          }
        }
      } catch (err) {
        const httpStatus = err instanceof SyncHttpError ? err.status : null;
        const errorCode = err instanceof SyncHttpError ? err.errorCode : 'NETWORK_ERROR';
        const errorMessage = err instanceof Error ? err.message : 'Network error during /sync/push';
        const isSemanticNonRetryable =
          err instanceof SyncHttpError &&
          !err.isRetryable &&
          !err.isUpgradeRequired &&
          err.status !== 401 &&
          err.status !== 403;

        for (const entry of cloudBatch) {
          processed++;
          const id = String(entry.row.id);
          const nextAttemptNo = Number(entry.row.attempts) + 1;

          if (isSemanticNonRetryable) {
            this.quarantineOperation(id, nextAttemptNo, httpStatus, errorCode, errorMessage, nowMs);
            quarantined++;
          } else {
            const outcome = this.markRetryableFailure(
              id,
              nextAttemptNo,
              httpStatus,
              errorCode,
              errorMessage,
              nowMs,
            );
            if (outcome === 'QUARANTINED') quarantined++;
            else failed++;
          }
        }
      }
    }

    return { processed, synced, failed, quarantined };
  }

  private async processLocalFiscalEvent(
    ev: Record<string, unknown>,
    nowMs: number,
  ): Promise<'COMPLETED' | 'FAILED' | 'QUARANTINED'> {
    const id = String(ev.id);
    const eventType = String(ev.event_type);
    const nextAttemptNo = Number(ev.attempts) + 1;
    const nowIso = new Date(nowMs).toISOString();

    try {
      if (eventType === 'GRA_INVOICE') {
        const payload = JSON.parse(String(ev.payload)) as {
          saleId: string;
          buyerName?: string;
          buyerTin?: string;
          items: EsisamaSaleItemPayload[];
        };
        const sale = this.repo.listSales().find((s) => s.id === payload.saleId);
        if (!sale) {
          this.quarantineOperation(
            id,
            nextAttemptNo,
            null,
            'ORPHAN_SALE',
            `Missing local_sales record for GRA_INVOICE (${payload.saleId})`,
            nowMs,
          );
          return 'QUARANTINED';
        }
        await this.fiscalService.submitInvoiceIdempotent(
          sale,
          payload.items,
          payload.buyerName,
          payload.buyerTin,
        );
      } else {
        const payload = JSON.parse(String(ev.payload)) as {
          returnId: string;
          saleId: string;
          creditNoteNumber: string;
          amountMinor: number;
          reason: string;
          createdAt: string;
        };
        await this.fiscalService.submitCreditNoteIdempotent(payload);
      }

      this.db
        .prepare("UPDATE outbox_events SET status = 'COMPLETED', locked_until = NULL, last_error = NULL WHERE id = ?")
        .run(id);
      this.repo.recordOutboxAttempt({
        outboxEventId: id,
        attemptNo: nextAttemptNo,
        status: 'COMPLETED',
        httpStatus: 200,
        attemptedAtUtc: nowIso,
      });
      return 'COMPLETED';
    } catch (err) {
      const msg = err instanceof Error ? err.message : 'GRA E-VAT error';
      return this.markRetryableFailure(id, nextAttemptNo, null, 'GRA_EVAT_ERROR', msg, nowMs);
    }
  }

  private quarantineOperation(
    id: string,
    attemptNo: number,
    httpStatus: number | null,
    errorCode: string,
    errorMessage: string,
    nowMs: number,
  ): void {
    const nowIso = new Date(nowMs).toISOString();
    this.db
      .prepare(
        "UPDATE outbox_events SET status = 'QUARANTINED', attempts = ?, locked_until = NULL, last_error = ? WHERE id = ?",
      )
      .run(attemptNo, `${errorCode}: ${errorMessage}`.slice(0, 500), id);
    this.repo.recordOutboxAttempt({
      outboxEventId: id,
      attemptNo,
      status: 'QUARANTINED',
      httpStatus,
      errorCode,
      errorMessage,
      attemptedAtUtc: nowIso,
    });
    this.repo.appendAuditLog('system', 'OUTBOX_OPERATION_QUARANTINED', {
      outboxId: id,
      attemptNo,
      errorCode,
      errorMessage,
    });
  }

  private markRetryableFailure(
    id: string,
    attemptNo: number,
    httpStatus: number | null,
    errorCode: string,
    errorMessage: string,
    nowMs: number,
  ): 'FAILED' | 'QUARANTINED' {
    if (attemptNo >= MAX_OUTBOX_ATTEMPTS) {
      this.quarantineOperation(id, attemptNo, httpStatus, errorCode, errorMessage, nowMs);
      return 'QUARANTINED';
    }

    const backoffMs = computeBackoffWithJitterMs(attemptNo, this.jitterFn);
    const nextAttemptAt = new Date(nowMs + backoffMs).toISOString();
    const nowIso = new Date(nowMs).toISOString();

    this.db
      .prepare(
        "UPDATE outbox_events SET status = 'FAILED', attempts = ?, next_attempt_at = ?, locked_until = NULL, last_error = ? WHERE id = ?",
      )
      .run(attemptNo, nextAttemptAt, `${errorCode}: ${errorMessage}`.slice(0, 500), id);
    this.repo.recordOutboxAttempt({
      outboxEventId: id,
      attemptNo,
      status: 'FAILED',
      httpStatus,
      errorCode,
      errorMessage,
      attemptedAtUtc: nowIso,
    });
    return 'FAILED';
  }
}

export type { EsisamaSalePayload };
