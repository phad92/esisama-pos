<script setup lang="ts">
import { computed, reactive, ref } from 'vue';
import { useMutation, useQuery, useQueryClient } from '@tanstack/vue-query';
import { Copy, KeyRound, Link2, Plus, ShieldOff, Terminal, UserPlus } from 'lucide-vue-next';
import { orgStaffApi } from '@/api/endpoints';
import { ApiClientError } from '@/api/errors';
import { useUiStore } from '@/stores/ui';
import type {
  CreateUserRequest,
  TerminalPairingCodeResponse,
  TerminalSecretIssuedResponse,
} from '@/types/api';
import { formatUtcTimestamp } from '@/utils/datetime';
import BaseModal from '@/components/BaseModal.vue';
import StatusBadge from '@/components/StatusBadge.vue';

const ui = useUiStore();
const queryClient = useQueryClient();

const showBranchModal = ref(false);
const showRegisterModal = ref(false);
const showTerminalModal = ref(false);
const showStaffModal = ref(false);
const showPinModal = ref(false);
const issuedSecretModal = ref<TerminalSecretIssuedResponse | null>(null);
const issuedPairingCode = ref<TerminalPairingCodeResponse | null>(null);
const selectedStaffForPin = ref<{ userId: string; name: string } | null>(null);
const newPinInput = ref('');

const branchForm = reactive({ code: '', name: '', address: '', phone: '' });
const registerForm = reactive({ branch_id: '', code: '', name: '' });
const terminalForm = reactive({ branch_id: '', register_id: '', terminal_code: '', device_name: '' });
const staffForm = reactive<{
  full_name: string;
  email: string;
  phone: string;
  password: string;
  role: CreateUserRequest['role'];
  branch_id: string;
  pin: string;
}>({
  full_name: '',
  email: '',
  phone: '',
  password: '',
  role: 'cashier',
  branch_id: '',
  pin: '',
});

const { data: branchesData } = useQuery({ queryKey: ['branches'], queryFn: () => orgStaffApi.listBranches() });
const { data: registersData } = useQuery({ queryKey: ['registers'], queryFn: () => orgStaffApi.listRegisters() });
const { data: terminalsData } = useQuery({ queryKey: ['terminals'], queryFn: () => orgStaffApi.listTerminals() });
const { data: usersData } = useQuery({ queryKey: ['users'], queryFn: () => orgStaffApi.listUsers() });

const branches = computed(() => branchesData.value ?? []);
const registers = computed(() => registersData.value ?? []);
const terminals = computed(() => terminalsData.value ?? []);
const staffMembers = computed(() => usersData.value ?? []);

const createBranchMutation = useMutation({
  mutationFn: () =>
    orgStaffApi.createBranch({
      code: branchForm.code.trim().toUpperCase(),
      name: branchForm.name.trim(),
      address: branchForm.address.trim() || undefined,
      phone: branchForm.phone.trim() || undefined,
    }),
  onSuccess: async () => {
    showBranchModal.value = false;
    branchForm.code = '';
    branchForm.name = '';
    await queryClient.invalidateQueries({ queryKey: ['branches'] });
    ui.pushToast({ level: 'success', title: 'Branch created' });
  },
});

const createRegisterMutation = useMutation({
  mutationFn: () =>
    orgStaffApi.createRegister({
      branch_id: registerForm.branch_id || branches.value[0]?.id || '',
      code: registerForm.code.trim().toUpperCase(),
      name: registerForm.name.trim(),
    }),
  onSuccess: async () => {
    showRegisterModal.value = false;
    registerForm.code = '';
    registerForm.name = '';
    await queryClient.invalidateQueries({ queryKey: ['registers'] });
    ui.pushToast({ level: 'success', title: 'Register created' });
  },
});

const registerTerminalMutation = useMutation({
  mutationFn: () =>
    orgStaffApi.registerTerminal({
      branch_id: terminalForm.branch_id || branches.value[0]?.id || '',
      register_id: terminalForm.register_id || registers.value[0]?.id || '',
      terminal_code: terminalForm.terminal_code.trim().toUpperCase(),
      device_name: terminalForm.device_name.trim() || undefined,
    }),
  onSuccess: async (res) => {
    showTerminalModal.value = false;
    terminalForm.terminal_code = '';
    terminalForm.device_name = '';
    issuedSecretModal.value = res;
    await queryClient.invalidateQueries({ queryKey: ['terminals'] });
  },
  onError: (err) => {
    ui.pushToast({
      level: 'error',
      title: 'Terminal registration failed',
      message: err instanceof ApiClientError ? err.message : 'Unable to register terminal.',
    });
  },
});

const rotateSecretMutation = useMutation({
  mutationFn: (terminalId: string) => orgStaffApi.rotateTerminalSecret(terminalId),
  onSuccess: async (res) => {
    issuedSecretModal.value = res;
    await queryClient.invalidateQueries({ queryKey: ['terminals'] });
  },
});

const revokeTerminalMutation = useMutation({
  mutationFn: (terminalId: string) => orgStaffApi.revokeTerminal(terminalId),
  onSuccess: async () => {
    await queryClient.invalidateQueries({ queryKey: ['terminals'] });
    ui.pushToast({ level: 'warning', title: 'Terminal revoked' });
  },
});

const issuePairingCodeMutation = useMutation({
  mutationFn: (terminalId: string) => orgStaffApi.issuePairingCode(terminalId),
  onSuccess: (res) => {
    issuedPairingCode.value = res;
    ui.pushToast({
      level: 'success',
      title: `Pairing code ${res.pairing_code} ready`,
      message: 'Valid for 15 minutes · single use.',
    });
  },
  onError: (err) => {
    ui.pushToast({
      level: 'error',
      title: 'Unable to issue pairing code',
      message: err instanceof ApiClientError ? err.message : 'Please try again.',
    });
  },
});

const createStaffMutation = useMutation({
  mutationFn: () =>
    orgStaffApi.createUser({
      full_name: staffForm.full_name.trim(),
      email: staffForm.email.trim(),
      phone: staffForm.phone.trim() || undefined,
      password: staffForm.password,
      role: staffForm.role,
      branch_id: staffForm.branch_id || null,
      pin: staffForm.pin.trim() || undefined,
    }),
  onSuccess: async () => {
    showStaffModal.value = false;
    staffForm.full_name = '';
    staffForm.email = '';
    staffForm.password = '';
    staffForm.pin = '';
    await queryClient.invalidateQueries({ queryKey: ['users'] });
    ui.pushToast({ level: 'success', title: 'Staff member provisioned' });
  },
});

const updatePinMutation = useMutation({
  mutationFn: () => {
    if (!selectedStaffForPin.value) throw new Error('No staff selected');
    return orgStaffApi.patchUser(selectedStaffForPin.value.userId, { pin: newPinInput.value.trim() });
  },
  onSuccess: async () => {
    showPinModal.value = false;
    newPinInput.value = '';
    await queryClient.invalidateQueries({ queryKey: ['users'] });
    ui.pushToast({ level: 'success', title: 'POS PIN rotated', message: 'Terminals receive updated verifier on next sync.' });
  },
});

const deactivateStaffMutation = useMutation({
  mutationFn: (userId: string) => orgStaffApi.patchUser(userId, { status: 'revoked' }),
  onSuccess: async () => {
    await queryClient.invalidateQueries({ queryKey: ['users'] });
    ui.pushToast({
      level: 'warning',
      title: 'Staff access revoked immediately',
      message: 'User added to terminal revocation sync & entitlement snapshots.',
    });
  },
});

function closeSecretModalSafely(): void {
  issuedSecretModal.value = null;
}

async function copySecret(): Promise<void> {
  if (!issuedSecretModal.value) return;
  await navigator.clipboard?.writeText(issuedSecretModal.value.terminal_secret);
  ui.pushToast({ level: 'info', title: 'Terminal secret copied to clipboard' });
}
</script>

<template>
  <div class="space-y-8">
    <div class="flex flex-wrap items-center justify-between gap-4">
      <div>
        <h1 class="text-xl font-bold tracking-tight">Branches, Terminals & Staff Access</h1>
        <p class="text-xs text-esisama-muted">
          Manage branches, registers, per-terminal API credentials, cashier POS PINs, and immediate revocations.
        </p>
      </div>
    </div>

    <!-- Branches & Registers -->
    <section class="grid gap-6 lg:grid-cols-2">
      <div class="rounded-esisama border border-esisama-border bg-esisama-surface p-4 shadow-sm">
        <div class="flex items-center justify-between">
          <h2 class="text-sm font-bold">Branches</h2>
          <button
            type="button"
            class="inline-flex items-center gap-1 rounded-lg border border-esisama-border px-2.5 py-1 text-xs font-semibold hover:border-esisama-emerald"
            @click="showBranchModal = true"
          >
            <Plus class="h-3.5 w-3.5" />
            <span>New Branch</span>
          </button>
        </div>
        <div class="mt-3 space-y-2">
          <div
            v-for="b in branches"
            :key="b.id"
            class="flex items-center justify-between rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2 text-xs"
          >
            <div>
              <span class="font-mono font-bold">{{ b.code }}</span>
              <span class="ml-2 font-semibold">{{ b.name }}</span>
              <p v-if="b.address" class="text-[11px] text-esisama-muted">{{ b.address }}</p>
            </div>
            <StatusBadge :tone="b.is_active ? 'success' : 'neutral'" :label="b.is_active ? 'Active' : 'Inactive'" />
          </div>
        </div>
      </div>

      <div class="rounded-esisama border border-esisama-border bg-esisama-surface p-4 shadow-sm">
        <div class="flex items-center justify-between">
          <h2 class="text-sm font-bold">Registers (Till Lanes)</h2>
          <button
            type="button"
            class="inline-flex items-center gap-1 rounded-lg border border-esisama-border px-2.5 py-1 text-xs font-semibold hover:border-esisama-emerald"
            @click="showRegisterModal = true"
          >
            <Plus class="h-3.5 w-3.5" />
            <span>New Register</span>
          </button>
        </div>
        <div class="mt-3 space-y-2">
          <div
            v-for="r in registers"
            :key="r.id"
            class="flex items-center justify-between rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2 text-xs"
          >
            <div>
              <span class="font-mono font-bold">{{ r.code }}</span>
              <span class="ml-2 font-semibold">{{ r.name }}</span>
            </div>
            <span class="font-mono text-[11px] text-esisama-muted">
              {{ branches.find((b) => b.id === r.branch_id)?.code ?? 'Branch' }}
            </span>
          </div>
        </div>
      </div>
    </section>

    <!-- Terminals & API Keys -->
    <section class="rounded-esisama border border-esisama-border bg-esisama-surface shadow-sm">
      <div class="flex items-center justify-between border-b border-esisama-border px-5 py-3.5">
        <div>
          <h2 class="text-sm font-bold">POS Terminals & API Credentials</h2>
          <p class="text-[11px] text-esisama-muted">
            Secrets are hashed server-side and displayed exactly once upon provisioning or rotation.
          </p>
        </div>
        <button
          type="button"
          class="inline-flex items-center gap-1.5 rounded-lg bg-esisama-emerald px-3 py-1.5 text-xs font-semibold text-white"
          @click="showTerminalModal = true"
        >
          <Terminal class="h-3.5 w-3.5" />
          <span>Provision Terminal</span>
        </button>
      </div>

      <div
        v-if="issuedPairingCode"
        class="mx-5 mt-4 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-emerald-500/40 bg-emerald-500/10 p-3 text-xs"
      >
        <div>
          <span class="font-semibold">Pairing code for {{ issuedPairingCode.terminal_code }}: </span>
          <span class="font-mono text-sm font-bold">{{ issuedPairingCode.pairing_code }}</span>
          <span class="ml-2 text-[11px] text-esisama-muted">
            Expires {{ formatUtcTimestamp(issuedPairingCode.expires_at_utc) }}
          </span>
        </div>
        <button
          type="button"
          class="rounded border border-esisama-border bg-esisama-surface px-2.5 py-1 text-[11px] font-semibold"
          @click="issuedPairingCode = null"
        >
          Dismiss
        </button>
      </div>

      <div class="overflow-x-auto">
        <table class="min-w-full divide-y divide-esisama-border text-left text-xs">
          <thead class="bg-esisama-surface-alt text-esisama-muted">
            <tr>
              <th class="px-4 py-2.5 font-semibold">Terminal</th>
              <th class="px-4 py-2.5 font-semibold">Device</th>
              <th class="px-4 py-2.5 font-semibold">Key Prefix</th>
              <th class="px-4 py-2.5 font-semibold">Status</th>
              <th class="px-4 py-2.5 font-semibold">Last Seen (UTC)</th>
              <th class="px-4 py-2.5 text-right font-semibold">Credentials</th>
            </tr>
          </thead>
          <tbody class="divide-y divide-esisama-border">
            <tr v-for="term in terminals" :key="term.id">
              <td class="px-4 py-2.5 font-mono font-bold">
                {{ term.branch_code ?? branches.find((b) => b.id === term.branch_id)?.code ?? 'BR' }}-{{ term.code }}
              </td>
              <td class="px-4 py-2.5">{{ term.device_name ?? term.register_code ?? term.register_id.slice(0, 8) }}</td>
              <td class="px-4 py-2.5 font-mono text-[11px] text-esisama-muted">{{ term.key_prefix ?? '—' }}</td>
              <td class="px-4 py-2.5">
                <div class="flex flex-wrap items-center gap-1.5">
                  <StatusBadge :tone="term.status === 'active' ? 'success' : 'danger'" :label="term.status" />
                  <StatusBadge
                    v-if="term.status === 'active'"
                    :tone="term.paired_at_utc ? 'success' : 'warning'"
                    :label="term.paired_at_utc ? 'paired' : 'unpaired'"
                  />
                </div>
              </td>
              <td class="px-4 py-2.5 text-esisama-muted">{{ formatUtcTimestamp(term.last_seen_at_utc) }}</td>
              <td class="px-4 py-2.5 text-right">
                <div v-if="term.status === 'active'" class="inline-flex gap-2">
                  <button
                    type="button"
                    class="inline-flex items-center gap-1 rounded border border-esisama-emerald px-2 py-1 text-[11px] font-semibold text-esisama-emerald hover:bg-emerald-500/10"
                    @click="issuePairingCodeMutation.mutate(term.id)"
                  >
                    <Link2 class="h-3 w-3" />
                    <span>Pair Code</span>
                  </button>
                  <button
                    type="button"
                    class="inline-flex items-center gap-1 rounded border border-esisama-border px-2 py-1 text-[11px] font-semibold hover:border-esisama-emerald"
                    @click="rotateSecretMutation.mutate(term.id)"
                  >
                    <KeyRound class="h-3 w-3" />
                    <span>Rotate Secret</span>
                  </button>
                  <button
                    type="button"
                    class="rounded border border-red-500/30 px-2 py-1 text-[11px] font-semibold text-esisama-danger hover:bg-red-500/10"
                    @click="revokeTerminalMutation.mutate(term.id)"
                  >
                    Revoke
                  </button>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <!-- Staff & Cashiers -->
    <section class="rounded-esisama border border-esisama-border bg-esisama-surface shadow-sm">
      <div class="flex items-center justify-between border-b border-esisama-border px-5 py-3.5">
        <div>
          <h2 class="text-sm font-bold">Staff, Cashiers & POS PINs</h2>
          <p class="text-[11px] text-esisama-muted">
            Deactivating a staff member immediately propagates revocation to offline terminals on next sync.
          </p>
        </div>
        <button
          type="button"
          class="inline-flex items-center gap-1.5 rounded-lg bg-esisama-emerald px-3 py-1.5 text-xs font-semibold text-white"
          @click="showStaffModal = true"
        >
          <UserPlus class="h-3.5 w-3.5" />
          <span>Add Staff</span>
        </button>
      </div>

      <div
        v-if="issuedPairingCode"
        class="mx-5 mt-4 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-emerald-500/40 bg-emerald-500/10 p-3 text-xs"
      >
        <div>
          <span class="font-semibold">Pairing code for {{ issuedPairingCode.terminal_code }}: </span>
          <span class="font-mono text-sm font-bold">{{ issuedPairingCode.pairing_code }}</span>
          <span class="ml-2 text-[11px] text-esisama-muted">
            Expires {{ formatUtcTimestamp(issuedPairingCode.expires_at_utc) }}
          </span>
        </div>
        <button
          type="button"
          class="rounded border border-esisama-border bg-esisama-surface px-2.5 py-1 text-[11px] font-semibold"
          @click="issuedPairingCode = null"
        >
          Dismiss
        </button>
      </div>

      <div class="overflow-x-auto">
        <table class="min-w-full divide-y divide-esisama-border text-left text-xs">
          <thead class="bg-esisama-surface-alt text-esisama-muted">
            <tr>
              <th class="px-4 py-2.5 font-semibold">Name & Email</th>
              <th class="px-4 py-2.5 font-semibold">Roles</th>
              <th class="px-4 py-2.5 font-semibold">POS PIN</th>
              <th class="px-4 py-2.5 font-semibold">Status</th>
              <th class="px-4 py-2.5 text-right font-semibold">Actions</th>
            </tr>
          </thead>
          <tbody class="divide-y divide-esisama-border">
            <tr v-for="member in staffMembers" :key="member.membership_id">
              <td class="px-4 py-2.5">
                <p class="font-semibold">{{ member.full_name }}</p>
                <p class="text-[11px] text-esisama-muted">{{ member.email }}</p>
              </td>
              <td class="px-4 py-2.5 uppercase">{{ member.roles.join(', ') }}</td>
              <td class="px-4 py-2.5">
                <span class="font-mono text-[11px]">
                  {{ member.has_pin ? `Configured (v${member.pin_version})` : 'Not set' }}
                </span>
              </td>
              <td class="px-4 py-2.5">
                <StatusBadge :tone="member.status === 'active' ? 'success' : 'danger'" :label="member.status" />
              </td>
              <td class="px-4 py-2.5 text-right">
                <div v-if="member.status === 'active'" class="inline-flex gap-2">
                  <button
                    type="button"
                    class="rounded border border-esisama-border px-2 py-1 text-[11px] font-semibold hover:border-esisama-emerald"
                    @click="selectedStaffForPin = { userId: member.user_id, name: member.full_name }; showPinModal = true"
                  >
                    Set / Rotate PIN
                  </button>
                  <button
                    type="button"
                    class="inline-flex items-center gap-1 rounded border border-red-500/30 px-2 py-1 text-[11px] font-semibold text-esisama-danger hover:bg-red-500/10"
                    @click="deactivateStaffMutation.mutate(member.user_id)"
                  >
                    <ShieldOff class="h-3 w-3" />
                    <span>Deactivate</span>
                  </button>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <!-- Shown-Once Terminal Secret Modal -->
    <BaseModal
      :open="issuedSecretModal !== null"
      title="Terminal API Credential Issued (Shown Once)"
      subtitle="Copy this secret into the Electron terminal setup now. It cannot be retrieved again."
      @close="closeSecretModalSafely"
    >
      <div v-if="issuedSecretModal" class="space-y-3 text-xs">
        <div class="rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-amber-800 dark:text-amber-200">
          Security notice: Esisama stores only a cryptographic hash of this secret. Closing this dialog clears it from browser memory.
        </div>
        <div class="space-y-1.5 rounded-lg border border-esisama-border bg-esisama-surface-alt p-3 font-mono">
          <p><span class="text-esisama-muted">Terminal ID:</span> {{ issuedSecretModal.terminal_id }}</p>
          <p v-if="issuedSecretModal.key_prefix"><span class="text-esisama-muted">Key Prefix:</span> {{ issuedSecretModal.key_prefix }}</p>
          <p class="break-all font-bold text-esisama-emerald">
            <span class="font-normal text-esisama-muted">Terminal Secret:</span> {{ issuedSecretModal.terminal_secret }}
          </p>
        </div>
        <div class="flex justify-end gap-2">
          <button
            type="button"
            class="inline-flex items-center gap-1.5 rounded-lg border border-esisama-border px-3 py-1.5 font-semibold"
            @click="copySecret"
          >
            <Copy class="h-3.5 w-3.5" />
            <span>Copy Secret</span>
          </button>
          <button
            type="button"
            class="rounded-lg bg-esisama-emerald px-4 py-1.5 font-semibold text-white"
            @click="closeSecretModalSafely"
          >
            I Have Saved It
          </button>
        </div>
      </div>
    </BaseModal>

    <!-- Create Branch Modal -->
    <BaseModal :open="showBranchModal" title="Create Branch" @close="showBranchModal = false">
      <form class="space-y-3 text-xs" @submit.prevent="createBranchMutation.mutate()">
        <div class="grid grid-cols-2 gap-3">
          <div>
            <label class="block font-semibold">Branch Code (2-8 chars)</label>
            <input
              v-model="branchForm.code"
              type="text"
              required
              pattern="^[A-Za-z0-9]{2,8}$"
              placeholder="TEM01"
              class="mt-1 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2 font-mono uppercase"
            />
          </div>
          <div>
            <label class="block font-semibold">Branch Name</label>
            <input
              v-model="branchForm.name"
              type="text"
              required
              class="mt-1 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2"
            />
          </div>
        </div>
        <div>
          <label class="block font-semibold">Address</label>
          <input v-model="branchForm.address" type="text" class="mt-1 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2" />
        </div>
        <div class="flex justify-end gap-2 pt-2">
          <button type="button" class="rounded-lg border border-esisama-border px-3 py-1.5" @click="showBranchModal = false">Cancel</button>
          <button type="submit" class="rounded-lg bg-esisama-emerald px-4 py-1.5 font-semibold text-white">Save Branch</button>
        </div>
      </form>
    </BaseModal>

    <!-- Create Register Modal -->
    <BaseModal :open="showRegisterModal" title="Create Register" @close="showRegisterModal = false">
      <form class="space-y-3 text-xs" @submit.prevent="createRegisterMutation.mutate()">
        <div>
          <label class="block font-semibold">Branch</label>
          <select v-model="registerForm.branch_id" class="mt-1 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2">
            <option v-for="b in branches" :key="b.id" :value="b.id">{{ b.code }} — {{ b.name }}</option>
          </select>
        </div>
        <div class="grid grid-cols-2 gap-3">
          <div>
            <label class="block font-semibold">Register Code</label>
            <input v-model="registerForm.code" type="text" required placeholder="REG-03" class="mt-1 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2 font-mono" />
          </div>
          <div>
            <label class="block font-semibold">Label</label>
            <input v-model="registerForm.name" type="text" required placeholder="Counter 3" class="mt-1 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2" />
          </div>
        </div>
        <div class="flex justify-end gap-2 pt-2">
          <button type="button" class="rounded-lg border border-esisama-border px-3 py-1.5" @click="showRegisterModal = false">Cancel</button>
          <button type="submit" class="rounded-lg bg-esisama-emerald px-4 py-1.5 font-semibold text-white">Save Register</button>
        </div>
      </form>
    </BaseModal>

    <!-- Provision Terminal Modal -->
    <BaseModal :open="showTerminalModal" title="Provision Terminal" @close="showTerminalModal = false">
      <form class="space-y-3 text-xs" @submit.prevent="registerTerminalMutation.mutate()">
        <div>
          <label class="block font-semibold">Branch</label>
          <select v-model="terminalForm.branch_id" class="mt-1 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2">
            <option v-for="b in branches" :key="b.id" :value="b.id">{{ b.code }} — {{ b.name }}</option>
          </select>
        </div>
        <div>
          <label class="block font-semibold">Register</label>
          <select v-model="terminalForm.register_id" class="mt-1 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2">
            <option v-for="r in registers" :key="r.id" :value="r.id">{{ r.code }} — {{ r.name }}</option>
          </select>
        </div>
        <div class="grid grid-cols-2 gap-3">
          <div>
            <label class="block font-semibold">Terminal Code (2-8 chars)</label>
            <input v-model="terminalForm.terminal_code" type="text" required pattern="^[A-Za-z0-9]{2,8}$" placeholder="T03" class="mt-1 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2 font-mono uppercase" />
          </div>
          <div>
            <label class="block font-semibold">Device Name</label>
            <input v-model="terminalForm.device_name" type="text" placeholder="Front Till 3" class="mt-1 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2" />
          </div>
        </div>
        <div class="flex justify-end gap-2 pt-2">
          <button type="button" class="rounded-lg border border-esisama-border px-3 py-1.5" @click="showTerminalModal = false">Cancel</button>
          <button type="submit" class="rounded-lg bg-esisama-emerald px-4 py-1.5 font-semibold text-white">Provision & Issue Key</button>
        </div>
      </form>
    </BaseModal>

    <!-- Add Staff Modal -->
    <BaseModal :open="showStaffModal" title="Add Staff Member" @close="showStaffModal = false">
      <form class="space-y-3 text-xs" @submit.prevent="createStaffMutation.mutate()">
        <div class="grid grid-cols-2 gap-3">
          <div>
            <label class="block font-semibold">Full Name</label>
            <input v-model="staffForm.full_name" type="text" required class="mt-1 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2" />
          </div>
          <div>
            <label class="block font-semibold">Role</label>
            <select v-model="staffForm.role" class="mt-1 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2">
              <option value="cashier">Cashier</option>
              <option value="supervisor">Supervisor</option>
              <option value="manager">Manager</option>
              <option value="admin">Admin</option>
            </select>
          </div>
        </div>
        <div>
          <label class="block font-semibold">Email</label>
          <input v-model="staffForm.email" type="email" required class="mt-1 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2" />
        </div>
        <div class="grid grid-cols-2 gap-3">
          <div>
            <label class="block font-semibold">Initial Password</label>
            <input v-model="staffForm.password" type="password" required minlength="8" class="mt-1 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2" />
          </div>
          <div>
            <label class="block font-semibold">POS PIN (4-8 digits)</label>
            <input v-model="staffForm.pin" type="password" pattern="^\d{4,8}$" placeholder="Optional" class="mt-1 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2 font-mono" />
          </div>
        </div>
        <div class="flex justify-end gap-2 pt-2">
          <button type="button" class="rounded-lg border border-esisama-border px-3 py-1.5" @click="showStaffModal = false">Cancel</button>
          <button type="submit" class="rounded-lg bg-esisama-emerald px-4 py-1.5 font-semibold text-white">Create Staff</button>
        </div>
      </form>
    </BaseModal>

    <!-- Rotate POS PIN Modal -->
    <BaseModal
      :open="showPinModal"
      title="Set / Rotate POS PIN"
      :subtitle="selectedStaffForPin ? `Staff: ${selectedStaffForPin.name}` : undefined"
      @close="showPinModal = false"
    >
      <form class="space-y-3 text-xs" @submit.prevent="updatePinMutation.mutate()">
        <div>
          <label class="block font-semibold">New Numeric PIN (4-8 digits)</label>
          <input
            v-model="newPinInput"
            type="password"
            required
            pattern="^\d{4,8}$"
            autocomplete="new-password"
            class="mt-1 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2 font-mono"
          />
        </div>
        <div class="flex justify-end gap-2">
          <button type="button" class="rounded-lg border border-esisama-border px-3 py-1.5" @click="showPinModal = false">Cancel</button>
          <button type="submit" class="rounded-lg bg-esisama-emerald px-4 py-1.5 font-semibold text-white">Update PIN</button>
        </div>
      </form>
    </BaseModal>
  </div>
</template>
