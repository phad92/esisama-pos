<script setup lang="ts">
import { computed, ref } from 'vue';
import { useMutation, useQuery, useQueryClient } from '@tanstack/vue-query';
import { AlertCircle, CheckCircle2, Eye, RotateCw } from 'lucide-vue-next';
import { syncApi } from '@/api/endpoints';
import { ApiClientError } from '@/api/errors';
import { useUiStore } from '@/stores/ui';
import type { SyncQuarantineItemDto } from '@/types/api';
import { formatUtcTimestamp } from '@/utils/datetime';
import { redactSensitiveFields } from '@/utils/redact';
import BaseModal from '@/components/BaseModal.vue';
import StatusBadge from '@/components/StatusBadge.vue';

const ui = useUiStore();
const queryClient = useQueryClient();
const inspectedQuarantine = ref<SyncQuarantineItemDto | null>(null);

const { data: devicesData, isLoading: devicesLoading } = useQuery({
  queryKey: ['sync-devices'],
  queryFn: () => syncApi.listDevices(),
});

const { data: conflictsData } = useQuery({
  queryKey: ['sync-conflicts'],
  queryFn: () => syncApi.listConflicts(),
});

const { data: quarantineData, isLoading: quarantineLoading } = useQuery({
  queryKey: ['sync-quarantine'],
  queryFn: () => syncApi.listQuarantine(),
});

const devices = computed(() => devicesData.value ?? []);
const conflicts = computed(() => conflictsData.value ?? []);
const quarantineItems = computed(() => quarantineData.value ?? []);

const safeQuarantinePayload = computed(() => {
  if (!inspectedQuarantine.value) return '';
  return JSON.stringify(
    redactSensitiveFields(inspectedQuarantine.value.payload_json ?? { note: 'No raw payload attached' }),
    null,
    2,
  );
});

const resolveConflictMutation = useMutation({
  mutationFn: (conflictId: string) =>
    syncApi.resolveConflict(conflictId, 'Reviewed and acknowledged by branch manager'),
  onSuccess: async () => {
    await queryClient.invalidateQueries({ queryKey: ['sync-conflicts'] });
    ui.pushToast({ level: 'success', title: 'Sync conflict resolved' });
  },
});

const retryQuarantineMutation = useMutation({
  mutationFn: (operationId: string) => syncApi.retryQuarantine(operationId),
  onSuccess: async (updated) => {
    if (inspectedQuarantine.value?.operation_id === updated.operation_id) {
      inspectedQuarantine.value = updated;
    }
    await queryClient.invalidateQueries({ queryKey: ['sync-quarantine'] });
    ui.pushToast({
      level: 'info',
      title: 'Controlled retry queued',
      message: `Operation ${updated.operation_id.slice(0, 8)} moved to ${updated.status} with preserved attempt history.`,
    });
  },
  onError: (err) => {
    ui.pushToast({
      level: 'error',
      title: 'Retry failed',
      message: err instanceof ApiClientError ? err.message : 'Could not queue retry.',
    });
  },
});

function compatibilityTone(status: string) {
  if (status === 'SUPPORTED') return 'success';
  if (status === 'UPGRADE_RECOMMENDED') return 'warning';
  return 'danger';
}
</script>

<template>
  <div class="space-y-8">
    <div>
      <h1 class="text-xl font-bold tracking-tight">Sync Health & Quarantine Inspector</h1>
      <p class="text-xs text-esisama-muted">
        Monitor terminal sync cursors, domain conflicts, and safely inspect or retry quarantined outbox operations.
      </p>
    </div>

    <!-- Terminal Sync Cursors -->
    <section class="rounded-esisama border border-esisama-border bg-esisama-surface shadow-sm">
      <div class="border-b border-esisama-border px-5 py-3.5">
        <h2 class="text-sm font-bold">Terminal Sync Cursors & Compatibility</h2>
      </div>
      <div class="overflow-x-auto">
        <table class="min-w-full divide-y divide-esisama-border text-left text-xs">
          <thead class="bg-esisama-surface-alt text-esisama-muted">
            <tr>
              <th class="px-4 py-2.5 font-semibold">Terminal</th>
              <th class="px-4 py-2.5 font-semibold">Client Version</th>
              <th class="px-4 py-2.5 font-semibold">Compatibility</th>
              <th class="px-4 py-2.5 font-semibold">Downstream Cursor</th>
              <th class="px-4 py-2.5 text-right font-semibold">Pending Outbox</th>
              <th class="px-4 py-2.5 font-semibold">Last Sync (UTC)</th>
            </tr>
          </thead>
          <tbody class="divide-y divide-esisama-border">
            <tr v-if="devicesLoading">
              <td colspan="6" class="px-4 py-6 text-center text-esisama-muted">Loading sync devices...</td>
            </tr>
            <tr v-for="dev in devices" :key="dev.terminal_id">
              <td class="px-4 py-2.5 font-mono font-bold">{{ dev.branch_code }}-{{ dev.terminal_code }}</td>
              <td class="px-4 py-2.5 font-mono">v{{ dev.client_version }}</td>
              <td class="px-4 py-2.5">
                <StatusBadge :tone="compatibilityTone(dev.compatibility_status)" :label="dev.compatibility_status" />
              </td>
              <td class="px-4 py-2.5 font-mono text-[11px] text-esisama-muted">{{ dev.last_cursor ?? '—' }}</td>
              <td class="px-4 py-2.5 text-right tabular-money">{{ dev.pending_outbox_estimate }}</td>
              <td class="px-4 py-2.5 text-esisama-muted">{{ formatUtcTimestamp(dev.last_sync_at_utc) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <!-- Quarantine Inspector -->
    <section class="rounded-esisama border border-esisama-border bg-esisama-surface shadow-sm">
      <div class="border-b border-esisama-border px-5 py-3.5">
        <h2 class="text-sm font-bold">Quarantined Operations</h2>
        <p class="text-[11px] text-esisama-muted">
          Secrets and credentials are automatically redacted. Controlled retry preserves full attempt history.
        </p>
      </div>

      <div class="divide-y divide-esisama-border">
        <div v-if="quarantineLoading" class="p-4 text-xs text-esisama-muted">Loading quarantine queue...</div>
        <div v-else-if="quarantineItems.length === 0" class="p-6 text-center text-xs text-esisama-muted">
          No quarantined operations. All terminal sync queues are healthy.
        </div>
        <div
          v-for="item in quarantineItems"
          :key="item.id"
          class="flex flex-wrap items-center justify-between gap-4 p-4 text-xs"
        >
          <div class="space-y-1">
            <div class="flex flex-wrap items-center gap-2">
              <span class="font-mono font-bold">{{ item.terminal_code ?? item.terminal_id.slice(0, 8) }}</span>
              <StatusBadge :tone="item.status === 'QUARANTINED' ? 'danger' : 'info'" :label="item.status" />
              <span class="font-mono text-[11px] font-semibold">{{ item.event_type }}</span>
              <span class="text-esisama-muted">· Attempts: {{ item.attempt_count }}</span>
            </div>
            <p class="text-esisama-danger">{{ item.failure_reason }}</p>
            <p class="font-mono text-[10px] text-esisama-muted">
              op: {{ item.operation_id }} · last attempt {{ formatUtcTimestamp(item.last_attempt_at_utc) }}
            </p>
          </div>

          <div class="flex items-center gap-2">
            <button
              type="button"
              class="inline-flex items-center gap-1 rounded-lg border border-esisama-border px-3 py-1.5 font-semibold hover:border-esisama-emerald"
              @click="inspectedQuarantine = item"
            >
              <Eye class="h-3.5 w-3.5" />
              <span>Inspect Safe Payload</span>
            </button>
            <button
              v-if="item.status === 'QUARANTINED'"
              type="button"
              :disabled="retryQuarantineMutation.isPending.value"
              class="inline-flex items-center gap-1 rounded-lg bg-esisama-emerald px-3 py-1.5 font-semibold text-white"
              @click="retryQuarantineMutation.mutate(item.operation_id)"
            >
              <RotateCw class="h-3.5 w-3.5" />
              <span>Trigger Controlled Retry</span>
            </button>
          </div>
        </div>
      </div>
    </section>

    <!-- Domain Sync Conflicts -->
    <section class="rounded-esisama border border-esisama-border bg-esisama-surface shadow-sm">
      <div class="border-b border-esisama-border px-5 py-3.5">
        <h2 class="text-sm font-bold">Domain Sync Conflicts</h2>
      </div>
      <div class="divide-y divide-esisama-border">
        <div v-for="c in conflicts" :key="c.id" class="flex flex-wrap items-center justify-between gap-4 p-4 text-xs">
          <div class="flex items-start gap-2.5">
            <AlertCircle class="mt-0.5 h-4 w-4 shrink-0 text-amber-500" />
            <div>
              <div class="flex items-center gap-2">
                <span class="font-mono font-bold">{{ c.terminal_code ?? c.terminal_id.slice(0, 8) }}</span>
                <StatusBadge :tone="c.status === 'OPEN' ? 'warning' : 'success'" :label="c.conflict_type" />
                <StatusBadge tone="neutral" :label="c.status" />
              </div>
              <p class="mt-1 font-mono text-[11px] text-esisama-muted">
                {{ JSON.stringify(redactSensitiveFields(c.detail)) }}
              </p>
            </div>
          </div>
          <button
            v-if="c.status === 'OPEN'"
            type="button"
            class="inline-flex items-center gap-1 rounded-lg border border-esisama-border px-3 py-1.5 font-semibold hover:border-esisama-emerald"
            @click="resolveConflictMutation.mutate(c.id)"
          >
            <CheckCircle2 class="h-3.5 w-3.5" />
            <span>Resolve</span>
          </button>
        </div>
      </div>
    </section>

    <!-- Safe Quarantine Payload & Attempt History Modal -->
    <BaseModal
      :open="inspectedQuarantine !== null"
      title="Quarantine Operation Inspector"
      :subtitle="inspectedQuarantine ? `Operation ${inspectedQuarantine.operation_id}` : undefined"
      max-width-class="max-w-2xl"
      @close="inspectedQuarantine = null"
    >
      <div v-if="inspectedQuarantine" class="space-y-4 text-xs">
        <div>
          <p class="mb-1.5 font-semibold">Redacted Event Payload</p>
          <pre class="overflow-x-auto rounded-lg border border-esisama-border bg-esisama-surface-alt p-3 font-mono text-[11px]">{{ safeQuarantinePayload }}</pre>
        </div>

        <div>
          <p class="mb-1.5 font-semibold">Preserved Attempt History ({{ inspectedQuarantine.attempt_history.length }})</p>
          <div class="space-y-1.5">
            <div
              v-for="attempt in inspectedQuarantine.attempt_history"
              :key="attempt.id"
              class="rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2"
            >
              <div class="flex items-center justify-between font-mono text-[11px]">
                <span>Attempt #{{ attempt.attempt_no }} · {{ attempt.status }} (HTTP {{ attempt.http_status ?? '—' }})</span>
                <span class="text-esisama-muted">{{ formatUtcTimestamp(attempt.attempted_at_utc) }}</span>
              </div>
              <p class="mt-1 text-esisama-muted">{{ attempt.error_code }}: {{ attempt.error_message }}</p>
            </div>
          </div>
        </div>
      </div>
    </BaseModal>
  </div>
</template>
