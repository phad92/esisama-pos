<script setup lang="ts">
import { computed, ref } from 'vue';
import { RouterLink } from 'vue-router';
import { useQuery } from '@tanstack/vue-query';
import { AlertTriangle, ArrowRight, RefreshCw } from 'lucide-vue-next';
import { inventoryApi, reportingApi, salesAuditApi, syncApi } from '@/api/endpoints';
import { useAuthStore } from '@/stores/auth';
import { formatUtcTimestamp, todayUtcDateString } from '@/utils/datetime';
import { formatGhsFromDecimal, formatGhsFromMinor } from '@/utils/money';
import StatCard from '@/components/StatCard.vue';
import StatusBadge from '@/components/StatusBadge.vue';

const auth = useAuthStore();
const selectedDate = ref(todayUtcDateString());

const {
  data: summary,
  isLoading: summaryLoading,
  error: summaryError,
  refetch: refetchSummary,
} = useQuery({
  queryKey: computed(() => ['daily-report', selectedDate.value, auth.activeBranchId]),
  queryFn: () =>
    reportingApi.getDailySummary({
      date: selectedDate.value,
      branch_id: auth.activeBranchId,
    }),
});

const { data: shiftsData, isLoading: shiftsLoading } = useQuery({
  queryKey: ['recent-shifts'],
  queryFn: () => reportingApi.getRecentShifts(),
});

const { data: openAlertsData } = useQuery({
  queryKey: ['inventory-alerts', 'OPEN'],
  queryFn: () => inventoryApi.listAlerts({ status: 'OPEN' }),
  enabled: computed(() => auth.hasPermission('inventory:view')),
});

const { data: quarantineData } = useQuery({
  queryKey: ['sync-quarantine'],
  queryFn: () => syncApi.listQuarantine(),
  enabled: computed(() => auth.hasPermission('sync:manage')),
});

const { data: paymentsData } = useQuery({
  queryKey: ['payments', true],
  queryFn: () => salesAuditApi.listPayments({ override_only: true }),
  enabled: computed(() => auth.hasPermission('reports:view')),
});

const shifts = computed(() => {
  const all = shiftsData.value ?? [];
  return auth.activeBranchId ? all.filter((s) => s.branch_id === auth.activeBranchId) : all;
});

const openOversellAlerts = computed(() => (openAlertsData.value ?? []).filter((a) => a.status === 'OPEN').length);
const quarantinedOpsCount = computed(() => (quarantineData.value ?? []).filter((q) => q.status === 'QUARANTINED').length);
const unreconciledMomoCount = computed(
  () => (paymentsData.value ?? []).filter((p) => p.reconciliation_status === 'NEEDS_RECONCILIATION').length,
);
const totalActionQueue = computed(
  () => openOversellAlerts.value + quarantinedOpsCount.value + unreconciledMomoCount.value,
);

const totalTaxMinor = computed(() =>
  summary.value ? summary.value.nhil_minor + summary.value.getfund_minor + summary.value.vat_minor : 0,
);

function sumTender(method: 'CASH' | 'MOMO', status: string): number {
  const tenders = summary.value?.tenders ?? [];
  return tenders
    .filter((t) => t.method === method && t.status === status)
    .reduce((acc, t) => acc + t.amount_minor, 0);
}
</script>

<template>
  <div class="space-y-6">
    <div
      v-if="auth.onboardingStatus !== 'completed' && auth.hasPermission('settings:manage')"
      class="flex flex-wrap items-center justify-between gap-3 rounded-esisama border border-emerald-500/40 bg-emerald-500/10 p-4 text-xs"
    >
      <div>
        <p class="font-bold text-emerald-800 dark:text-emerald-200">
          Finish setting up your shop ({{ auth.onboardingStatus }})
        </p>
        <p class="text-esisama-muted">
          Complete branch, terminal pairing, team PIN, and catalogue checks before going live.
        </p>
      </div>
      <RouterLink
        to="/onboarding"
        class="inline-flex items-center gap-1.5 rounded-lg bg-esisama-emerald px-3.5 py-2 font-semibold text-white hover:bg-esisama-emerald-hover"
      >
        <span>Continue Setup Wizard</span>
        <ArrowRight class="h-3.5 w-3.5" />
      </RouterLink>
    </div>

    <div class="flex flex-wrap items-center justify-between gap-4">
      <div>
        <h1 class="text-xl font-bold tracking-tight">Dashboard & Daily Reports</h1>
        <p class="text-xs text-esisama-muted">
          Daily sales, tender mix, Ghana Act 1151 tax summary, and shift cash-ups.
        </p>
      </div>

      <div class="flex items-center gap-2">
        <label class="flex items-center gap-2 text-xs font-medium text-esisama-muted">
          <span>UTC Date:</span>
          <input
            v-model="selectedDate"
            type="date"
            class="rounded-lg border border-esisama-border bg-esisama-surface px-2.5 py-1.5 text-xs text-esisama-text focus:border-esisama-emerald focus:outline-none"
          />
        </label>
        <button
          type="button"
          class="inline-flex items-center gap-1.5 rounded-lg border border-esisama-border bg-esisama-surface px-3 py-1.5 text-xs font-semibold hover:border-esisama-emerald"
          @click="() => refetchSummary()"
        >
          <RefreshCw class="h-3.5 w-3.5" />
          <span>Refresh</span>
        </button>
      </div>
    </div>

    <div
      v-if="summaryError"
      role="alert"
      class="rounded-esisama border border-red-500/40 bg-red-500/10 p-4 text-sm text-red-700 dark:text-red-300"
    >
      Failed to load daily report: {{ (summaryError as Error).message }}
    </div>

    <div v-if="summaryLoading" class="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
      <div v-for="n in 4" :key="n" class="h-24 animate-pulse rounded-esisama bg-esisama-surface" />
    </div>

    <template v-else-if="summary">
      <!-- Top KPIs -->
      <section class="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <StatCard
          label="Gross Sales"
          :value="formatGhsFromMinor(summary.gross_sales_minor, summary.currency)"
          :subtitle="`${summary.sales_count} completed · ${summary.voids_count} voided · ${summary.returns_count} returns`"
          accent="emerald"
        >
          <template #badge>
            <StatusBadge tone="success" label="Active" />
          </template>
        </StatCard>

        <StatCard
          label="Net Taxable Sales"
          :value="formatGhsFromMinor(summary.net_minor, summary.currency)"
          :subtitle="`Discounts: ${formatGhsFromMinor(summary.discount_minor, summary.currency)}`"
        />

        <StatCard
          label="Total Act 1151 Taxes"
          :value="formatGhsFromMinor(totalTaxMinor, summary.currency)"
          subtitle="VAT 15% + NHIL 2.5% + GETFund 2.5%"
          accent="gold"
        />

        <StatCard
          label="Action Queue"
          :value="`${totalActionQueue} Open`"
          :subtitle="`${openOversellAlerts} oversell · ${quarantinedOpsCount} quarantine · ${unreconciledMomoCount} MoMo`"
          :accent="totalActionQueue > 0 ? 'danger' : 'neutral'"
        >
          <template #badge>
            <AlertTriangle v-if="totalActionQueue > 0" class="h-4 w-4 text-amber-500" />
          </template>
        </StatCard>
      </section>

      <!-- Tax Breakdown & Tender Mix -->
      <section class="grid gap-6 lg:grid-cols-2">
        <div class="rounded-esisama border border-esisama-border bg-esisama-surface p-5 shadow-sm">
          <div class="flex items-center justify-between">
            <h2 class="text-sm font-bold">Ghana Act 1151 Tax Breakdown</h2>
            <StatusBadge tone="info" label="Per-line Half-Up" />
          </div>
          <dl class="mt-4 divide-y divide-esisama-border text-sm">
            <div class="flex justify-between py-2">
              <dt class="text-esisama-muted">Net Taxable Base</dt>
              <dd class="font-semibold tabular-money">{{ formatGhsFromMinor(summary.net_minor, summary.currency) }}</dd>
            </div>
            <div class="flex justify-between py-2">
              <dt class="text-esisama-muted">NHIL (2.5%)</dt>
              <dd class="font-semibold tabular-money">{{ formatGhsFromMinor(summary.nhil_minor, summary.currency) }}</dd>
            </div>
            <div class="flex justify-between py-2">
              <dt class="text-esisama-muted">GETFund (2.5%)</dt>
              <dd class="font-semibold tabular-money">{{ formatGhsFromMinor(summary.getfund_minor, summary.currency) }}</dd>
            </div>
            <div class="flex justify-between py-2">
              <dt class="text-esisama-muted">VAT (15.0%)</dt>
              <dd class="font-semibold tabular-money">{{ formatGhsFromMinor(summary.vat_minor, summary.currency) }}</dd>
            </div>
            <div class="flex justify-between py-2">
              <dt class="text-esisama-muted">Net Collected (After Returns)</dt>
              <dd class="font-semibold tabular-money">{{ formatGhsFromMinor(summary.net_collected_minor, summary.currency) }}</dd>
            </div>
          </dl>
        </div>

        <div class="rounded-esisama border border-esisama-border bg-esisama-surface p-5 shadow-sm">
          <div class="flex items-center justify-between">
            <h2 class="text-sm font-bold">Tender Breakdown (Cash vs MoMo)</h2>
            <StatusBadge tone="neutral" :label="summary.date" />
          </div>
          <dl class="mt-4 divide-y divide-esisama-border text-sm">
            <div class="flex justify-between py-2">
              <dt class="text-esisama-muted">Cash Confirmed</dt>
              <dd class="font-semibold text-esisama-emerald tabular-money">
                {{ formatGhsFromMinor(sumTender('CASH', 'confirmed'), summary.currency) }}
              </dd>
            </div>
            <div class="flex justify-between py-2">
              <dt class="text-esisama-muted">Mobile Money Confirmed</dt>
              <dd class="font-semibold text-esisama-emerald tabular-money">
                {{ formatGhsFromMinor(sumTender('MOMO', 'confirmed'), summary.currency) }}
              </dd>
            </div>
            <div class="flex justify-between py-2">
              <dt class="text-esisama-muted">MoMo Pending</dt>
              <dd class="font-semibold text-amber-600 tabular-money">
                {{ formatGhsFromMinor(sumTender('MOMO', 'pending'), summary.currency) }}
              </dd>
            </div>
            <div class="flex justify-between py-2">
              <dt class="text-esisama-muted">MoMo Timed Out (Needs Check)</dt>
              <dd class="font-semibold text-amber-600 tabular-money">
                {{ formatGhsFromMinor(sumTender('MOMO', 'timed_out'), summary.currency) }}
              </dd>
            </div>
            <div class="flex justify-between py-2">
              <dt class="text-esisama-muted">MoMo Reversed / Failed</dt>
              <dd class="font-semibold text-esisama-danger tabular-money">
                {{ formatGhsFromMinor(sumTender('MOMO', 'reversed') + sumTender('MOMO', 'failed'), summary.currency) }}
              </dd>
            </div>
          </dl>
        </div>
      </section>

      <!-- Recent Shift Cash-Ups -->
      <section class="rounded-esisama border border-esisama-border bg-esisama-surface shadow-sm">
        <div class="flex items-center justify-between border-b border-esisama-border px-5 py-3.5">
          <h2 class="text-sm font-bold">Recent Shift Cash-Ups</h2>
          <RouterLink
            to="/sales"
            class="text-xs font-semibold text-esisama-emerald hover:underline"
          >
            Inspect Sales & MoMo Overrides →
          </RouterLink>
        </div>

        <div class="overflow-x-auto">
          <table class="min-w-full divide-y divide-esisama-border text-left text-xs">
            <thead class="bg-esisama-surface-alt text-esisama-muted">
              <tr>
                <th class="px-4 py-2.5 font-semibold">Terminal</th>
                <th class="px-4 py-2.5 font-semibold">Cashier</th>
                <th class="px-4 py-2.5 font-semibold">Status</th>
                <th class="px-4 py-2.5 text-right font-semibold">Opening Float</th>
                <th class="px-4 py-2.5 text-right font-semibold">Paid Out</th>
                <th class="px-4 py-2.5 text-right font-semibold">Expected Cash</th>
                <th class="px-4 py-2.5 text-right font-semibold">Closing / Variance</th>
                <th class="px-4 py-2.5 font-semibold">Opened (UTC)</th>
              </tr>
            </thead>
            <tbody class="divide-y divide-esisama-border">
              <tr v-if="shiftsLoading">
                <td colspan="8" class="px-4 py-6 text-center text-esisama-muted">Loading shift cash-ups...</td>
              </tr>
              <tr v-else-if="shifts.length === 0">
                <td colspan="8" class="px-4 py-6 text-center text-esisama-muted">No recent shifts recorded.</td>
              </tr>
              <tr v-for="shift in shifts" :key="shift.id" class="hover:bg-esisama-surface-alt/60">
                <td class="px-4 py-2.5 font-mono font-semibold">
                  {{ shift.branch_code ?? shift.branch_id.slice(0, 6) }}-{{ shift.terminal_code ?? shift.terminal_id.slice(0, 4) }}
                </td>
                <td class="px-4 py-2.5">{{ shift.cashier_name ?? shift.cashier_id.slice(0, 8) }}</td>
                <td class="px-4 py-2.5">
                  <StatusBadge :tone="shift.status === 'OPEN' ? 'info' : 'success'" :label="shift.status" />
                </td>
                <td class="px-4 py-2.5 text-right tabular-money">{{ formatGhsFromDecimal(shift.opening_float) }}</td>
                <td class="px-4 py-2.5 text-right tabular-money">{{ formatGhsFromDecimal(shift.cash_paid_out) }}</td>
                <td class="px-4 py-2.5 text-right tabular-money">
                  {{ shift.expected_cash !== null ? formatGhsFromDecimal(shift.expected_cash) : '—' }}
                </td>
                <td class="px-4 py-2.5 text-right tabular-money">
                  <template v-if="shift.closing_cash !== null">
                    {{ formatGhsFromDecimal(shift.closing_cash) }}
                    <span
                      class="ml-1 text-[11px]"
                      :class="Number(shift.variance ?? '0') === 0 ? 'text-esisama-emerald' : 'text-esisama-danger'"
                    >
                      ({{ formatGhsFromDecimal(shift.variance ?? '0.00') }})
                    </span>
                  </template>
                  <span v-else class="text-esisama-muted">Active</span>
                </td>
                <td class="px-4 py-2.5 text-esisama-muted">{{ formatUtcTimestamp(shift.opened_at_utc) }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>
    </template>
  </div>
</template>
