<script setup lang="ts">
import { computed, ref } from 'vue';
import { useMutation, useQuery, useQueryClient } from '@tanstack/vue-query';
import { Eye, RefreshCw, RotateCcw, ShieldAlert, XCircle } from 'lucide-vue-next';
import { salesAuditApi } from '@/api/endpoints';
import { ApiClientError } from '@/api/errors';
import { useAuthStore } from '@/stores/auth';
import { useUiStore } from '@/stores/ui';
import type { PaymentRecordDto, SaleDetailDto, SaleSummaryDto } from '@/types/api';
import { formatUtcTimestamp } from '@/utils/datetime';
import { formatGhsFromMinor } from '@/utils/money';
import { redactSensitiveFields } from '@/utils/redact';
import BaseModal from '@/components/BaseModal.vue';
import StatusBadge from '@/components/StatusBadge.vue';

const auth = useAuthStore();
const ui = useUiStore();
const queryClient = useQueryClient();

const activeTab = ref<'sales' | 'momo' | 'audit'>('sales');
const searchReceipt = ref('');
const overrideOnly = ref(false);
const selectedSaleId = ref<string | null>(null);
const voidTarget = ref<SaleSummaryDto | null>(null);
const voidReason = ref('');
const returnTarget = ref<SaleDetailDto | null>(null);
const returnReason = ref('');

const { data: salesData, isLoading: salesLoading } = useQuery({
  queryKey: ['sales'],
  queryFn: () => salesAuditApi.listSales({ limit: 100 }),
});

const { data: selectedSaleDetail, isLoading: detailLoading } = useQuery({
  queryKey: computed(() => ['sale-detail', selectedSaleId.value]),
  queryFn: () => salesAuditApi.getSaleDetail(selectedSaleId.value ?? ''),
  enabled: computed(() => selectedSaleId.value !== null),
});

const { data: paymentsData, isLoading: paymentsLoading } = useQuery({
  queryKey: computed(() => ['payments', overrideOnly.value]),
  queryFn: () => salesAuditApi.listPayments({ override_only: overrideOnly.value }),
});

const { data: auditData, isLoading: auditLoading } = useQuery({
  queryKey: ['audit-events'],
  queryFn: () => salesAuditApi.listAuditEvents({}),
  enabled: computed(() => auth.hasPermission('audit:view')),
});

const sales = computed(() => {
  const all = salesData.value ?? [];
  const q = searchReceipt.value.trim().toLowerCase();
  return all.filter((s) => {
    if (auth.activeBranchId && s.branch_id && s.branch_id !== auth.activeBranchId) return false;
    if (q && !s.receipt_number.toLowerCase().includes(q)) return false;
    return true;
  });
});

const payments = computed(() => paymentsData.value ?? []);
const auditEvents = computed(() => auditData.value ?? []);

const voidMutation = useMutation({
  mutationFn: () => {
    if (!voidTarget.value) throw new Error('No sale selected');
    return salesAuditApi.voidSale(voidTarget.value.id, { reason: voidReason.value.trim() });
  },
  onSuccess: async () => {
    voidTarget.value = null;
    voidReason.value = '';
    selectedSaleId.value = null;
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: ['sales'] }),
      queryClient.invalidateQueries({ queryKey: ['audit-events'] }),
    ]);
    ui.pushToast({ level: 'warning', title: 'Sale voided', message: 'Immutable void record & audit event persisted.' });
  },
  onError: (err) => {
    ui.pushToast({
      level: 'error',
      title: 'Void failed',
      message: err instanceof ApiClientError ? err.message : 'Unable to void sale.',
    });
  },
});

const returnMutation = useMutation({
  mutationFn: () => {
    if (!returnTarget.value) throw new Error('No sale selected');
    const firstItem = returnTarget.value.items[0];
    if (!firstItem) throw new Error('Sale has no items');
    return salesAuditApi.createReturn(returnTarget.value.id, {
      reason: returnReason.value.trim(),
      refund_method: 'CASH',
      items: [{ sale_item_id: firstItem.id, quantity: 1, restock: true }],
    });
  },
  onSuccess: async (res) => {
    returnTarget.value = null;
    returnReason.value = '';
    selectedSaleId.value = null;
    await queryClient.invalidateQueries({ queryKey: ['sales'] });
    ui.pushToast({
      level: 'success',
      title: `Credit Note ${res.credit_note_number}`,
      message: `Refund ${formatGhsFromMinor(res.total_refund_minor)} recorded.`,
    });
  },
});

const pollPaymentMutation = useMutation({
  mutationFn: (paymentId: string) => salesAuditApi.pollPaymentStatus(paymentId),
  onSuccess: async () => {
    await queryClient.invalidateQueries({ queryKey: ['payments'] });
    ui.pushToast({ level: 'info', title: 'Provider status checked' });
  },
});

const reconcileMutation = useMutation({
  mutationFn: (payment: PaymentRecordDto) =>
    salesAuditApi.reconcilePayment(payment.id, {
      status: 'RECONCILED',
      notes: 'Verified against MoMo provider settlement statement',
    }),
  onSuccess: async () => {
    await queryClient.invalidateQueries({ queryKey: ['payments'] });
    ui.pushToast({ level: 'success', title: 'MoMo payment reconciled' });
  },
});

function paymentTone(status: PaymentRecordDto['status']) {
  if (status === 'confirmed') return 'success';
  if (status === 'pending' || status === 'timed_out') return 'warning';
  return 'danger';
}
</script>

<template>
  <div class="space-y-6">
    <div>
      <h1 class="text-xl font-bold tracking-tight">Sales, MoMo Reconciliation & Audit Trail</h1>
      <p class="text-xs text-esisama-muted">
        Inspect immutable receipts, process voids/returns, reconcile MoMo supervisor overrides, and audit privileged actions.
      </p>
    </div>

    <div class="flex flex-wrap gap-2 border-b border-esisama-border pb-2">
      <button
        type="button"
        class="rounded-lg px-3 py-1.5 text-xs font-semibold"
        :class="activeTab === 'sales' ? 'bg-esisama-emerald text-white' : 'text-esisama-muted hover:bg-esisama-surface'"
        @click="activeTab = 'sales'"
      >
        Sales & Receipts
      </button>
      <button
        type="button"
        class="rounded-lg px-3 py-1.5 text-xs font-semibold"
        :class="activeTab === 'momo' ? 'bg-esisama-emerald text-white' : 'text-esisama-muted hover:bg-esisama-surface'"
        @click="activeTab = 'momo'"
      >
        MoMo Reconciliation & Overrides
      </button>
      <button
        type="button"
        class="rounded-lg px-3 py-1.5 text-xs font-semibold"
        :class="activeTab === 'audit' ? 'bg-esisama-emerald text-white' : 'text-esisama-muted hover:bg-esisama-surface'"
        @click="activeTab = 'audit'"
      >
        Audit Log
      </button>
    </div>

    <!-- Sales Tab -->
    <section v-if="activeTab === 'sales'" class="space-y-4">
      <input
        v-model="searchReceipt"
        type="search"
        placeholder="Filter by receipt number (e.g. ACC01-T01-...)"
        class="w-full max-w-sm rounded-lg border border-esisama-border bg-esisama-surface px-3 py-2 text-xs focus:border-esisama-emerald focus:outline-none"
      />

      <div class="overflow-x-auto rounded-esisama border border-esisama-border bg-esisama-surface shadow-sm">
        <table class="min-w-full divide-y divide-esisama-border text-left text-xs">
          <thead class="bg-esisama-surface-alt text-esisama-muted">
            <tr>
              <th class="px-4 py-2.5 font-semibold">Receipt #</th>
              <th class="px-4 py-2.5 font-semibold">Cashier</th>
              <th class="px-4 py-2.5 font-semibold">Status</th>
              <th class="px-4 py-2.5 font-semibold">Tax (Act 1151)</th>
              <th class="px-4 py-2.5 text-right font-semibold">Total</th>
              <th class="px-4 py-2.5 font-semibold">Completed (UTC)</th>
              <th class="px-4 py-2.5 text-right font-semibold">Inspect</th>
            </tr>
          </thead>
          <tbody class="divide-y divide-esisama-border">
            <tr v-if="salesLoading">
              <td colspan="7" class="px-4 py-6 text-center text-esisama-muted">Loading sales...</td>
            </tr>
            <tr v-for="sale in sales" :key="sale.id">
              <td class="px-4 py-2.5">
                <p class="font-mono font-bold">{{ sale.receipt_number }}</p>
                <span v-if="sale.oversell_warning" class="text-[10px] font-semibold text-esisama-danger">
                  Oversell Flagged
                </span>
              </td>
              <td class="px-4 py-2.5">{{ sale.cashier_name ?? 'Cashier' }}</td>
              <td class="px-4 py-2.5">
                <StatusBadge :tone="sale.status === 'COMPLETED' ? 'success' : 'warning'" :label="sale.status" />
              </td>
              <td class="px-4 py-2.5 tabular-money text-esisama-muted">
                {{ formatGhsFromMinor(sale.nhil_minor + sale.getfund_minor + sale.vat_minor) }}
              </td>
              <td class="px-4 py-2.5 text-right font-semibold tabular-money">
                {{ formatGhsFromMinor(sale.total_minor) }}
              </td>
              <td class="px-4 py-2.5 text-esisama-muted">{{ formatUtcTimestamp(sale.completed_at_utc) }}</td>
              <td class="px-4 py-2.5 text-right">
                <button
                  type="button"
                  class="inline-flex items-center gap-1 rounded border border-esisama-border px-2.5 py-1 text-[11px] font-semibold hover:border-esisama-emerald"
                  @click="selectedSaleId = sale.id"
                >
                  <Eye class="h-3 w-3" />
                  <span>Receipt</span>
                </button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <!-- MoMo Reconciliation Tab -->
    <section v-else-if="activeTab === 'momo'" class="space-y-4">
      <label class="inline-flex items-center gap-2 text-xs font-medium">
        <input v-model="overrideOnly" type="checkbox" class="rounded" />
        <span>Show Supervisor Overrides & Unreconciled Only</span>
      </label>

      <div class="space-y-3">
        <div v-if="paymentsLoading" class="text-xs text-esisama-muted">Loading payments...</div>
        <div
          v-for="p in payments"
          :key="p.id"
          class="rounded-esisama border border-esisama-border bg-esisama-surface p-4 shadow-sm"
        >
          <div class="flex flex-wrap items-start justify-between gap-4">
            <div class="space-y-1 text-xs">
              <div class="flex flex-wrap items-center gap-2">
                <span class="font-mono font-bold">{{ p.receipt_number ?? p.sale_id?.slice(0, 8) ?? p.id.slice(0, 8) }}</span>
                <StatusBadge tone="info" :label="`${p.method}${p.provider ? ` (${p.provider})` : ''}`" />
                <StatusBadge :tone="paymentTone(p.status)" :label="p.status.toUpperCase()" />
                <StatusBadge
                  v-if="p.goods_released_override"
                  tone="danger"
                  label="SUPERVISOR OVERRIDE"
                />
              </div>
              <p class="tabular-money text-sm font-bold">{{ formatGhsFromMinor(p.amount_minor) }}</p>
              <p class="text-esisama-muted">
                Provider Ref: <code class="font-mono">{{ p.provider_ref ?? '—' }}</code>
                · Phone: <code class="font-mono">{{ p.phone_masked ?? '—' }}</code>
              </p>
              <div
                v-if="p.goods_released_override"
                class="mt-2 flex items-start gap-2 rounded-lg border border-amber-500/40 bg-amber-500/10 p-2.5 text-amber-800 dark:text-amber-200"
              >
                <ShieldAlert class="mt-0.5 h-4 w-4 shrink-0" />
                <div>
                  <p class="font-semibold">Override by {{ p.override_by_name ?? p.override_by }}</p>
                  <p>{{ p.override_reason }}</p>
                </div>
              </div>
            </div>

            <div class="flex flex-wrap items-center gap-2">
              <button
                v-if="p.method === 'MOMO' && (p.status === 'pending' || p.status === 'timed_out')"
                type="button"
                class="inline-flex items-center gap-1 rounded-lg border border-esisama-border px-3 py-1.5 text-xs font-semibold hover:border-esisama-emerald"
                @click="pollPaymentMutation.mutate(p.id)"
              >
                <RefreshCw class="h-3.5 w-3.5" />
                <span>Verify Status</span>
              </button>
              <button
                v-if="p.reconciliation_status === 'NEEDS_RECONCILIATION'"
                type="button"
                class="rounded-lg bg-esisama-emerald px-3 py-1.5 text-xs font-semibold text-white"
                @click="reconcileMutation.mutate(p)"
              >
                Mark Reconciled
              </button>
            </div>
          </div>
        </div>
      </div>
    </section>

    <!-- Audit Log Tab -->
    <section v-else class="overflow-x-auto rounded-esisama border border-esisama-border bg-esisama-surface shadow-sm">
      <table class="min-w-full divide-y divide-esisama-border text-left text-xs">
        <thead class="bg-esisama-surface-alt text-esisama-muted">
          <tr>
            <th class="px-4 py-2.5 font-semibold">Occurred (UTC)</th>
            <th class="px-4 py-2.5 font-semibold">Actor</th>
            <th class="px-4 py-2.5 font-semibold">Action</th>
            <th class="px-4 py-2.5 font-semibold">Entity</th>
            <th class="px-4 py-2.5 font-semibold">Metadata</th>
          </tr>
        </thead>
        <tbody class="divide-y divide-esisama-border">
          <tr v-if="auditLoading">
            <td colspan="5" class="px-4 py-6 text-center text-esisama-muted">Loading audit trail...</td>
          </tr>
          <tr v-for="ev in auditEvents" :key="ev.id" class="align-top">
            <td class="px-4 py-2.5 text-esisama-muted">{{ formatUtcTimestamp(ev.occurred_at_utc) }}</td>
            <td class="px-4 py-2.5 font-medium">{{ ev.actor_name ?? ev.actor_user_id ?? 'System' }}</td>
            <td class="px-4 py-2.5 font-mono font-semibold">{{ ev.action }}</td>
            <td class="px-4 py-2.5 font-mono text-[11px]">{{ ev.entity_type }}:{{ ev.entity_id?.slice(0, 8) }}</td>
            <td class="px-4 py-2.5 font-mono text-[11px] text-esisama-muted">
              {{ JSON.stringify(redactSensitiveFields(ev.metadata_json)) }}
            </td>
          </tr>
        </tbody>
      </table>
    </section>

    <!-- Receipt Detail Modal -->
    <BaseModal
      :open="selectedSaleId !== null"
      :title="selectedSaleDetail ? `Receipt ${selectedSaleDetail.receipt_number}` : 'Receipt Detail'"
      max-width-class="max-w-2xl"
      @close="selectedSaleId = null"
    >
      <div v-if="detailLoading" class="py-6 text-center text-xs text-esisama-muted">Loading receipt detail...</div>
      <div v-else-if="selectedSaleDetail" class="space-y-4 text-xs">
        <div class="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-esisama-surface-alt p-3">
          <div>
            <p class="font-semibold">Seq #{{ selectedSaleDetail.terminal_seq }}</p>
            <p class="text-esisama-muted">{{ formatUtcTimestamp(selectedSaleDetail.completed_at_utc) }}</p>
          </div>
          <div class="flex items-center gap-2">
            <StatusBadge :tone="selectedSaleDetail.status === 'COMPLETED' ? 'success' : 'warning'" :label="selectedSaleDetail.status" />
            <StatusBadge v-if="selectedSaleDetail.is_simulation" tone="neutral" label="SIMULATION / NON-FISCAL" />
          </div>
        </div>

        <table class="min-w-full divide-y divide-esisama-border text-left">
          <thead class="text-esisama-muted">
            <tr>
              <th class="py-1.5">Item</th>
              <th class="py-1.5 text-right">Qty</th>
              <th class="py-1.5 text-right">Unit Price</th>
              <th class="py-1.5 text-right">Total</th>
            </tr>
          </thead>
          <tbody class="divide-y divide-esisama-border">
            <tr v-for="item in selectedSaleDetail.items" :key="item.id">
              <td class="py-2">
                <p class="font-semibold">{{ item.name }}</p>
                <p class="font-mono text-[10px] text-esisama-muted">{{ item.sku }}</p>
              </td>
              <td class="py-2 text-right tabular-money">{{ item.quantity }}</td>
              <td class="py-2 text-right tabular-money text-esisama-muted">
                {{ formatGhsFromMinor(item.unit_price_minor) }}
              </td>
              <td class="py-2 text-right font-semibold tabular-money">{{ formatGhsFromMinor(item.line_total_minor) }}</td>
            </tr>
          </tbody>
        </table>

        <div class="rounded-lg border border-esisama-border p-3 tabular-money">
          <p class="font-semibold">
            Net {{ formatGhsFromMinor(selectedSaleDetail.net_minor) }} · NHIL
            {{ formatGhsFromMinor(selectedSaleDetail.nhil_minor) }} · GETFund
            {{ formatGhsFromMinor(selectedSaleDetail.getfund_minor) }} · VAT
            {{ formatGhsFromMinor(selectedSaleDetail.vat_minor) }} · Total
            {{ formatGhsFromMinor(selectedSaleDetail.total_minor) }}
          </p>
          <p v-if="selectedSaleDetail.row_hash" class="mt-1 break-all font-mono text-[10px] text-esisama-muted">
            row_hash: {{ selectedSaleDetail.row_hash }}
          </p>
        </div>

        <div v-if="selectedSaleDetail.status === 'COMPLETED'" class="flex justify-end gap-2 pt-2">
          <button
            type="button"
            class="inline-flex items-center gap-1 rounded-lg border border-esisama-border px-3 py-1.5 font-semibold hover:border-esisama-emerald"
            @click="returnTarget = selectedSaleDetail"
          >
            <RotateCcw class="h-3.5 w-3.5" />
            <span>Create Return</span>
          </button>
          <button
            type="button"
            class="inline-flex items-center gap-1 rounded-lg border border-red-500/40 px-3 py-1.5 font-semibold text-esisama-danger hover:bg-red-500/10"
            @click="voidTarget = selectedSaleDetail"
          >
            <XCircle class="h-3.5 w-3.5" />
            <span>Void Sale</span>
          </button>
        </div>
      </div>
    </BaseModal>

    <!-- Void Modal -->
    <BaseModal :open="voidTarget !== null" title="Void Completed Sale" @close="voidTarget = null">
      <form class="space-y-3 text-xs" @submit.prevent="voidMutation.mutate()">
        <p class="text-esisama-muted">
          Voiding creates an immutable void record and reverses inventory without deleting receipt
          <strong class="font-mono">{{ voidTarget?.receipt_number }}</strong>.
        </p>
        <div>
          <label class="block font-semibold">Void Reason (Required)</label>
          <input v-model="voidReason" type="text" required minlength="5" class="mt-1 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2" />
        </div>
        <div class="flex justify-end gap-2">
          <button type="button" class="rounded-lg border border-esisama-border px-3 py-1.5" @click="voidTarget = null">Cancel</button>
          <button type="submit" class="rounded-lg bg-esisama-danger px-4 py-1.5 font-semibold text-white">Confirm Void</button>
        </div>
      </form>
    </BaseModal>

    <!-- Return Modal -->
    <BaseModal :open="returnTarget !== null" title="Issue Return / Credit Note" @close="returnTarget = null">
      <form class="space-y-3 text-xs" @submit.prevent="returnMutation.mutate()">
        <p class="text-esisama-muted">
          Issues a <code class="font-mono">CN-&lt;BRANCH&gt;-&lt;TERM&gt;-&lt;YYYYMMDD&gt;-&lt;SEQ&gt;</code> credit note with proportional Act 1151 tax reversal.
        </p>
        <div>
          <label class="block font-semibold">Return Reason</label>
          <input v-model="returnReason" type="text" required minlength="5" class="mt-1 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2" />
        </div>
        <div class="flex justify-end gap-2">
          <button type="button" class="rounded-lg border border-esisama-border px-3 py-1.5" @click="returnTarget = null">Cancel</button>
          <button type="submit" class="rounded-lg bg-esisama-emerald px-4 py-1.5 font-semibold text-white">Issue Credit Note</button>
        </div>
      </form>
    </BaseModal>
  </div>
</template>
