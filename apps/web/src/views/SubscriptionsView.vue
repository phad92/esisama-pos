<script setup lang="ts">
import { computed, reactive, ref } from 'vue';
import { useMutation, useQuery, useQueryClient } from '@tanstack/vue-query';
import type { EntitlementSnapshotEnvelope } from '@esisama/contracts';
import { CheckCircle2, Copy, Key, ShieldCheck } from 'lucide-vue-next';
import { orgStaffApi, subscriptionsApi } from '@/api/endpoints';
import { ApiClientError } from '@/api/errors';
import { useUiStore } from '@/stores/ui';
import type { RecordSubscriptionMomoPaymentRequest } from '@/types/api';
import { formatUtcTimestamp } from '@/utils/datetime';
import { formatGhsFromDecimal } from '@/utils/money';
import StatusBadge from '@/components/StatusBadge.vue';

const ui = useUiStore();
const queryClient = useQueryClient();

const selectedTerminalId = ref('');
const selectedPlanId = ref('');
const issuedSnapshot = ref<EntitlementSnapshotEnvelope | null>(null);

const paymentForm = reactive<{
  provider: RecordSubscriptionMomoPaymentRequest['provider'];
  provider_ref: string;
  amount: string;
  period_days: number;
  notes: string;
}>({
  provider: 'hubtel',
  provider_ref: '',
  amount: '550.00',
  period_days: 30,
  notes: '',
});

const { data: subState, isLoading: subLoading } = useQuery({
  queryKey: ['subscription-current'],
  queryFn: () => subscriptionsApi.getCurrent(),
});

const { data: plansData } = useQuery({
  queryKey: ['subscription-plans'],
  queryFn: () => subscriptionsApi.listPlans(),
});

const { data: subPaymentsData } = useQuery({
  queryKey: ['subscription-payments'],
  queryFn: () => subscriptionsApi.listMomoPayments(),
});

const { data: terminalsData } = useQuery({
  queryKey: ['terminals'],
  queryFn: () => orgStaffApi.listTerminals(),
});

const plans = computed(() => plansData.value ?? []);
const subPayments = computed(() => subPaymentsData.value ?? []);
const terminals = computed(() => terminalsData.value ?? []);

const recordPaymentMutation = useMutation({
  mutationFn: () =>
    subscriptionsApi.recordMomoPayment({
      provider: paymentForm.provider,
      provider_ref: paymentForm.provider_ref.trim(),
      amount: paymentForm.amount.trim(),
      period_days: Number(paymentForm.period_days),
      notes: paymentForm.notes.trim() || undefined,
    }),
  onSuccess: async () => {
    paymentForm.provider_ref = '';
    paymentForm.notes = '';
    await queryClient.invalidateQueries({ queryKey: ['subscription-payments'] });
    ui.pushToast({
      level: 'info',
      title: 'Prepaid MoMo payment recorded',
      message: 'Reconcile payment below to extend subscription period.',
    });
  },
  onError: (err) => {
    ui.pushToast({
      level: 'error',
      title: 'Payment recording failed',
      message: err instanceof ApiClientError ? err.message : 'Unable to record MoMo payment.',
    });
  },
});

const reconcileExtendMutation = useMutation({
  mutationFn: (paymentId: string) =>
    subscriptionsApi.reconcileAndExtend(paymentId, 'Verified via MoMo settlement statement'),
  onSuccess: async () => {
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: ['subscription-current'] }),
      queryClient.invalidateQueries({ queryKey: ['subscription-payments'] }),
    ]);
    ui.pushToast({
      level: 'success',
      title: 'Payment reconciled & period extended',
      message: 'Issue a fresh Ed25519 entitlement snapshot for terminals.',
    });
  },
});

const issueSnapshotMutation = useMutation({
  mutationFn: () => {
    const targetTerminal = selectedTerminalId.value || terminals.value[0]?.id;
    if (!targetTerminal) throw new Error('Select a terminal first');
    return subscriptionsApi.issueEntitlementSnapshot(targetTerminal);
  },
  onSuccess: (snapshot) => {
    issuedSnapshot.value = snapshot;
    ui.pushToast({
      level: 'success',
      title: 'Signed Ed25519 snapshot issued',
      message: `Sequence #${snapshot.payload.monotonic_seq} valid for 7-day offline grace.`,
    });
  },
});

async function copySnapshotJson(): Promise<void> {
  if (!issuedSnapshot.value) return;
  await navigator.clipboard?.writeText(JSON.stringify(issuedSnapshot.value, null, 2));
  ui.pushToast({ level: 'info', title: 'Signed entitlement JSON copied' });
}

function selectPlan(planId: string, priceAmount: string): void {
  selectedPlanId.value = planId;
  paymentForm.amount = priceAmount;
}
</script>

<template>
  <div class="space-y-8">
    <div>
      <h1 class="text-xl font-bold tracking-tight">Manual Prepaid Subscription & Ed25519 Entitlements</h1>
      <p class="text-xs text-esisama-muted">
        Select plans, record and reconcile Mobile Money prepaid renewals, extend active periods, and inspect signed 7-day offline entitlement snapshots.
      </p>
    </div>

    <div v-if="subLoading" class="h-32 animate-pulse rounded-esisama bg-esisama-surface" />

    <template v-else-if="subState">
      <!-- Active Subscription & Limits -->
      <section class="grid gap-6 lg:grid-cols-3">
        <div class="rounded-esisama border border-esisama-border bg-esisama-surface p-5 shadow-sm lg:col-span-2">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <div>
              <p class="text-xs uppercase tracking-wider text-esisama-muted">Active Plan ({{ subState.plan_code }})</p>
              <h2 class="text-lg font-bold">{{ subState.plan_name }}</h2>
            </div>
            <StatusBadge
              :tone="subState.status === 'active' || subState.status === 'trialing' ? 'success' : 'warning'"
              :label="subState.status.toUpperCase()"
            />
          </div>

          <div class="mt-4 grid gap-3 text-xs sm:grid-cols-3">
            <div class="rounded-lg border border-esisama-border bg-esisama-surface-alt p-3">
              <p class="text-esisama-muted">Max Branches</p>
              <p class="mt-1 text-base font-bold tabular-money">{{ subState.limits.max_branches }}</p>
            </div>
            <div class="rounded-lg border border-esisama-border bg-esisama-surface-alt p-3">
              <p class="text-esisama-muted">Max Terminals</p>
              <p class="mt-1 text-base font-bold tabular-money">{{ subState.limits.max_terminals }}</p>
            </div>
            <div class="rounded-lg border border-esisama-border bg-esisama-surface-alt p-3">
              <p class="text-esisama-muted">Max Users</p>
              <p class="mt-1 text-base font-bold tabular-money">{{ subState.limits.max_users }}</p>
            </div>
          </div>

          <div class="mt-4 flex flex-wrap gap-6 text-xs text-esisama-muted">
            <p>Paid Period Ends: <strong class="text-esisama-text">{{ formatUtcTimestamp(subState.current_period_end_utc) }}</strong></p>
            <p>Offline Grace Until: <strong class="text-esisama-text">{{ formatUtcTimestamp(subState.grace_until_utc) }}</strong></p>
          </div>
        </div>

        <!-- Available Plans -->
        <div class="rounded-esisama border border-esisama-border bg-esisama-surface p-5 shadow-sm">
          <h2 class="text-sm font-bold">Select Plan for Renewal</h2>
          <div class="mt-3 space-y-2.5">
            <button
              v-for="p in plans"
              :key="p.id"
              type="button"
              class="w-full rounded-lg border p-3 text-left text-xs transition-colors"
              :class="
                (selectedPlanId ? selectedPlanId === p.id : subState.plan_code === p.code)
                  ? 'border-esisama-emerald bg-emerald-500/10'
                  : 'border-esisama-border bg-esisama-surface-alt hover:border-esisama-emerald'
              "
              @click="selectPlan(p.id, p.price_amount)"
            >
              <div class="flex items-center justify-between">
                <span class="font-bold">{{ p.name }}</span>
                <span class="font-bold text-esisama-emerald tabular-money">{{ formatGhsFromDecimal(p.price_amount) }}</span>
              </div>
              <p class="mt-1 text-[11px] text-esisama-muted">
                {{ p.limits.max_branches }} branches · {{ p.limits.max_terminals }} terminals · {{ p.limits.max_users }} users
              </p>
            </button>
          </div>
        </div>
      </section>

      <!-- Record Manual Prepaid MoMo Payment + History -->
      <section class="grid gap-6 lg:grid-cols-2">
        <div class="rounded-esisama border border-esisama-border bg-esisama-surface p-5 shadow-sm">
          <h2 class="text-sm font-bold">Record Manual MoMo Subscription Payment</h2>
          <p class="mt-0.5 text-[11px] text-esisama-muted">
            Subscription period extends only after server-side reconciliation (never on unverified frontend entry).
          </p>

          <form class="mt-4 space-y-3 text-xs" @submit.prevent="recordPaymentMutation.mutate()">
            <div class="grid grid-cols-2 gap-3">
              <div>
                <label class="block font-semibold">MoMo Provider</label>
                <select
                  v-model="paymentForm.provider"
                  class="mt-1 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2"
                >
                  <option value="hubtel">Hubtel MoMo</option>
                  <option value="paystack">Paystack MoMo</option>
                  <option value="mtn_momo">MTN MoMo</option>
                  <option value="telecel_cash">Telecel Cash</option>
                  <option value="simulator">Local Simulator</option>
                </select>
              </div>
              <div>
                <label class="block font-semibold">Provider Reference</label>
                <input
                  v-model="paymentForm.provider_ref"
                  type="text"
                  required
                  placeholder="MOMO-TXN-..."
                  class="mt-1 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2 font-mono"
                />
              </div>
            </div>

            <div class="grid grid-cols-2 gap-3">
              <div>
                <label class="block font-semibold">Amount (GHS)</label>
                <input
                  v-model="paymentForm.amount"
                  type="text"
                  pattern="^\d+(\.\d{1,2})?$"
                  required
                  class="mt-1 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2 tabular-money"
                />
              </div>
              <div>
                <label class="block font-semibold">Prepaid Extension (Days)</label>
                <input
                  v-model.number="paymentForm.period_days"
                  type="number"
                  min="1"
                  max="365"
                  required
                  class="mt-1 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2 tabular-money"
                />
              </div>
            </div>

            <div>
              <label class="block font-semibold">Reconciliation Notes</label>
              <input
                v-model="paymentForm.notes"
                type="text"
                placeholder="Merchant settlement ref / payer phone..."
                class="mt-1 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2"
              />
            </div>

            <button
              type="submit"
              :disabled="recordPaymentMutation.isPending.value"
              class="rounded-lg bg-esisama-emerald px-4 py-2 font-semibold text-white hover:bg-esisama-emerald-hover"
            >
              Record Payment for Reconciliation
            </button>
          </form>
        </div>

        <div class="rounded-esisama border border-esisama-border bg-esisama-surface p-5 shadow-sm">
          <h2 class="text-sm font-bold">Prepaid Payment Reconciliation Queue</h2>
          <div class="mt-3 space-y-2.5">
            <div
              v-for="pay in subPayments"
              :key="pay.id"
              class="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-esisama-border bg-esisama-surface-alt p-3 text-xs"
            >
              <div>
                <div class="flex items-center gap-2">
                  <span class="font-mono font-bold">{{ pay.provider_ref }}</span>
                  <StatusBadge
                    :tone="pay.status === 'RECONCILED' ? 'success' : 'warning'"
                    :label="pay.status"
                  />
                </div>
                <p class="mt-1 tabular-money">
                  {{ formatGhsFromDecimal(pay.amount) }} · +{{ pay.period_days }} days ({{ pay.provider }})
                </p>
                <p class="text-[11px] text-esisama-muted">{{ formatUtcTimestamp(pay.created_at_utc) }}</p>
              </div>

              <button
                v-if="pay.status === 'PENDING_RECONCILIATION'"
                type="button"
                class="inline-flex items-center gap-1 rounded-lg bg-esisama-emerald px-3 py-1.5 font-semibold text-white"
                @click="reconcileExtendMutation.mutate(pay.id)"
              >
                <CheckCircle2 class="h-3.5 w-3.5" />
                <span>Reconcile & Extend</span>
              </button>
            </div>
          </div>
        </div>
      </section>

      <!-- Signed Ed25519 Entitlement Snapshot Issuer & Inspector -->
      <section class="rounded-esisama border border-esisama-border bg-esisama-surface p-5 shadow-sm">
        <div class="flex flex-wrap items-center justify-between gap-4">
          <div class="flex items-center gap-2">
            <ShieldCheck class="h-5 w-5 text-esisama-emerald" />
            <div>
              <h2 class="text-sm font-bold">Signed Ed25519 Entitlement Snapshot Inspector</h2>
              <p class="text-[11px] text-esisama-muted">
                Terminals enforce monotonic sequence & 7-day offline grace via Ed25519 signature verification (ADR-007).
              </p>
            </div>
          </div>

          <div class="flex flex-wrap items-center gap-2">
            <select
              v-model="selectedTerminalId"
              aria-label="Select Terminal for Entitlement Snapshot"
              class="rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-1.5 text-xs"
            >
              <option value="" disabled>Select terminal...</option>
              <option v-for="t in terminals" :key="t.id" :value="t.id">
                {{ t.branch_code ?? 'BR' }}-{{ t.code }} ({{ t.device_name ?? t.register_id.slice(0, 6) }})
              </option>
            </select>
            <button
              type="button"
              :disabled="issueSnapshotMutation.isPending.value"
              class="inline-flex items-center gap-1.5 rounded-lg bg-esisama-emerald px-3.5 py-1.5 text-xs font-semibold text-white"
              @click="issueSnapshotMutation.mutate()"
            >
              <Key class="h-3.5 w-3.5" />
              <span>Issue & Inspect Snapshot</span>
            </button>
          </div>
        </div>

        <div v-if="issuedSnapshot" class="mt-4 space-y-3 text-xs">
          <div class="grid gap-3 sm:grid-cols-4">
            <div class="rounded-lg border border-esisama-border bg-esisama-surface-alt p-2.5">
              <p class="text-esisama-muted">Key ID</p>
              <p class="mt-0.5 font-mono font-semibold">{{ issuedSnapshot.key_id }}</p>
            </div>
            <div class="rounded-lg border border-esisama-border bg-esisama-surface-alt p-2.5">
              <p class="text-esisama-muted">Monotonic Seq</p>
              <p class="mt-0.5 font-mono font-bold text-esisama-emerald">#{{ issuedSnapshot.payload.monotonic_seq }}</p>
            </div>
            <div class="rounded-lg border border-esisama-border bg-esisama-surface-alt p-2.5">
              <p class="text-esisama-muted">Grace Expires (UTC)</p>
              <p class="mt-0.5 font-semibold">{{ formatUtcTimestamp(issuedSnapshot.payload.grace_expires_at_utc) }}</p>
            </div>
            <div class="rounded-lg border border-esisama-border bg-esisama-surface-alt p-2.5">
              <p class="text-esisama-muted">Revoked Users</p>
              <p class="mt-0.5 font-mono font-semibold">{{ issuedSnapshot.payload.revoked_user_ids.length }}</p>
            </div>
          </div>

          <div class="relative">
            <button
              type="button"
              class="absolute right-2 top-2 inline-flex items-center gap-1 rounded border border-esisama-border bg-esisama-surface px-2 py-1 text-[11px] font-semibold"
              @click="copySnapshotJson"
            >
              <Copy class="h-3 w-3" />
              <span>Copy JSON</span>
            </button>
            <pre class="overflow-x-auto rounded-lg border border-esisama-border bg-esisama-surface-alt p-3 font-mono text-[11px]">{{ JSON.stringify(issuedSnapshot, null, 2) }}</pre>
          </div>
        </div>
      </section>
    </template>
  </div>
</template>
