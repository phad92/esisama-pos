import type { DatabaseSync } from 'node:sqlite';
import type { SqlitePosRepository } from '../../local-db/sqlite-repository.js';
import type { EntitlementService } from '../security/entitlement-verifier.js';
import type { MonotonicClockGuard } from '../security/monotonic-clock.js';
import { SyncHttpError, type EsisamaSyncClient } from './connector-client.js';

const SYNC_CURSOR_STREAM = 'esisama_changes';

export interface CatalogueSyncResult {
  mode: 'bootstrap' | 'incremental' | 'compatibility_blocked';
  productsUpserted: number;
  cashiersSynced: number;
  revokedCashiers: string[];
  paymentUpdatesApplied: number;
  nextCursor: string | null;
}

/**
 * Synchronizes Esisama cloud catalogue, tax configurations, cached cashier PINs/revocations,
 * MoMo payment confirmations, and Ed25519-signed entitlement snapshots over `/api/v1/sync/*`.
 */
export class CatalogueSyncService {
  constructor(
    private readonly client: EsisamaSyncClient,
    private readonly repo: SqlitePosRepository,
    private readonly clockGuard: MonotonicClockGuard,
    private readonly db: DatabaseSync,
    private readonly entitlements?: EntitlementService,
    private readonly onCashiersRevoked?: (userIds: string[]) => void,
  ) {}

  async syncOnce(): Promise<CatalogueSyncResult> {
    const existingCursor = this.repo.getSyncCursor(SYNC_CURSOR_STREAM);

    try {
      if (!existingCursor) {
        return await this.runBootstrap();
      }
      return await this.runIncremental(existingCursor);
    } catch (err) {
      if (err instanceof SyncHttpError && err.isUpgradeRequired) {
        this.repo.appendAuditLog('system', 'CLIENT_UPGRADE_REQUIRED', {
          status: err.status,
          message: err.message,
        });
        return {
          mode: 'compatibility_blocked',
          productsUpserted: 0,
          cashiersSynced: 0,
          revokedCashiers: [],
          paymentUpdatesApplied: 0,
          nextCursor: existingCursor,
        };
      }
      throw err;
    }
  }

  private async runBootstrap(): Promise<CatalogueSyncResult> {
    let cursor: string | null = null;
    let totalProducts = 0;
    let totalCashiers = 0;
    const revokedSet = new Set<string>();
    let serverTime = new Date().toISOString();
    let finalCursor: string | null = null;

    while (true) {
      const boot = await this.client.bootstrap(cursor, 200);
      serverTime = boot.server_time_utc;
      this.clockGuard.syncFromServerTime(serverTime);

      if (cursor === null) {
        if (boot.tenant?.id && boot.branch?.id && boot.branch?.terminal_id) {
          const existing = this.repo.getTerminalIdentity();
          this.repo.setTerminalIdentity({
            tenantId: boot.tenant.id,
            branchId: boot.branch.id,
            branchCode: boot.branch.code ?? existing.branchCode,
            registerId: boot.branch.register_id ?? existing.registerId,
            terminalId: boot.branch.terminal_id,
            terminalCode: boot.branch.terminal_code ?? existing.terminalCode,
            registeredAtUtc: serverTime,
          });
        }
        const currency = boot.tenant?.currency_code ?? boot.currency ?? 'GHS';
        const pricesIncludeTax =
          boot.tenant?.prices_include_tax ?? boot.prices_include_tax ?? true;
        this.repo.setSetting('store_currency', currency);
        this.repo.setSetting('prices_include_tax', String(pricesIncludeTax !== false));
        if (boot.tenant?.name) {
          this.repo.setSetting('shop_name', boot.tenant.name);
        }
        if (boot.tenant?.tin) {
          this.repo.setSetting('shop_tin', boot.tenant.tin);
        }
        if (boot.tax_configurations?.length > 0) {
          this.repo.upsertTaxConfigurations(boot.tax_configurations);
        }
      }

      if (boot.products?.length > 0) {
        this.repo.upsertProducts(boot.products);
        totalProducts += boot.products.length;
      }

      if (boot.cashiers?.length > 0) {
        const revoked = this.repo.upsertCashiers(boot.cashiers, serverTime);
        for (const id of revoked) revokedSet.add(id);
        totalCashiers += boot.cashiers.length;
      }

      if (boot.entitlement_snapshot && this.entitlements) {
        this.entitlements.applySnapshot(boot.entitlement_snapshot);
      }

      finalCursor = boot.pagination?.next_cursor ?? finalCursor ?? serverTime;
      if (!boot.pagination?.has_more || !boot.pagination?.next_cursor) {
        break;
      }
      if (boot.pagination.next_cursor === cursor) {
        throw new Error('Invalid bootstrap pagination cursor: next_cursor did not advance');
      }
      cursor = boot.pagination.next_cursor;
    }

    const persistedCursor = finalCursor ?? serverTime;
    this.repo.setSyncCursor(SYNC_CURSOR_STREAM, persistedCursor, serverTime);

    const revokedCashiers = Array.from(revokedSet);
    if (revokedCashiers.length > 0 && this.onCashiersRevoked) {
      this.onCashiersRevoked(revokedCashiers);
    }

    return {
      mode: 'bootstrap',
      productsUpserted: totalProducts,
      cashiersSynced: totalCashiers,
      revokedCashiers,
      paymentUpdatesApplied: 0,
      nextCursor: persistedCursor,
    };
  }

  private async runIncremental(startCursor: string): Promise<CatalogueSyncResult> {
    let cursor: string = startCursor;
    let totalProducts = 0;
    let totalCashiers = 0;
    let paymentUpdatesApplied = 0;
    const revokedSet = new Set<string>();
    let serverTime = new Date().toISOString();

    while (true) {
      const changes = await this.client.getChanges(cursor, 200);
      serverTime = changes.server_time_utc;
      this.clockGuard.syncFromServerTime(serverTime);

      if (changes.tax_configurations && changes.tax_configurations.length > 0) {
        this.repo.upsertTaxConfigurations(changes.tax_configurations);
      }
      if (changes.products?.length > 0) {
        this.repo.upsertProducts(changes.products);
        totalProducts += changes.products.length;
      }
      if (changes.cashiers?.length > 0) {
        const revoked = this.repo.upsertCashiers(changes.cashiers, serverTime);
        for (const id of revoked) revokedSet.add(id);
        totalCashiers += changes.cashiers.length;
      }
      if (changes.revoked_user_ids && changes.revoked_user_ids.length > 0) {
        const newlyRevoked = this.repo.revokeCashiers(changes.revoked_user_ids, 'cloud_sync');
        for (const id of newlyRevoked) revokedSet.add(id);
        for (const id of changes.revoked_user_ids) revokedSet.add(id);
      }
      if (changes.payment_updates && changes.payment_updates.length > 0) {
        const stmt = this.db.prepare(
          `UPDATE local_payments
           SET status = ?,
               provider_ref = COALESCE(?, provider_ref),
               confirmed_at_utc = COALESCE(?, confirmed_at_utc)
           WHERE id = ?`,
        );
        this.db.exec('BEGIN IMMEDIATE');
        try {
          for (const pu of changes.payment_updates) {
            const res = stmt.run(
              pu.status,
              pu.provider_ref ?? null,
              pu.confirmed_at_utc ?? null,
              pu.payment_id,
            );
            if (Number(res.changes ?? 0) > 0) {
              paymentUpdatesApplied++;
            }
          }
          this.db.exec('COMMIT');
        } catch (err) {
          this.db.exec('ROLLBACK');
          throw err;
        }
      }
      if (changes.entitlement_snapshot && this.entitlements) {
        this.entitlements.applySnapshot(changes.entitlement_snapshot);
      }

      const nextCursor = changes.pagination?.next_cursor ?? cursor;
      this.repo.setSyncCursor(SYNC_CURSOR_STREAM, nextCursor, serverTime);

      if (!changes.pagination?.has_more || !changes.pagination?.next_cursor) {
        cursor = nextCursor;
        break;
      }
      if (changes.pagination.next_cursor === cursor) {
        throw new Error('Invalid incremental pagination cursor: next_cursor did not advance');
      }
      cursor = changes.pagination.next_cursor;
    }

    const revokedCashiers = Array.from(revokedSet);
    if (revokedCashiers.length > 0 && this.onCashiersRevoked) {
      this.onCashiersRevoked(revokedCashiers);
    }

    return {
      mode: 'incremental',
      productsUpserted: totalProducts,
      cashiersSynced: totalCashiers,
      revokedCashiers,
      paymentUpdatesApplied,
      nextCursor: cursor,
    };
  }
}
