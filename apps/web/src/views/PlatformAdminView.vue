<script setup lang="ts">
import { computed, reactive, ref } from 'vue';
import { RouterLink } from 'vue-router';
import {
  Ban,
  Copy,
  KeyRound,
  Plus,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
  Terminal,
} from 'lucide-vue-next';
import { platformApi } from '@/api/endpoints';
import { ApiClientError } from '@/api/errors';
import type {
  PlatformCreateTenantResponse,
  PlatformOperatorDto,
  PlatformTenantDetailDto,
  PlatformTenantSummaryDto,
} from '@/types/api';
import { formatUtcTimestamp } from '@/utils/datetime';
import StatusBadge from '@/components/StatusBadge.vue';

const email = ref('');
const password = ref('');
const accessToken = ref<string | null>(null);
const operator = ref<PlatformOperatorDto | null>(null);
const connected = computed(() => Boolean(accessToken.value && operator.value));
const canWrite = computed(() => operator.value?.role !== 'support_readonly');
const loading = ref(false);
const errorMessage = ref<string | null>(null);
const statusMessage = ref<string | null>(null);

const tenants = ref<PlatformTenantSummaryDto[]>([]);
const selectedDetail = ref<PlatformTenantDetailDto | null>(null);
const lastProvisioned = ref<PlatformCreateTenantResponse | null>(null);
const reissuedLink = ref<{ owner_email: string; activation_url: string } | null>(null);

const createForm = reactive({
  business_name: '',
  owner_full_name: '',
  owner_email: '',
  owner_phone: '',
  business_type: 'supermarket',
  tin: '',
  slug: '',
});

function handleErr(err: unknown, fallback: string): void {
  errorMessage.value = err instanceof ApiClientError ? err.message : fallback;
}

async function connectOperator(): Promise<void> {
  errorMessage.value = null;
  statusMessage.value = null;
  loading.value = true;
  try {
    const session = await platformApi.login({
      email: email.value.trim(),
      password: password.value,
    });
    accessToken.value = session.access_token;
    operator.value = session.operator;
    password.value = '';
    tenants.value = await platformApi.listTenants(session.access_token);
  } catch (err) {
    accessToken.value = null;
    operator.value = null;
    handleErr(err, 'Invalid Esisama platform operator credentials.');
  } finally {
    loading.value = false;
  }
}

async function refreshTenants(): Promise<void> {
  if (!accessToken.value) return;
  errorMessage.value = null;
  loading.value = true;
  try {
    tenants.value = await platformApi.listTenants(accessToken.value);
    if (selectedDetail.value) {
      selectedDetail.value = await platformApi.getTenant(
        accessToken.value,
        selectedDetail.value.tenant.id,
      );
    }
  } catch (err) {
    handleErr(err, 'Failed to refresh tenants.');
  } finally {
    loading.value = false;
  }
}

async function createAssistedTenant(): Promise<void> {
  if (!accessToken.value) return;
  errorMessage.value = null;
  statusMessage.value = null;
  loading.value = true;
  try {
    const res = await platformApi.createTenant(accessToken.value, {
      business_name: createForm.business_name.trim(),
      owner_full_name: createForm.owner_full_name.trim(),
      owner_email: createForm.owner_email.trim(),
      owner_phone: createForm.owner_phone.trim() || undefined,
      business_type: createForm.business_type,
      tin: createForm.tin.trim() || undefined,
      slug: createForm.slug.trim() || undefined,
    });
    lastProvisioned.value = res;
    createForm.business_name = '';
    createForm.owner_full_name = '';
    createForm.owner_email = '';
    createForm.owner_phone = '';
    createForm.tin = '';
    createForm.slug = '';
    statusMessage.value = `Provisioned tenant '${res.name}'. Share the single-use 72h activation link with the owner.`;
    await refreshTenants();
  } catch (err) {
    handleErr(err, 'Assisted provisioning failed.');
  } finally {
    loading.value = false;
  }
}

async function inspectTenant(tenantId: string): Promise<void> {
  if (!accessToken.value) return;
  errorMessage.value = null;
  reissuedLink.value = null;
  loading.value = true;
  try {
    selectedDetail.value = await platformApi.getTenant(accessToken.value, tenantId);
  } catch (err) {
    handleErr(err, 'Failed to load tenant detail.');
  } finally {
    loading.value = false;
  }
}

async function reissueLink(tenantId: string): Promise<void> {
  if (!accessToken.value) return;
  errorMessage.value = null;
  loading.value = true;
  try {
    const res = await platformApi.reissueActivationLink(accessToken.value, tenantId);
    reissuedLink.value = { owner_email: res.owner_email, activation_url: res.activation_url };
    await refreshTenants();
  } catch (err) {
    handleErr(err, 'Unable to reissue activation link.');
  } finally {
    loading.value = false;
  }
}

async function toggleSuspend(tenant: PlatformTenantSummaryDto): Promise<void> {
  if (!accessToken.value) return;
  errorMessage.value = null;
  loading.value = true;
  try {
    if (tenant.status === 'suspended') {
      await platformApi.reactivateTenant(accessToken.value, tenant.id);
      statusMessage.value = `Reactivated ${tenant.name}.`;
    } else {
      await platformApi.suspendTenant(accessToken.value, tenant.id);
      statusMessage.value = `Suspended ${tenant.name}.`;
    }
    await refreshTenants();
  } catch (err) {
    handleErr(err, 'Failed to update tenant suspension.');
  } finally {
    loading.value = false;
  }
}

async function revokeTerminal(tenantId: string, terminalId: string): Promise<void> {
  if (!accessToken.value) return;
  errorMessage.value = null;
  loading.value = true;
  try {
    await platformApi.revokeTerminal(accessToken.value, tenantId, terminalId);
    statusMessage.value = 'Terminal credentials revoked immediately.';
    await refreshTenants();
  } catch (err) {
    handleErr(err, 'Failed to revoke terminal.');
  } finally {
    loading.value = false;
  }
}

async function copyText(text: string): Promise<void> {
  await navigator.clipboard?.writeText(text);
  statusMessage.value = 'Copied link to clipboard.';
}

async function disconnectOperator(): Promise<void> {
  const token = accessToken.value;
  loading.value = true;
  try {
    if (token) {
      await platformApi.logout(token);
    }
  } catch {
    // Clear in-memory operator session regardless of server logout response
  } finally {
    accessToken.value = null;
    operator.value = null;
    password.value = '';
    tenants.value = [];
    selectedDetail.value = null;
    lastProvisioned.value = null;
    reissuedLink.value = null;
    loading.value = false;
  }
}
</script>

<template>
  <div class="min-h-screen bg-esisama-bg text-esisama-text">
    <header class="border-b border-esisama-border bg-esisama-surface px-6 py-3.5">
      <div class="mx-auto flex max-w-6xl items-center justify-between gap-4">
        <div class="flex items-center gap-3">
          <div class="flex h-9 w-9 items-center justify-center rounded-lg bg-slate-900 font-black text-white dark:bg-esisama-emerald">
            OP
          </div>
          <div>
            <h1 class="text-base font-bold tracking-tight">Esisama Platform Operator Console</h1>
            <p class="text-[11px] text-esisama-muted">
              Isolated Assisted Provisioning, Tenant Onboarding Oversight &amp; Terminal Revocation
            </p>
          </div>
        </div>
        <div class="flex items-center gap-3 text-xs">
          <div
            v-if="connected && operator"
            data-testid="platform-operator-badge"
            class="flex items-center gap-2 rounded-lg border border-esisama-border bg-esisama-surface-alt px-2.5 py-1"
          >
            <span class="font-medium">{{ operator.email }}</span>
            <StatusBadge tone="info" :label="operator.role" />
          </div>
          <button
            v-if="connected"
            type="button"
            data-testid="lock-operator-console-btn"
            :disabled="loading"
            class="rounded-lg border border-esisama-border px-3 py-1.5 font-semibold hover:border-esisama-danger disabled:opacity-60"
            @click="disconnectOperator"
          >
            Lock Operator Console
          </button>
          <RouterLink to="/login" class="font-semibold text-esisama-emerald underline">
            Retailer Sign In
          </RouterLink>
        </div>
      </div>
    </header>

    <main class="mx-auto max-w-6xl space-y-6 p-6">
      <div
        v-if="errorMessage"
        role="alert"
        class="rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-xs font-semibold text-red-700 dark:text-red-300"
      >
        {{ errorMessage }}
      </div>

      <div
        v-if="statusMessage"
        class="rounded-lg border border-emerald-500/40 bg-emerald-500/10 p-3 text-xs font-semibold text-emerald-800 dark:text-emerald-200"
      >
        {{ statusMessage }}
      </div>

      <!-- Unconnected Operator Auth Card -->
      <section
        v-if="!connected"
        class="mx-auto max-w-md rounded-2xl border border-esisama-border bg-esisama-surface p-6 shadow-lg"
      >
        <div class="flex items-center gap-2 text-sm font-bold">
          <ShieldCheck class="h-5 w-5 text-esisama-emerald" />
          <span>Authenticate Platform Operator</span>
        </div>
        <p class="mt-1 text-xs text-esisama-muted">
          Sign in with your Esisama platform operator account. Your Bearer token is held strictly in memory for this tab session and never written to browser storage.
        </p>

        <form class="mt-5 space-y-3" @submit.prevent="connectOperator">
          <div>
            <label for="platform-operator-email" class="block text-xs font-semibold">Operator Email</label>
            <input
              id="platform-operator-email"
              v-model="email"
              type="email"
              required
              autocomplete="username"
              placeholder="ops@esisama.local"
              class="mt-1 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2 text-xs"
            />
          </div>
          <div>
            <label for="platform-operator-password" class="block text-xs font-semibold">
              Password
            </label>
            <input
              id="platform-operator-password"
              v-model="password"
              type="password"
              required
              autocomplete="current-password"
              class="mt-1 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2 text-xs"
            />
          </div>
          <button
            type="submit"
            :disabled="loading"
            class="flex w-full items-center justify-center gap-2 rounded-lg bg-esisama-emerald px-4 py-2 text-xs font-semibold text-white hover:bg-esisama-emerald-hover disabled:opacity-60"
          >
            <KeyRound class="h-4 w-4" />
            <span>{{ loading ? 'Signing in...' : 'Open Operator Console' }}</span>
          </button>
        </form>
      </section>

      <!-- Authenticated Platform Console -->
      <template v-else>
        <section class="grid gap-6 lg:grid-cols-3">
          <!-- Assisted Provisioning Form -->
          <div class="rounded-esisama border border-esisama-border bg-esisama-surface p-5 shadow-sm">
            <h2 class="text-sm font-bold">Assisted Tenant Provisioning</h2>
            <p class="mt-0.5 text-[11px] text-esisama-muted">
              Create a retailer tenant and issue a 72-hour single-use owner activation link without seeing their password.
            </p>

            <form class="mt-4 space-y-2.5 text-xs" @submit.prevent="createAssistedTenant">
              <div>
                <label class="block font-semibold">Business Name</label>
                <input
                  v-model="createForm.business_name"
                  required
                  placeholder="Tema Harbour Supermarket"
                  class="mt-1 w-full rounded border border-esisama-border bg-esisama-surface-alt px-2.5 py-1.5"
                />
              </div>
              <div>
                <label class="block font-semibold">Owner Full Name</label>
                <input
                  v-model="createForm.owner_full_name"
                  required
                  placeholder="Abena Ofori"
                  class="mt-1 w-full rounded border border-esisama-border bg-esisama-surface-alt px-2.5 py-1.5"
                />
              </div>
              <div>
                <label class="block font-semibold">Owner Email</label>
                <input
                  v-model="createForm.owner_email"
                  type="email"
                  required
                  placeholder="abena@temaharbour.gh"
                  class="mt-1 w-full rounded border border-esisama-border bg-esisama-surface-alt px-2.5 py-1.5"
                />
              </div>
              <div class="grid grid-cols-2 gap-2">
                <div>
                  <label class="block font-semibold">Phone</label>
                  <input
                    v-model="createForm.owner_phone"
                    placeholder="+233 24..."
                    class="mt-1 w-full rounded border border-esisama-border bg-esisama-surface-alt px-2.5 py-1.5"
                  />
                </div>
                <div>
                  <label class="block font-semibold">TIN</label>
                  <input
                    v-model="createForm.tin"
                    placeholder="C00..."
                    class="mt-1 w-full rounded border border-esisama-border bg-esisama-surface-alt px-2.5 py-1.5 font-mono"
                  />
                </div>
              </div>
              <div class="grid grid-cols-2 gap-2">
                <div>
                  <label class="block font-semibold">Business Type</label>
                  <select
                    v-model="createForm.business_type"
                    class="mt-1 w-full rounded border border-esisama-border bg-esisama-surface-alt px-2 py-1.5"
                  >
                    <option value="supermarket">Supermarket</option>
                    <option value="general_retail">General Retail</option>
                    <option value="pharmacy">Pharmacy</option>
                    <option value="hardware">Hardware</option>
                  </select>
                </div>
                <div>
                  <label class="block font-semibold">Custom Slug</label>
                  <input
                    v-model="createForm.slug"
                    placeholder="auto"
                    class="mt-1 w-full rounded border border-esisama-border bg-esisama-surface-alt px-2.5 py-1.5 font-mono"
                  />
                </div>
              </div>
              <button
                type="submit"
                :disabled="loading || !canWrite"
                class="flex w-full items-center justify-center gap-1.5 rounded-lg bg-esisama-emerald px-3 py-2 font-semibold text-white hover:bg-esisama-emerald-hover disabled:opacity-50"
              >
                <Plus class="h-3.5 w-3.5" />
                <span>Create Tenant &amp; Activation Link</span>
              </button>
            </form>

            <div
              v-if="lastProvisioned"
              data-testid="assisted-activation-box"
              class="mt-4 space-y-2 rounded-lg border border-emerald-500/40 bg-emerald-500/10 p-3 text-xs"
            >
              <p class="font-bold text-emerald-800 dark:text-emerald-200">
                Single-Use Owner Activation Link
              </p>
              <p class="break-all font-mono text-[11px]">{{ lastProvisioned.activation_url }}</p>
              <div class="flex flex-wrap gap-2">
                <button
                  type="button"
                  class="inline-flex items-center gap-1 rounded border border-esisama-border bg-esisama-surface px-2 py-1 text-[11px] font-semibold"
                  @click="copyText(lastProvisioned.activation_url)"
                >
                  <Copy class="h-3 w-3" />
                  <span>Copy Link</span>
                </button>
                <RouterLink
                  :to="{ path: '/activate', query: { token: lastProvisioned.activation_token } }"
                  data-testid="assisted-activation-route"
                  class="rounded bg-esisama-emerald px-2 py-1 text-[11px] font-semibold text-white"
                >
                  Open Activation Page
                </RouterLink>
              </div>
            </div>
          </div>

          <!-- Tenant List -->
          <div class="lg:col-span-2 rounded-esisama border border-esisama-border bg-esisama-surface shadow-sm">
            <div class="flex items-center justify-between border-b border-esisama-border px-5 py-3.5">
              <div>
                <h2 class="text-sm font-bold">Retailer Tenants ({{ tenants.length }})</h2>
                <p class="text-[11px] text-esisama-muted">
                  Onboarding status, trial expiry, live ready-to-sell checks, and account controls.
                </p>
              </div>
              <button
                type="button"
                class="inline-flex items-center gap-1 rounded-lg border border-esisama-border px-2.5 py-1 text-xs font-semibold hover:border-esisama-emerald"
                @click="refreshTenants"
              >
                <RefreshCw class="h-3.5 w-3.5" />
                <span>Refresh</span>
              </button>
            </div>

            <div class="overflow-x-auto">
              <table class="min-w-full divide-y divide-esisama-border text-left text-xs">
                <thead class="bg-esisama-surface-alt text-esisama-muted">
                  <tr>
                    <th class="px-4 py-2.5 font-semibold">Tenant</th>
                    <th class="px-4 py-2.5 font-semibold">Onboarding</th>
                    <th class="px-4 py-2.5 font-semibold">Subscription</th>
                    <th class="px-4 py-2.5 font-semibold">Status</th>
                    <th class="px-4 py-2.5 text-right font-semibold">Actions</th>
                  </tr>
                </thead>
                <tbody class="divide-y divide-esisama-border">
                  <tr v-for="t in tenants" :key="t.id">
                    <td class="px-4 py-2.5">
                      <p class="font-semibold">{{ t.name }}</p>
                      <p class="font-mono text-[11px] text-esisama-muted">{{ t.slug }}</p>
                    </td>
                    <td class="px-4 py-2.5">
                      <StatusBadge
                        :tone="t.ready_to_sell ? 'success' : 'warning'"
                        :label="`${t.onboarding_status}${t.ready_to_sell ? ' · ready' : ''}`"
                      />
                    </td>
                    <td class="px-4 py-2.5">
                      <span class="font-medium">{{ t.subscription_status ?? 'none' }}</span>
                    </td>
                    <td class="px-4 py-2.5">
                      <StatusBadge :tone="t.status === 'active' ? 'success' : 'danger'" :label="t.status" />
                    </td>
                    <td class="px-4 py-2.5 text-right">
                      <div class="inline-flex gap-1.5">
                        <button
                          type="button"
                          class="rounded border border-esisama-border px-2 py-1 text-[11px] font-semibold hover:border-esisama-emerald"
                          @click="inspectTenant(t.id)"
                        >
                          Inspect
                        </button>
                        <button
                          v-if="canWrite"
                          type="button"
                          class="rounded border border-amber-500/40 px-2 py-1 text-[11px] font-semibold hover:bg-amber-500/10"
                          @click="toggleSuspend(t)"
                        >
                          {{ t.status === 'suspended' ? 'Reactivate' : 'Suspend' }}
                        </button>
                      </div>
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>
          </div>
        </section>

        <!-- Inspected Tenant Detail -->
        <section
          v-if="selectedDetail"
          class="rounded-esisama border border-esisama-border bg-esisama-surface p-5 shadow-sm"
        >
          <div class="flex flex-wrap items-center justify-between gap-3 border-b border-esisama-border pb-3">
            <div>
              <h3 class="text-sm font-bold">
                {{ selectedDetail.tenant.name }}
                <span class="ml-2 font-mono text-xs text-esisama-muted">({{ selectedDetail.tenant.slug }})</span>
              </h3>
              <p class="text-[11px] text-esisama-muted">
                Owner contact: {{ selectedDetail.tenant.contact_email ?? '—' }} ·
                Subscription: {{ selectedDetail.subscription.status ?? '—' }}
              </p>
            </div>
            <button
              v-if="canWrite"
              type="button"
              class="inline-flex items-center gap-1 rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-1.5 text-xs font-semibold hover:border-esisama-emerald"
              @click="reissueLink(selectedDetail.tenant.id)"
            >
              <KeyRound class="h-3.5 w-3.5" />
              <span>Reissue Activation Link</span>
            </button>
          </div>

          <div
            v-if="reissuedLink"
            class="mt-3 rounded-lg border border-emerald-500/40 bg-emerald-500/10 p-3 text-xs"
          >
            <p class="font-semibold">New activation URL for {{ reissuedLink.owner_email }}:</p>
            <p class="mt-1 break-all font-mono text-[11px]">{{ reissuedLink.activation_url }}</p>
          </div>

          <div class="mt-4 grid gap-6 lg:grid-cols-2">
            <div>
              <h4 class="flex items-center gap-1.5 text-xs font-bold uppercase tracking-wider text-esisama-muted">
                <Terminal class="h-3.5 w-3.5" />
                <span>Terminals ({{ selectedDetail.terminals.length }})</span>
              </h4>
              <div class="mt-2 space-y-2 text-xs">
                <p v-if="selectedDetail.terminals.length === 0" class="text-esisama-muted">
                  No terminals registered yet.
                </p>
                <div
                  v-for="tm in selectedDetail.terminals"
                  :key="tm.id"
                  class="flex items-center justify-between rounded border border-esisama-border bg-esisama-surface-alt px-3 py-2"
                >
                  <div>
                    <span class="font-mono font-bold">{{ tm.code }}</span>
                    <span class="ml-2 text-esisama-muted">{{ tm.device_name ?? 'POS Till' }}</span>
                    <p class="text-[10px] text-esisama-muted">
                      Paired: {{ tm.paired_at_utc ? formatUtcTimestamp(tm.paired_at_utc) : 'Not paired' }}
                    </p>
                  </div>
                  <div class="flex items-center gap-2">
                    <StatusBadge :tone="tm.status === 'active' ? 'success' : 'danger'" :label="tm.status" />
                    <button
                      v-if="canWrite && tm.status === 'active'"
                      type="button"
                      class="inline-flex items-center gap-1 rounded border border-red-500/40 px-2 py-0.5 text-[11px] font-semibold text-esisama-danger"
                      @click="revokeTerminal(selectedDetail.tenant.id, tm.id)"
                    >
                      <Ban class="h-3 w-3" />
                      <span>Revoke</span>
                    </button>
                  </div>
                </div>
              </div>
            </div>

            <div>
              <h4 class="flex items-center gap-1.5 text-xs font-bold uppercase tracking-wider text-esisama-muted">
                <ShieldAlert class="h-3.5 w-3.5" />
                <span>Recent Tenant Audit Events</span>
              </h4>
              <div class="mt-2 max-h-56 space-y-1.5 overflow-y-auto text-xs">
                <div
                  v-for="ev in selectedDetail.audit_events"
                  :key="ev.id"
                  class="flex items-center justify-between rounded border border-esisama-border bg-esisama-surface-alt px-3 py-1.5"
                >
                  <span class="font-mono font-semibold">{{ ev.action }}</span>
                  <span class="text-[10px] text-esisama-muted">{{ formatUtcTimestamp(ev.occurred_at_utc) }}</span>
                </div>
              </div>
            </div>
          </div>
        </section>
      </template>
    </main>
  </div>
</template>
