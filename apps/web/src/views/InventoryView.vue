<script setup lang="ts">
import { computed, reactive, ref } from 'vue';
import { useMutation, useQuery, useQueryClient } from '@tanstack/vue-query';
import { AlertTriangle, ArrowUpDown, CheckCircle2 } from 'lucide-vue-next';
import { inventoryApi, orgStaffApi } from '@/api/endpoints';
import { ApiClientError } from '@/api/errors';
import { useAuthStore } from '@/stores/auth';
import { useUiStore } from '@/stores/ui';
import type { CreateStockMovementRequest } from '@/types/api';
import { formatUtcTimestamp } from '@/utils/datetime';
import BaseModal from '@/components/BaseModal.vue';
import StatusBadge from '@/components/StatusBadge.vue';

const auth = useAuthStore();
const ui = useUiStore();
const queryClient = useQueryClient();

const activeTab = ref<'balances' | 'movements' | 'alerts'>('balances');
const negativeOnly = ref(false);
const selectedVariantFilter = ref<string | null>(null);
const showAdjustModal = ref(false);

const adjustForm = reactive<{
  branch_id: string;
  variant_id: string;
  movement_type: CreateStockMovementRequest['movement_type'];
  quantity_delta: string;
  reason_code: string;
  notes: string;
}>({
  branch_id: '',
  variant_id: '',
  movement_type: 'RESTOCK',
  quantity_delta: '10',
  reason_code: 'PHYSICAL_COUNT',
  notes: '',
});

const { data: branchesData } = useQuery({
  queryKey: ['branches'],
  queryFn: () => orgStaffApi.listBranches(),
});

const { data: balancesData, isLoading: balancesLoading } = useQuery({
  queryKey: computed(() => ['stock-balances', auth.activeBranchId, negativeOnly.value]),
  queryFn: () =>
    inventoryApi.listBalances({
      branch_id: auth.activeBranchId,
      negative_only: negativeOnly.value,
    }),
});

const { data: movementsData, isLoading: movementsLoading } = useQuery({
  queryKey: computed(() => ['stock-movements', auth.activeBranchId, selectedVariantFilter.value]),
  queryFn: () =>
    inventoryApi.listMovements({
      branch_id: auth.activeBranchId,
      variant_id: selectedVariantFilter.value,
    }),
});

const { data: alertsData, isLoading: alertsLoading } = useQuery({
  queryKey: ['inventory-alerts'],
  queryFn: () => inventoryApi.listAlerts({}),
});

const branches = computed(() => branchesData.value ?? []);
const balances = computed(() => balancesData.value ?? []);
const movements = computed(() => movementsData.value ?? []);
const alerts = computed(() => alertsData.value ?? []);
const openAlertsCount = computed(() => alerts.value.filter((a) => a.status === 'OPEN').length);

const createMovementMutation = useMutation({
  mutationFn: () =>
    inventoryApi.createMovement({
      branch_id: adjustForm.branch_id || auth.activeBranchId || branches.value[0]?.id || '',
      variant_id: adjustForm.variant_id,
      movement_type: adjustForm.movement_type,
      quantity_delta: String(adjustForm.quantity_delta),
      reason_code: adjustForm.reason_code.trim() || 'ADJUSTMENT',
      notes: adjustForm.notes.trim() || undefined,
    }),
  onSuccess: async () => {
    showAdjustModal.value = false;
    adjustForm.notes = '';
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: ['stock-balances'] }),
      queryClient.invalidateQueries({ queryKey: ['stock-movements'] }),
      queryClient.invalidateQueries({ queryKey: ['inventory-alerts'] }),
    ]);
    ui.pushToast({ level: 'success', title: 'Stock movement recorded' });
  },
  onError: (err) => {
    ui.pushToast({
      level: 'error',
      title: 'Adjustment failed',
      message: err instanceof ApiClientError ? err.message : 'Unable to record stock movement.',
      requestId: err instanceof ApiClientError ? err.requestId : undefined,
    });
  },
});

const resolveAlertMutation = useMutation({
  mutationFn: (alertId: string) => inventoryApi.resolveAlert(alertId),
  onSuccess: async () => {
    await queryClient.invalidateQueries({ queryKey: ['inventory-alerts'] });
    ui.pushToast({ level: 'success', title: 'Oversell alert resolved' });
  },
});

function openAdjustForVariant(branchId: string, variantId: string, suggestedDelta = '10'): void {
  adjustForm.branch_id = branchId;
  adjustForm.variant_id = variantId;
  adjustForm.movement_type = 'STOCK_COUNT_RECONCILIATION';
  adjustForm.quantity_delta = suggestedDelta;
  adjustForm.reason_code = 'PHYSICAL_COUNT';
  adjustForm.notes = 'Physical shelf count reconciliation';
  showAdjustModal.value = true;
}

function drillDownMovements(variantId: string): void {
  selectedVariantFilter.value = variantId;
  activeTab.value = 'movements';
}
</script>

<template>
  <div class="space-y-6">
    <div class="flex flex-wrap items-center justify-between gap-4">
      <div>
        <h1 class="text-xl font-bold tracking-tight">Inventory Ledger & Reconciliation</h1>
        <p class="text-xs text-esisama-muted">
          Authoritative append-only stock movements, derived branch balances, and negative-stock alerts.
        </p>
      </div>

      <button
        type="button"
        class="inline-flex items-center gap-1.5 rounded-lg bg-esisama-emerald px-3.5 py-2 text-xs font-semibold text-white hover:bg-esisama-emerald-hover"
        @click="openAdjustForVariant(auth.activeBranchId || branches[0]?.id || '', balances[0]?.variant_id || '', '10')"
      >
        <ArrowUpDown class="h-4 w-4" />
        <span>Record Stock Adjustment</span>
      </button>
    </div>

    <!-- Tabs -->
    <div class="flex flex-wrap gap-2 border-b border-esisama-border pb-2">
      <button
        type="button"
        class="rounded-lg px-3 py-1.5 text-xs font-semibold"
        :class="activeTab === 'balances' ? 'bg-esisama-emerald text-white' : 'text-esisama-muted hover:bg-esisama-surface'"
        @click="activeTab = 'balances'"
      >
        Stock Balances
      </button>
      <button
        type="button"
        class="rounded-lg px-3 py-1.5 text-xs font-semibold"
        :class="activeTab === 'movements' ? 'bg-esisama-emerald text-white' : 'text-esisama-muted hover:bg-esisama-surface'"
        @click="activeTab = 'movements'"
      >
        Movement Ledger
      </button>
      <button
        type="button"
        class="inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-semibold"
        :class="activeTab === 'alerts' ? 'bg-esisama-emerald text-white' : 'text-esisama-muted hover:bg-esisama-surface'"
        @click="activeTab = 'alerts'"
      >
        <span>Negative-Stock Alerts</span>
        <StatusBadge v-if="openAlertsCount > 0" tone="danger" :label="String(openAlertsCount)" />
      </button>
    </div>

    <!-- Stock Balances -->
    <section v-if="activeTab === 'balances'" class="space-y-3">
      <label class="inline-flex items-center gap-2 text-xs font-medium">
        <input v-model="negativeOnly" type="checkbox" class="rounded" />
        <span>Show negative-stock balances only</span>
      </label>

      <div class="overflow-x-auto rounded-esisama border border-esisama-border bg-esisama-surface shadow-sm">
        <table class="min-w-full divide-y divide-esisama-border text-left text-xs">
          <thead class="bg-esisama-surface-alt text-esisama-muted">
            <tr>
              <th class="px-4 py-2.5 font-semibold">Branch</th>
              <th class="px-4 py-2.5 font-semibold">SKU / Product</th>
              <th class="px-4 py-2.5 text-right font-semibold">On Hand</th>
              <th class="px-4 py-2.5 font-semibold">Status</th>
              <th class="px-4 py-2.5 font-semibold">Last Movement</th>
              <th class="px-4 py-2.5 text-right font-semibold">Actions</th>
            </tr>
          </thead>
          <tbody class="divide-y divide-esisama-border">
            <tr v-if="balancesLoading">
              <td colspan="6" class="px-4 py-6 text-center text-esisama-muted">Loading balances...</td>
            </tr>
            <tr v-for="bal in balances" :key="`${bal.branch_id}-${bal.variant_id}`" class="hover:bg-esisama-surface-alt/50">
              <td class="px-4 py-2.5 font-mono font-semibold">{{ bal.branch_code ?? bal.branch_id.slice(0, 8) }}</td>
              <td class="px-4 py-2.5">
                <p class="font-semibold">{{ bal.product_name ?? bal.variant_id.slice(0, 8) }}</p>
                <p class="font-mono text-[11px] text-esisama-muted">{{ bal.sku ?? '' }} {{ bal.variant_name ?? '' }}</p>
              </td>
              <td
                class="px-4 py-2.5 text-right font-bold tabular-money"
                :class="Number(bal.quantity_on_hand) < 0 ? 'text-esisama-danger' : 'text-esisama-text'"
              >
                {{ bal.quantity_on_hand }}
              </td>
              <td class="px-4 py-2.5">
                <StatusBadge
                  :tone="bal.negative_flag || Number(bal.quantity_on_hand) < 0 ? 'danger' : 'success'"
                  :label="bal.negative_flag || Number(bal.quantity_on_hand) < 0 ? 'NEGATIVE / OVERSELL' : 'OK'"
                />
              </td>
              <td class="px-4 py-2.5 text-esisama-muted">{{ formatUtcTimestamp(bal.last_movement_at_utc) }}</td>
              <td class="px-4 py-2.5 text-right">
                <div class="inline-flex gap-2">
                  <button
                    type="button"
                    class="rounded border border-esisama-border px-2 py-1 text-[11px] font-medium hover:border-esisama-emerald"
                    @click="drillDownMovements(bal.variant_id)"
                  >
                    Ledger
                  </button>
                  <button
                    type="button"
                    class="rounded bg-esisama-surface-alt px-2 py-1 text-[11px] font-semibold text-esisama-emerald hover:bg-emerald-500/15"
                    @click="
                      openAdjustForVariant(
                        bal.branch_id,
                        bal.variant_id,
                        Number(bal.quantity_on_hand) < 0 ? String(Math.abs(Number(bal.quantity_on_hand))) : '5',
                      )
                    "
                  >
                    Adjust
                  </button>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <!-- Movement Ledger -->
    <section v-else-if="activeTab === 'movements'" class="space-y-3">
      <div v-if="selectedVariantFilter" class="flex items-center gap-2 text-xs">
        <span class="text-esisama-muted">Filtered to variant ID: <code class="font-mono">{{ selectedVariantFilter }}</code></span>
        <button type="button" class="text-esisama-emerald underline" @click="selectedVariantFilter = null">
          Clear filter
        </button>
      </div>

      <div class="overflow-x-auto rounded-esisama border border-esisama-border bg-esisama-surface shadow-sm">
        <table class="min-w-full divide-y divide-esisama-border text-left text-xs">
          <thead class="bg-esisama-surface-alt text-esisama-muted">
            <tr>
              <th class="px-4 py-2.5 font-semibold">Occurred (UTC)</th>
              <th class="px-4 py-2.5 font-semibold">Branch</th>
              <th class="px-4 py-2.5 font-semibold">SKU / Product</th>
              <th class="px-4 py-2.5 font-semibold">Type</th>
              <th class="px-4 py-2.5 text-right font-semibold">Delta</th>
              <th class="px-4 py-2.5 font-semibold">Reason & Actor</th>
            </tr>
          </thead>
          <tbody class="divide-y divide-esisama-border">
            <tr v-if="movementsLoading">
              <td colspan="6" class="px-4 py-6 text-center text-esisama-muted">Loading movement ledger...</td>
            </tr>
            <tr v-for="mov in movements" :key="mov.id">
              <td class="px-4 py-2.5 text-esisama-muted">{{ formatUtcTimestamp(mov.occurred_at_utc) }}</td>
              <td class="px-4 py-2.5 font-mono font-semibold">{{ mov.branch_code ?? mov.branch_id.slice(0, 8) }}</td>
              <td class="px-4 py-2.5">
                <span class="font-mono font-semibold">{{ mov.sku ?? mov.variant_id.slice(0, 8) }}</span>
                <span v-if="mov.product_name"> — {{ mov.product_name }}</span>
              </td>
              <td class="px-4 py-2.5">
                <StatusBadge :tone="mov.oversell_flag ? 'danger' : 'info'" :label="mov.movement_type" />
              </td>
              <td
                class="px-4 py-2.5 text-right font-bold tabular-money"
                :class="Number(mov.quantity_delta) < 0 ? 'text-esisama-danger' : 'text-esisama-emerald'"
              >
                {{ Number(mov.quantity_delta) > 0 ? `+${mov.quantity_delta}` : mov.quantity_delta }}
              </td>
              <td class="px-4 py-2.5">
                <p>{{ mov.reason }}</p>
                <p v-if="mov.actor_name" class="text-[11px] text-esisama-muted">By {{ mov.actor_name }}</p>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <!-- Negative-Stock Reconciliation Queue -->
    <section v-else class="space-y-3">
      <div v-if="alertsLoading" class="text-xs text-esisama-muted">Loading reconciliation alerts...</div>
      <div
        v-for="alert in alerts"
        :key="alert.id"
        class="flex flex-wrap items-center justify-between gap-4 rounded-esisama border border-esisama-border bg-esisama-surface p-4 shadow-sm"
      >
        <div class="flex items-start gap-3">
          <AlertTriangle
            class="mt-0.5 h-5 w-5 shrink-0"
            :class="alert.status === 'OPEN' ? 'text-esisama-danger' : 'text-esisama-emerald'"
          />
          <div class="text-xs">
            <div class="flex items-center gap-2">
              <span class="font-mono font-bold">{{ alert.branch_code ?? alert.branch_id.slice(0, 8) }}</span>
              <span class="font-semibold">{{ alert.product_name ?? alert.variant_id.slice(0, 8) }} ({{ alert.sku ?? 'SKU' }})</span>
              <StatusBadge :tone="alert.status === 'OPEN' ? 'danger' : 'success'" :label="alert.status" />
            </div>
            <p class="mt-1 text-esisama-muted">
              Current balance: <strong class="text-esisama-danger tabular-money">{{ alert.quantity_on_hand }}</strong>
              <span v-if="alert.triggering_receipt_number || alert.triggering_sale_id">
                · Triggered by <code class="font-mono">{{ alert.triggering_receipt_number ?? alert.triggering_sale_id }}</code>
              </span>
            </p>
            <p class="mt-0.5 text-[11px] text-esisama-muted">
              Opened {{ formatUtcTimestamp(alert.created_at_utc) }}
            </p>
          </div>
        </div>

        <div class="flex items-center gap-2">
          <button
            type="button"
            class="rounded-lg border border-esisama-border px-3 py-1.5 text-xs font-semibold hover:border-esisama-emerald"
            @click="drillDownMovements(alert.variant_id)"
          >
            Inspect Movements
          </button>
          <button
            type="button"
            class="rounded-lg border border-esisama-border px-3 py-1.5 text-xs font-semibold hover:border-esisama-emerald"
            @click="openAdjustForVariant(alert.branch_id, alert.variant_id, String(Math.abs(Number(alert.quantity_on_hand))))"
          >
            Post Stock Count
          </button>
          <button
            v-if="alert.status === 'OPEN'"
            type="button"
            :disabled="resolveAlertMutation.isPending.value"
            class="inline-flex items-center gap-1 rounded-lg bg-esisama-emerald px-3 py-1.5 text-xs font-semibold text-white"
            @click="resolveAlertMutation.mutate(alert.id)"
          >
            <CheckCircle2 class="h-3.5 w-3.5" />
            <span>Mark Resolved</span>
          </button>
        </div>
      </div>
    </section>

    <!-- Manual Stock Adjustment Modal -->
    <BaseModal :open="showAdjustModal" title="Record Stock Movement" @close="showAdjustModal = false">
      <form class="space-y-3 text-xs" @submit.prevent="createMovementMutation.mutate()">
        <div>
          <label class="block font-semibold">Branch</label>
          <select
            v-model="adjustForm.branch_id"
            required
            class="mt-1 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2"
          >
            <option v-for="b in branches" :key="b.id" :value="b.id">{{ b.code }} — {{ b.name }}</option>
          </select>
        </div>
        <div>
          <label class="block font-semibold">SKU / Product Variant</label>
          <select
            v-model="adjustForm.variant_id"
            required
            class="mt-1 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2"
          >
            <option v-for="b in balances" :key="b.variant_id" :value="b.variant_id">
              {{ b.sku ?? b.variant_id.slice(0, 8) }} — {{ b.product_name ?? 'Variant' }} (Current: {{ b.quantity_on_hand }})
            </option>
          </select>
        </div>
        <div class="grid grid-cols-2 gap-3">
          <div>
            <label class="block font-semibold">Movement Type</label>
            <select
              v-model="adjustForm.movement_type"
              class="mt-1 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2"
            >
              <option value="RESTOCK">RESTOCK (+)</option>
              <option value="STOCK_COUNT_RECONCILIATION">STOCK_COUNT_RECONCILIATION (+/-)</option>
              <option value="ADJUSTMENT">ADJUSTMENT (+/-)</option>
              <option value="DAMAGED">DAMAGED (-)</option>
              <option value="EXPIRED">EXPIRED (-)</option>
            </select>
          </div>
          <div>
            <label class="block font-semibold">Quantity Delta</label>
            <input
              v-model="adjustForm.quantity_delta"
              type="text"
              pattern="^-?\d+(\.\d{1,3})?$"
              required
              class="mt-1 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2 tabular-money"
            />
          </div>
        </div>
        <div class="grid grid-cols-2 gap-3">
          <div>
            <label class="block font-semibold">Reason Code</label>
            <input
              v-model="adjustForm.reason_code"
              type="text"
              required
              minlength="2"
              class="mt-1 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2 font-mono uppercase"
            />
          </div>
          <div>
            <label class="block font-semibold">Notes</label>
            <input
              v-model="adjustForm.notes"
              type="text"
              placeholder="Physical count verification..."
              class="mt-1 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2"
            />
          </div>
        </div>
        <div class="flex justify-end gap-2 pt-2">
          <button
            type="button"
            class="rounded-lg border border-esisama-border px-3 py-1.5 font-semibold"
            @click="showAdjustModal = false"
          >
            Cancel
          </button>
          <button type="submit" class="rounded-lg bg-esisama-emerald px-4 py-1.5 font-semibold text-white">
            Commit Movement
          </button>
        </div>
      </form>
    </BaseModal>
  </div>
</template>
