<script setup lang="ts">
import { computed, onMounted, onUnmounted, reactive, ref } from 'vue';
import { useRouter } from 'vue-router';
import {
  AlertCircle,
  CheckCircle2,
  Circle,
  Copy,
  Download,
  FileSpreadsheet,
  KeyRound,
  PackagePlus,
  Plus,
  RefreshCw,
  ShieldCheck,
  Sparkles,
  Store,
  Terminal,
  Upload,
  Users,
} from 'lucide-vue-next';
import {
  catalogueApi,
  catalogueImportApi,
  inventoryApi,
  onboardingApi,
  orgStaffApi,
  tenantSettingsApi,
} from '@/api/endpoints';
import { ApiClientError } from '@/api/errors';
import { useAuthStore } from '@/stores/auth';
import type {
  BranchDto,
  CatalogueVariantDto,
  CsvImportCommitResponse,
  CsvImportPreviewResponse,
  OnboardingStateDto,
  RegisterDto,
  StaffMemberDto,
  TaxConfigurationItemDto,
  TenantSettingsDto,
  TerminalDto,
  TerminalPairingCodeResponse,
} from '@/types/api';
import StatusBadge from '@/components/StatusBadge.vue';

type StepKey =
  | 'business_profile'
  | 'operations_tax'
  | 'first_branch'
  | 'register_terminal'
  | 'team_setup'
  | 'products_setup'
  | 'opening_stock'
  | 'ready_to_sell';

interface StepMeta {
  key: StepKey;
  num: string;
  title: string;
  subtitle: string;
}

const STEPS: StepMeta[] = [
  { key: 'business_profile', num: '01', title: 'Business profile', subtitle: 'Tell us about your business' },
  { key: 'operations_tax', num: '02', title: 'Operations & tax', subtitle: 'Currency and Ghana Act 1151 tax' },
  { key: 'first_branch', num: '03', title: 'First branch', subtitle: 'Set up your first shop location' },
  { key: 'register_terminal', num: '04', title: 'Register & terminal', subtitle: 'Connect your physical till' },
  { key: 'team_setup', num: '05', title: 'Your team', subtitle: 'Add cashiers & supervisors' },
  { key: 'products_setup', num: '06', title: 'Products', subtitle: 'Add manually or import CSV' },
  { key: 'opening_stock', num: '07', title: 'Opening stock', subtitle: 'Starting inventory or opt out' },
  { key: 'ready_to_sell', num: '08', title: 'Ready to sell', subtitle: 'Verify your shop is ready' },
];

const router = useRouter();
const auth = useAuthStore();

const loading = ref(true);
const busy = ref(false);
const errorMessage = ref<string | null>(null);
const statusBanner = ref<string | null>(null);

const onboarding = ref<OnboardingStateDto | null>(null);
const settings = ref<TenantSettingsDto | null>(null);
const taxConfigs = ref<TaxConfigurationItemDto[]>([]);
const branches = ref<BranchDto[]>([]);
const registers = ref<RegisterDto[]>([]);
const terminals = ref<TerminalDto[]>([]);
const staff = ref<StaffMemberDto[]>([]);
const products = ref<CatalogueVariantDto[]>([]);

const currentStep = ref<StepKey>('business_profile');

const businessForm = reactive({
  name: '',
  business_type: 'general_retail',
  tin: '',
  contact_email: '',
  contact_phone: '',
});

const opsForm = reactive({
  prices_include_tax: true,
  default_tax_config_id: '',
  receipt_footer: 'Thank you for shopping with us!',
  allow_momo_supervisor_override: true,
});

const branchForm = reactive({
  code: 'ACC01',
  name: 'Main Shop',
  address: '',
  phone: '',
});

const registerForm = reactive({
  branch_id: '',
  code: 'REG-01',
  name: 'Front Counter 1',
});

const terminalForm = reactive({
  branch_id: '',
  register_id: '',
  terminal_code: 'T01',
  device_name: 'Main Windows Till',
});

const activePairingCode = ref<TerminalPairingCodeResponse | null>(null);
const pairingRemainingSeconds = ref<number>(0);

const staffForm = reactive({
  full_name: '',
  email: '',
  phone: '',
  password: '',
  role: 'cashier' as 'cashier' | 'supervisor' | 'manager',
  branch_id: '',
  pin: '',
});

const productMode = ref<'csv' | 'manual'>('csv');
const manualProduct = reactive({
  name: '',
  sku: '',
  unit_price: '',
  tax_class: 'standard' as 'standard' | 'zero-rate' | 'exempt',
  barcode: '',
  track_inventory: true,
});

const csvText = ref('');
const csvFilename = ref('products.csv');
const csvPreview = ref<CsvImportPreviewResponse | null>(null);
const csvCommitted = ref<CsvImportCommitResponse | null>(null);

const stockForm = reactive({
  branch_id: '',
  variant_id: '',
  quantity_delta: '10',
  reason_code: 'OPENING_STOCK',
  notes: 'Initial shop opening balance',
});

let countdownTimer: ReturnType<typeof setInterval> | null = null;

function syncFormsFromLoaded(): void {
  if (settings.value) {
    businessForm.name = settings.value.name;
    businessForm.business_type = settings.value.business_type || 'general_retail';
    businessForm.tin = settings.value.tin || '';
    businessForm.contact_email = settings.value.contact_email || auth.user?.email || '';
    businessForm.contact_phone = settings.value.contact_phone || '';
    opsForm.prices_include_tax = settings.value.prices_include_tax;
    opsForm.default_tax_config_id =
      settings.value.default_tax_config_id || taxConfigs.value[0]?.id || '';
    opsForm.receipt_footer = settings.value.receipt_footer || 'Thank you for shopping with us!';
    opsForm.allow_momo_supervisor_override = settings.value.allow_momo_supervisor_override;
  }
  const firstBranch = branches.value[0]?.id || '';
  if (!registerForm.branch_id && firstBranch) registerForm.branch_id = firstBranch;
  if (!terminalForm.branch_id && firstBranch) terminalForm.branch_id = firstBranch;
  if (!terminalForm.register_id && registers.value[0]?.id) {
    terminalForm.register_id = registers.value[0].id;
  }
  if (!staffForm.branch_id && firstBranch) staffForm.branch_id = firstBranch;
  if (!stockForm.branch_id && firstBranch) stockForm.branch_id = firstBranch;
  if (!stockForm.variant_id && products.value[0]?.variant_id) {
    stockForm.variant_id = products.value[0].variant_id;
  }
}

function stepIsDone(key: StepKey): boolean {
  const r = onboarding.value?.readiness;
  if (!r) return false;
  switch (key) {
    case 'business_profile':
      return r.business_ready;
    case 'operations_tax':
      return r.operations_ready;
    case 'first_branch':
      return r.branch_ready;
    case 'register_terminal':
      return r.terminal_ready;
    case 'team_setup':
      return r.team_ready;
    case 'products_setup':
      return r.products_ready;
    case 'opening_stock':
      return r.stock_ready;
    case 'ready_to_sell':
      return onboarding.value?.onboarding_status === 'completed' && r.ready_to_sell;
  }
}

const completedCount = computed(() => STEPS.filter((s) => stepIsDone(s.key)).length);

function nextStepKey(step: StepKey): StepKey {
  const idx = STEPS.findIndex((s) => s.key === step);
  const next = STEPS[idx + 1];
  return next ? next.key : 'ready_to_sell';
}

function handleError(err: unknown, fallback: string): void {
  errorMessage.value = err instanceof ApiClientError ? err.message : fallback;
}

async function loadAll(preserveStep = true): Promise<void> {
  errorMessage.value = null;
  try {
    const [onb, st, tx, br, rg, tm, us, pr] = await Promise.all([
      onboardingApi.getState(),
      tenantSettingsApi.get(),
      catalogueApi.listTaxConfigs(),
      orgStaffApi.listBranches(),
      orgStaffApi.listRegisters(),
      orgStaffApi.listTerminals(),
      orgStaffApi.listUsers(),
      catalogueApi.listProducts({ limit: 100 }),
    ]);
    onboarding.value = onb;
    settings.value = st;
    taxConfigs.value = tx;
    branches.value = br;
    registers.value = rg;
    terminals.value = tm;
    staff.value = us;
    products.value = pr;
    syncFormsFromLoaded();

    if (!preserveStep && onb.onboarding_current_step) {
      const match = STEPS.find((s) => s.key === onb.onboarding_current_step);
      if (match) currentStep.value = match.key;
    }
  } catch (err) {
    handleError(err, 'Failed to load onboarding state.');
  } finally {
    loading.value = false;
  }
}

async function selectStep(step: StepKey): Promise<void> {
  currentStep.value = step;
  errorMessage.value = null;
  try {
    onboarding.value = await onboardingApi.updateState({ current_step: step });
  } catch {
    // non-fatal navigation autosave
  }
}

async function advanceAfterStep(step: StepKey): Promise<void> {
  const next = nextStepKey(step);
  const existing = onboarding.value?.onboarding_completed_steps ?? [];
  const updatedCompleted = existing.includes(step) ? existing : [...existing, step];
  onboarding.value = await onboardingApi.updateState({
    current_step: next,
    completed_steps: updatedCompleted,
  });
  currentStep.value = next;
}

async function saveBusinessProfile(): Promise<void> {
  busy.value = true;
  errorMessage.value = null;
  statusBanner.value = null;
  try {
    settings.value = await tenantSettingsApi.update({
      name: businessForm.name.trim(),
      business_type: businessForm.business_type,
      tin: businessForm.tin.trim() || null,
      contact_email: businessForm.contact_email.trim() || null,
      contact_phone: businessForm.contact_phone.trim() || null,
    });
    await advanceAfterStep('business_profile');
    statusBanner.value = 'Business profile saved.';
  } catch (err) {
    handleError(err, 'Unable to save business profile.');
  } finally {
    busy.value = false;
  }
}

async function saveOperationsTax(): Promise<void> {
  busy.value = true;
  errorMessage.value = null;
  statusBanner.value = null;
  try {
    settings.value = await tenantSettingsApi.update({
      prices_include_tax: opsForm.prices_include_tax,
      default_tax_config_id: opsForm.default_tax_config_id || undefined,
      receipt_footer: opsForm.receipt_footer.trim() || null,
      allow_momo_supervisor_override: opsForm.allow_momo_supervisor_override,
    });
    await advanceAfterStep('operations_tax');
    statusBanner.value = 'Tax & operations settings saved.';
  } catch (err) {
    handleError(err, 'Unable to save operations settings.');
  } finally {
    busy.value = false;
  }
}

async function handleCreateBranch(): Promise<void> {
  busy.value = true;
  errorMessage.value = null;
  statusBanner.value = null;
  try {
    await orgStaffApi.createBranch({
      code: branchForm.code.trim().toUpperCase(),
      name: branchForm.name.trim(),
      address: branchForm.address.trim() || undefined,
      phone: branchForm.phone.trim() || undefined,
    });
    branchForm.code = '';
    branchForm.name = '';
    branchForm.address = '';
    await loadAll(true);
    statusBanner.value = 'Branch created.';
  } catch (err) {
    handleError(err, 'Unable to create branch.');
  } finally {
    busy.value = false;
  }
}

async function handleCreateRegisterAndTerminal(): Promise<void> {
  busy.value = true;
  errorMessage.value = null;
  statusBanner.value = null;
  try {
    const branchId = terminalForm.branch_id || registerForm.branch_id || branches.value[0]?.id;
    if (!branchId) {
      errorMessage.value = 'Create a branch first before adding a register or terminal.';
      return;
    }
    let regId = terminalForm.register_id;
    if (!regId) {
      const reg = await orgStaffApi.createRegister({
        branch_id: branchId,
        code: registerForm.code.trim().toUpperCase(),
        name: registerForm.name.trim(),
      });
      regId = reg.id;
    }
    const created = await orgStaffApi.registerTerminal({
      branch_id: branchId,
      register_id: regId,
      terminal_code: terminalForm.terminal_code.trim().toUpperCase(),
      device_name: terminalForm.device_name.trim() || undefined,
    });
    await loadAll(true);
    await handleIssuePairingCode(created.terminal_id);
    statusBanner.value = 'Register & terminal ready. Use the pairing code on Esisama Desktop POS.';
  } catch (err) {
    handleError(err, 'Unable to provision register & terminal.');
  } finally {
    busy.value = false;
  }
}

async function handleIssuePairingCode(terminalId: string): Promise<void> {
  busy.value = true;
  errorMessage.value = null;
  try {
    const issued = await orgStaffApi.issuePairingCode(terminalId);
    activePairingCode.value = issued;
    const diff = Math.max(
      0,
      Math.floor((Date.parse(issued.expires_at_utc) - Date.now()) / 1000),
    );
    pairingRemainingSeconds.value = diff;
    statusBanner.value = `Pairing code ${issued.pairing_code} generated for ${issued.terminal_code}.`;
  } catch (err) {
    handleError(err, 'Unable to issue pairing code.');
  } finally {
    busy.value = false;
  }
}

async function copyPairingCode(): Promise<void> {
  if (!activePairingCode.value) return;
  await navigator.clipboard?.writeText(activePairingCode.value.pairing_code);
  statusBanner.value = 'Pairing code copied to clipboard.';
}

async function handleCreateStaff(): Promise<void> {
  busy.value = true;
  errorMessage.value = null;
  statusBanner.value = null;
  try {
    await orgStaffApi.createUser({
      full_name: staffForm.full_name.trim(),
      email: staffForm.email.trim(),
      phone: staffForm.phone.trim() || undefined,
      password: staffForm.password,
      role: staffForm.role,
      branch_id: staffForm.branch_id || null,
      pin: staffForm.pin.trim() || undefined,
    });
    staffForm.full_name = '';
    staffForm.email = '';
    staffForm.phone = '';
    staffForm.password = '';
    staffForm.pin = '';
    await loadAll(true);
    statusBanner.value = 'Team member added and POS PIN configured.';
  } catch (err) {
    handleError(err, 'Unable to add staff member.');
  } finally {
    busy.value = false;
  }
}

async function handleSetStaffPin(userId: string): Promise<void> {
  const pin = window.prompt('Enter 4–6 digit POS PIN for this user:');
  if (!pin) return;
  busy.value = true;
  errorMessage.value = null;
  try {
    await orgStaffApi.patchUser(userId, { pin: pin.trim() });
    await loadAll(true);
    statusBanner.value = 'POS PIN updated.';
  } catch (err) {
    handleError(err, 'Failed to set POS PIN.');
  } finally {
    busy.value = false;
  }
}

async function handleCreateManualProduct(): Promise<void> {
  busy.value = true;
  errorMessage.value = null;
  statusBanner.value = null;
  try {
    await catalogueApi.createProduct({
      name: manualProduct.name.trim(),
      sku: manualProduct.sku.trim().toUpperCase(),
      unit_price: manualProduct.unit_price.trim(),
      tax_class: manualProduct.tax_class,
      track_inventory: manualProduct.track_inventory,
      barcodes: manualProduct.barcode.trim() ? [manualProduct.barcode.trim()] : [],
      status: 'active',
    });
    manualProduct.name = '';
    manualProduct.sku = '';
    manualProduct.unit_price = '';
    manualProduct.barcode = '';
    await loadAll(true);
    statusBanner.value = 'Product added to catalogue.';
  } catch (err) {
    handleError(err, 'Unable to add product.');
  } finally {
    busy.value = false;
  }
}

function triggerCsvDownload(filename: string, content: string): void {
  const blob = new Blob([content], { type: 'text/csv;charset=utf-8' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

async function handleDownloadTemplate(): Promise<void> {
  try {
    const csv = await catalogueImportApi.downloadTemplate();
    triggerCsvDownload('esisama-products-template.csv', csv);
  } catch (err) {
    handleError(err, 'Unable to download CSV template.');
  }
}

async function handleCsvFileSelected(event: Event): Promise<void> {
  const input = event.target as HTMLInputElement;
  const file = input.files?.[0];
  if (!file) return;
  csvFilename.value = file.name;
  csvText.value = await file.text();
  csvPreview.value = null;
  csvCommitted.value = null;
}

async function handlePreviewCsv(): Promise<void> {
  if (!csvText.value.trim()) {
    errorMessage.value = 'Upload or paste CSV product rows before previewing.';
    return;
  }
  busy.value = true;
  errorMessage.value = null;
  csvCommitted.value = null;
  try {
    csvPreview.value = await catalogueImportApi.preview({
      csv_text: csvText.value,
      filename: csvFilename.value,
      branch_id: stockForm.branch_id || branches.value[0]?.id || null,
    });
  } catch (err) {
    handleError(err, 'CSV preview validation failed.');
  } finally {
    busy.value = false;
  }
}

async function handleDownloadErrorsCsv(): Promise<void> {
  if (!csvPreview.value) return;
  try {
    const text = await catalogueImportApi.downloadErrorsCsv(csvPreview.value.batch_id);
    triggerCsvDownload(`esisama-import-errors-${csvPreview.value.batch_id}.csv`, text);
  } catch (err) {
    handleError(err, 'Failed to download import error report.');
  }
}

async function handleCommitCsv(): Promise<void> {
  if (!csvPreview.value) return;
  busy.value = true;
  errorMessage.value = null;
  try {
    csvCommitted.value = await catalogueImportApi.commit({
      batch_id: csvPreview.value.batch_id,
      payload_sha256: csvPreview.value.payload_sha256,
      branch_id: stockForm.branch_id || branches.value[0]?.id || null,
    });
    await loadAll(true);
    statusBanner.value = `Imported ${csvCommitted.value.summary.imported_count ?? 0} product(s) atomically.`;
  } catch (err) {
    handleError(err, 'CSV import commit failed.');
  } finally {
    busy.value = false;
  }
}

async function toggleInventoryTracking(enabled: boolean): Promise<void> {
  busy.value = true;
  errorMessage.value = null;
  try {
    onboarding.value = await onboardingApi.updateState({ inventory_tracking_enabled: enabled });
    if (settings.value) settings.value.inventory_tracking_enabled = enabled;
    statusBanner.value = enabled
      ? 'Inventory tracking enabled — add opening stock below.'
      : 'Inventory tracking opted out — opening stock step marked ready.';
  } catch (err) {
    handleError(err, 'Unable to update inventory tracking preference.');
  } finally {
    busy.value = false;
  }
}

async function handleRecordOpeningStock(): Promise<void> {
  busy.value = true;
  errorMessage.value = null;
  statusBanner.value = null;
  try {
    await inventoryApi.createMovement({
      branch_id: stockForm.branch_id || branches.value[0]?.id || '',
      variant_id: stockForm.variant_id || products.value[0]?.variant_id || '',
      movement_type: 'RESTOCK',
      quantity_delta: stockForm.quantity_delta.trim(),
      reason_code: stockForm.reason_code,
      notes: stockForm.notes.trim() || undefined,
    });
    await loadAll(true);
    statusBanner.value = 'Opening stock recorded.';
  } catch (err) {
    handleError(err, 'Unable to record opening stock.');
  } finally {
    busy.value = false;
  }
}

async function handleCompleteOnboarding(): Promise<void> {
  busy.value = true;
  errorMessage.value = null;
  try {
    const res = await onboardingApi.updateState({ mark_complete: true });
    onboarding.value = res;
    auth.setOnboardingStatus(res.onboarding_status);
    await router.push({ name: 'dashboard' });
  } catch (err) {
    handleError(err, 'Shop readiness checks are not complete yet.');
  } finally {
    busy.value = false;
  }
}

onMounted(async () => {
  await loadAll(false);
  countdownTimer = setInterval(() => {
    if (pairingRemainingSeconds.value > 0) {
      pairingRemainingSeconds.value -= 1;
    }
  }, 1000);
});

onUnmounted(() => {
  if (countdownTimer) clearInterval(countdownTimer);
});

function formatCountdown(secs: number): string {
  const m = Math.floor(secs / 60);
  const s = secs % 60;
  return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
}
</script>

<template>
  <div class="space-y-6">
    <div class="flex flex-wrap items-center justify-between gap-4">
      <div>
        <div class="flex items-center gap-2.5">
          <h1 class="text-xl font-bold tracking-tight">Esisama — Business setup</h1>
          <span class="rounded-full border border-emerald-500/40 bg-emerald-500/10 px-2.5 py-0.5 text-[11px] font-semibold text-emerald-700 dark:text-emerald-300">
            14-day free trial
          </span>
        </div>
        <p class="mt-0.5 text-xs text-esisama-muted">
          Your progress is saved automatically. Readiness checks reflect live database records.
        </p>
      </div>
      <div class="flex items-center gap-2">
        <button
          type="button"
          class="inline-flex items-center gap-1.5 rounded-lg border border-esisama-border bg-esisama-surface px-3 py-1.5 text-xs font-semibold hover:border-esisama-emerald"
          @click="loadAll(true)"
        >
          <RefreshCw class="h-3.5 w-3.5" />
          <span>Refresh status</span>
        </button>
        <button
          type="button"
          class="rounded-lg border border-esisama-border bg-esisama-surface px-3 py-1.5 text-xs font-semibold text-esisama-muted hover:text-esisama-text"
          @click="router.push({ name: 'dashboard' })"
        >
          Save &amp; finish later
        </button>
      </div>
    </div>

    <div
      v-if="errorMessage"
      role="alert"
      class="rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-xs font-semibold text-red-700 dark:text-red-300"
    >
      {{ errorMessage }}
    </div>

    <div
      v-if="statusBanner"
      class="rounded-lg border border-emerald-500/40 bg-emerald-500/10 p-3 text-xs font-semibold text-emerald-800 dark:text-emerald-200"
    >
      {{ statusBanner }}
    </div>

    <div v-if="loading" class="h-64 animate-pulse rounded-esisama bg-esisama-surface" />

    <div v-else class="grid gap-6 lg:grid-cols-12">
      <!-- Left Progress Rail -->
      <aside class="lg:col-span-4 rounded-esisama border border-esisama-border bg-esisama-surface p-4 shadow-sm">
        <div class="mb-3 flex items-center justify-between border-b border-esisama-border pb-3">
          <span class="text-xs font-bold uppercase tracking-wider text-esisama-muted">
            Your setup progress
          </span>
          <span class="text-xs font-bold text-esisama-emerald" data-testid="onboarding-progress-count">
            {{ completedCount }} of {{ STEPS.length }} completed
          </span>
        </div>

        <nav class="space-y-1.5" aria-label="Onboarding Steps">
          <button
            v-for="step in STEPS"
            :key="step.key"
            type="button"
            class="flex w-full items-start gap-3 rounded-lg border px-3 py-2.5 text-left transition-colors"
            :class="
              currentStep === step.key
                ? 'border-esisama-emerald bg-emerald-500/10'
                : 'border-transparent hover:bg-esisama-surface-alt'
            "
            @click="selectStep(step.key)"
          >
            <CheckCircle2
              v-if="stepIsDone(step.key)"
              class="mt-0.5 h-4 w-4 shrink-0 text-esisama-emerald"
            />
            <Circle
              v-else
              class="mt-0.5 h-4 w-4 shrink-0"
              :class="currentStep === step.key ? 'text-esisama-emerald' : 'text-esisama-muted'"
            />
            <div class="min-w-0 flex-1">
              <div class="flex items-center justify-between gap-2">
                <span class="text-xs font-bold text-esisama-text">{{ step.title }}</span>
                <span class="font-mono text-[10px] text-esisama-muted">
                  {{ stepIsDone(step.key) ? 'Done' : currentStep === step.key ? 'Current' : step.num }}
                </span>
              </div>
              <p class="truncate text-[11px] text-esisama-muted">{{ step.subtitle }}</p>
            </div>
          </button>
        </nav>
      </aside>

      <!-- Active Step Content -->
      <section class="lg:col-span-8 rounded-esisama border border-esisama-border bg-esisama-surface p-6 shadow-sm">
        <!-- STEP 1: BUSINESS PROFILE -->
        <form v-if="currentStep === 'business_profile'" class="space-y-4" @submit.prevent="saveBusinessProfile">
          <div class="flex items-center gap-2 border-b border-esisama-border pb-3">
            <Store class="h-5 w-5 text-esisama-emerald" />
            <div>
              <h2 class="text-base font-bold">01 · Business profile</h2>
              <p class="text-xs text-esisama-muted">Confirm your shop details and Ghana TIN.</p>
            </div>
          </div>

          <div class="grid gap-4 sm:grid-cols-2 text-xs">
            <div class="sm:col-span-2">
              <label class="block font-semibold">Business Name</label>
              <input
                v-model="businessForm.name"
                required
                class="mt-1 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2 text-sm"
              />
            </div>
            <div>
              <label class="block font-semibold">Business Type</label>
              <select
                v-model="businessForm.business_type"
                class="mt-1 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2 text-sm"
              >
                <option value="general_retail">General Retail</option>
                <option value="supermarket">Supermarket</option>
                <option value="pharmacy">Pharmacy</option>
                <option value="hardware">Hardware</option>
                <option value="boutique">Boutique</option>
                <option value="other">Other</option>
              </select>
            </div>
            <div>
              <label class="block font-semibold">Ghana TIN (GRA e-VAT)</label>
              <input
                v-model="businessForm.tin"
                placeholder="C00XXXXXXXX"
                class="mt-1 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2 font-mono text-sm"
              />
            </div>
            <div>
              <label class="block font-semibold">Contact Email</label>
              <input
                v-model="businessForm.contact_email"
                type="email"
                class="mt-1 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2 text-sm"
              />
            </div>
            <div>
              <label class="block font-semibold">Contact Phone</label>
              <input
                v-model="businessForm.contact_phone"
                type="tel"
                class="mt-1 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2 text-sm"
              />
            </div>
          </div>

          <div class="flex justify-end pt-2">
            <button
              type="submit"
              :disabled="busy"
              class="rounded-lg bg-esisama-emerald px-4 py-2 text-xs font-semibold text-white hover:bg-esisama-emerald-hover"
            >
              Save &amp; Continue
            </button>
          </div>
        </form>

        <!-- STEP 2: OPERATIONS & TAX -->
        <form v-else-if="currentStep === 'operations_tax'" class="space-y-4" @submit.prevent="saveOperationsTax">
          <div class="border-b border-esisama-border pb-3">
            <h2 class="text-base font-bold">02 · Operations &amp; tax</h2>
            <p class="text-xs text-esisama-muted">Configure GHS pricing, Ghana Act 1151 levies, and receipt footer.</p>
          </div>

          <div class="grid gap-4 sm:grid-cols-2 text-xs">
            <div>
              <label class="block font-semibold">Store Currency</label>
              <input
                :value="settings?.currency_code ?? 'GHS'"
                disabled
                class="mt-1 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2 font-mono text-sm opacity-75"
              />
            </div>
            <div>
              <label class="block font-semibold">Tax Schedule</label>
              <select
                v-model="opsForm.default_tax_config_id"
                class="mt-1 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2 text-sm"
              >
                <option v-for="tc in taxConfigs" :key="tc.id" :value="tc.id">
                  {{ tc.name }} ({{ tc.code }})
                </option>
              </select>
            </div>
            <div class="sm:col-span-2 flex items-center gap-2 rounded-lg border border-esisama-border bg-esisama-surface-alt p-3">
              <input id="ops-tax-incl" v-model="opsForm.prices_include_tax" type="checkbox" />
              <label for="ops-tax-incl" class="font-medium">
                Shelf prices include VAT (15%), NHIL (2.5%) &amp; GETFund (2.5%)
              </label>
            </div>
            <div class="sm:col-span-2 flex items-center gap-2 rounded-lg border border-esisama-border bg-esisama-surface-alt p-3">
              <input id="ops-momo-override" v-model="opsForm.allow_momo_supervisor_override" type="checkbox" />
              <label for="ops-momo-override" class="font-medium">
                Allow supervisor PIN override on timed-out Mobile Money confirmations
              </label>
            </div>
            <div class="sm:col-span-2">
              <label class="block font-semibold">Receipt Footer Message</label>
              <input
                v-model="opsForm.receipt_footer"
                maxlength="500"
                class="mt-1 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2 text-sm"
              />
            </div>
          </div>

          <div class="flex justify-end pt-2">
            <button
              type="submit"
              :disabled="busy"
              class="rounded-lg bg-esisama-emerald px-4 py-2 text-xs font-semibold text-white hover:bg-esisama-emerald-hover"
            >
              Save &amp; Continue
            </button>
          </div>
        </form>

        <!-- STEP 3: FIRST BRANCH -->
        <div v-else-if="currentStep === 'first_branch'" class="space-y-4">
          <div class="border-b border-esisama-border pb-3">
            <h2 class="text-base font-bold">03 · First branch</h2>
            <p class="text-xs text-esisama-muted">Add your primary shop location.</p>
          </div>

          <div v-if="branches.length > 0" class="space-y-2">
            <div
              v-for="b in branches"
              :key="b.id"
              class="flex items-center justify-between rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2 text-xs"
            >
              <div>
                <span class="font-mono font-bold">{{ b.code }}</span>
                <span class="ml-2 font-semibold">{{ b.name }}</span>
                <span v-if="b.address" class="ml-2 text-esisama-muted">{{ b.address }}</span>
              </div>
              <StatusBadge tone="success" label="Active" />
            </div>
          </div>

          <form class="grid gap-3 sm:grid-cols-2 text-xs" @submit.prevent="handleCreateBranch">
            <div>
              <label class="block font-semibold">Branch Code</label>
              <input
                v-model="branchForm.code"
                required
                placeholder="ACC01"
                class="mt-1 w-full rounded border border-esisama-border bg-esisama-surface-alt px-3 py-1.5 font-mono uppercase"
              />
            </div>
            <div>
              <label class="block font-semibold">Branch Name</label>
              <input
                v-model="branchForm.name"
                required
                placeholder="Accra Main Branch"
                class="mt-1 w-full rounded border border-esisama-border bg-esisama-surface-alt px-3 py-1.5"
              />
            </div>
            <div>
              <label class="block font-semibold">Location / Address</label>
              <input
                v-model="branchForm.address"
                placeholder="Oxford Street, Osu"
                class="mt-1 w-full rounded border border-esisama-border bg-esisama-surface-alt px-3 py-1.5"
              />
            </div>
            <div>
              <label class="block font-semibold">Phone</label>
              <input
                v-model="branchForm.phone"
                placeholder="+233 30..."
                class="mt-1 w-full rounded border border-esisama-border bg-esisama-surface-alt px-3 py-1.5"
              />
            </div>
            <div class="sm:col-span-2 flex items-center justify-between pt-1">
              <button
                type="submit"
                :disabled="busy"
                class="inline-flex items-center gap-1.5 rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2 font-semibold hover:border-esisama-emerald"
              >
                <Plus class="h-3.5 w-3.5" />
                <span>Add Branch</span>
              </button>
              <button
                type="button"
                :disabled="!stepIsDone('first_branch')"
                class="rounded-lg bg-esisama-emerald px-4 py-2 font-semibold text-white disabled:opacity-50"
                @click="advanceAfterStep('first_branch')"
              >
                Continue to Terminal Setup
              </button>
            </div>
          </form>
        </div>

        <!-- STEP 4: REGISTER & TERMINAL -->
        <div v-else-if="currentStep === 'register_terminal'" class="space-y-4">
          <div class="flex items-center gap-2 border-b border-esisama-border pb-3">
            <Terminal class="h-5 w-5 text-esisama-emerald" />
            <div>
              <h2 class="text-base font-bold">04 · Register &amp; terminal pairing</h2>
              <p class="text-xs text-esisama-muted">
                Provision a register &amp; terminal, then pair your Esisama Desktop POS using a single-use code.
              </p>
            </div>
          </div>

          <div
            v-if="activePairingCode"
            data-testid="pairing-code-banner"
            class="rounded-xl border border-emerald-500/40 bg-emerald-500/10 p-4 text-xs"
          >
            <div class="flex flex-wrap items-center justify-between gap-2">
              <div>
                <p class="font-bold text-emerald-800 dark:text-emerald-200">
                  Single-Use Desktop Pairing Code ({{ activePairingCode.terminal_code }})
                </p>
                <p class="mt-1 font-mono text-lg font-black tracking-wider" data-testid="pairing-code-value">
                  {{ activePairingCode.pairing_code }}
                </p>
                <p class="mt-1 text-[11px] text-esisama-muted">
                  Expires in {{ formatCountdown(pairingRemainingSeconds) }} · Enter this in Desktop POS Terminal Activation.
                </p>
              </div>
              <div class="flex gap-2">
                <button
                  type="button"
                  class="inline-flex items-center gap-1 rounded border border-esisama-border bg-esisama-surface px-2.5 py-1.5 font-semibold"
                  @click="copyPairingCode"
                >
                  <Copy class="h-3.5 w-3.5" />
                  <span>Copy</span>
                </button>
                <button
                  type="button"
                  class="rounded border border-esisama-emerald px-2.5 py-1.5 font-semibold text-esisama-emerald"
                  @click="loadAll(true)"
                >
                  Check Paired Status
                </button>
              </div>
            </div>
          </div>

          <div v-if="terminals.length > 0" class="space-y-2 text-xs">
            <div
              v-for="tm in terminals"
              :key="tm.id"
              class="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2"
            >
              <div>
                <span class="font-mono font-bold">{{ tm.code }}</span>
                <span class="ml-2">{{ tm.device_name || 'Till Device' }}</span>
              </div>
              <div class="flex items-center gap-2">
                <StatusBadge
                  :tone="tm.paired_at_utc ? 'success' : 'warning'"
                  :label="tm.paired_at_utc ? 'Paired' : 'Awaiting pairing'"
                />
                <button
                  type="button"
                  class="inline-flex items-center gap-1 rounded border border-esisama-border bg-esisama-surface px-2 py-1 text-[11px] font-semibold hover:border-esisama-emerald"
                  @click="handleIssuePairingCode(tm.id)"
                >
                  <KeyRound class="h-3 w-3" />
                  <span>Generate Pairing Code</span>
                </button>
              </div>
            </div>
          </div>

          <form class="grid gap-3 sm:grid-cols-2 text-xs" @submit.prevent="handleCreateRegisterAndTerminal">
            <div>
              <label class="block font-semibold">Branch</label>
              <select
                v-model="terminalForm.branch_id"
                class="mt-1 w-full rounded border border-esisama-border bg-esisama-surface-alt px-2.5 py-1.5"
              >
                <option v-for="b in branches" :key="b.id" :value="b.id">
                  {{ b.code }} — {{ b.name }}
                </option>
              </select>
            </div>
            <div>
              <label class="block font-semibold">Register (or create REG-01)</label>
              <select
                v-model="terminalForm.register_id"
                class="mt-1 w-full rounded border border-esisama-border bg-esisama-surface-alt px-2.5 py-1.5"
              >
                <option value="">Create new register ({{ registerForm.code }})</option>
                <option v-for="r in registers" :key="r.id" :value="r.id">
                  {{ r.code }} — {{ r.name }}
                </option>
              </select>
            </div>
            <div>
              <label class="block font-semibold">Terminal Code</label>
              <input
                v-model="terminalForm.terminal_code"
                required
                placeholder="T01"
                class="mt-1 w-full rounded border border-esisama-border bg-esisama-surface-alt px-3 py-1.5 font-mono uppercase"
              />
            </div>
            <div>
              <label class="block font-semibold">Device Name</label>
              <input
                v-model="terminalForm.device_name"
                placeholder="Front Counter Windows PC"
                class="mt-1 w-full rounded border border-esisama-border bg-esisama-surface-alt px-3 py-1.5"
              />
            </div>
            <div class="sm:col-span-2 flex items-center justify-between pt-1">
              <button
                type="submit"
                :disabled="busy"
                class="inline-flex items-center gap-1.5 rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2 font-semibold hover:border-esisama-emerald"
              >
                <Plus class="h-3.5 w-3.5" />
                <span>Create Terminal &amp; Code</span>
              </button>
              <button
                type="button"
                class="rounded-lg bg-esisama-emerald px-4 py-2 font-semibold text-white"
                @click="advanceAfterStep('register_terminal')"
              >
                Continue to Team Setup
              </button>
            </div>
          </form>
        </div>

        <!-- STEP 5: TEAM SETUP -->
        <div v-else-if="currentStep === 'team_setup'" class="space-y-4">
          <div class="flex items-center gap-2 border-b border-esisama-border pb-3">
            <Users class="h-5 w-5 text-esisama-emerald" />
            <div>
              <h2 class="text-base font-bold">05 · Your team</h2>
              <p class="text-xs text-esisama-muted">
                Ensure at least one team member or owner has a 4–6 digit POS PIN for offline terminal login.
              </p>
            </div>
          </div>

          <div class="space-y-2 text-xs">
            <div
              v-for="m in staff"
              :key="m.membership_id"
              class="flex items-center justify-between rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2"
            >
              <div>
                <span class="font-semibold">{{ m.full_name }}</span>
                <span class="ml-2 text-esisama-muted">{{ m.email }} · {{ m.roles.join(', ') }}</span>
              </div>
              <div class="flex items-center gap-2">
                <StatusBadge
                  :tone="m.has_pin ? 'success' : 'warning'"
                  :label="m.has_pin ? 'PIN Set' : 'No PIN'"
                />
                <button
                  type="button"
                  class="rounded border border-esisama-border bg-esisama-surface px-2 py-1 text-[11px] font-semibold"
                  @click="handleSetStaffPin(m.user_id)"
                >
                  {{ m.has_pin ? 'Change PIN' : 'Set PIN' }}
                </button>
              </div>
            </div>
          </div>

          <form class="grid gap-3 sm:grid-cols-2 text-xs border-t border-esisama-border pt-4" @submit.prevent="handleCreateStaff">
            <div>
              <label class="block font-semibold">Full Name</label>
              <input
                v-model="staffForm.full_name"
                required
                placeholder="Ama Serwaa"
                class="mt-1 w-full rounded border border-esisama-border bg-esisama-surface-alt px-3 py-1.5"
              />
            </div>
            <div>
              <label class="block font-semibold">Email</label>
              <input
                v-model="staffForm.email"
                type="email"
                required
                placeholder="ama@myshop.gh"
                class="mt-1 w-full rounded border border-esisama-border bg-esisama-surface-alt px-3 py-1.5"
              />
            </div>
            <div>
              <label class="block font-semibold">Role</label>
              <select
                v-model="staffForm.role"
                class="mt-1 w-full rounded border border-esisama-border bg-esisama-surface-alt px-2.5 py-1.5"
              >
                <option value="cashier">Cashier</option>
                <option value="supervisor">Supervisor</option>
                <option value="manager">Manager</option>
              </select>
            </div>
            <div>
              <label class="block font-semibold">POS PIN (4–6 digits)</label>
              <input
                v-model="staffForm.pin"
                required
                pattern="\d{4,6}"
                placeholder="2468"
                class="mt-1 w-full rounded border border-esisama-border bg-esisama-surface-alt px-3 py-1.5 font-mono"
              />
            </div>
            <div class="sm:col-span-2">
              <label class="block font-semibold">Web Password (min 8 chars)</label>
              <input
                v-model="staffForm.password"
                type="password"
                required
                minlength="8"
                class="mt-1 w-full rounded border border-esisama-border bg-esisama-surface-alt px-3 py-1.5"
              />
            </div>
            <div class="sm:col-span-2 flex items-center justify-between pt-1">
              <button
                type="submit"
                :disabled="busy"
                class="inline-flex items-center gap-1.5 rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2 font-semibold hover:border-esisama-emerald"
              >
                <Plus class="h-3.5 w-3.5" />
                <span>Add Team Member</span>
              </button>
              <button
                type="button"
                :disabled="!stepIsDone('team_setup')"
                class="rounded-lg bg-esisama-emerald px-4 py-2 font-semibold text-white disabled:opacity-50"
                @click="advanceAfterStep('team_setup')"
              >
                Continue to Products
              </button>
            </div>
          </form>
        </div>

        <!-- STEP 6: PRODUCTS (CSV BULK IMPORT + MANUAL) -->
        <div v-else-if="currentStep === 'products_setup'" class="space-y-4">
          <div class="flex flex-wrap items-center justify-between gap-2 border-b border-esisama-border pb-3">
            <div class="flex items-center gap-2">
              <FileSpreadsheet class="h-5 w-5 text-esisama-emerald" />
              <div>
                <h2 class="text-base font-bold">06 · Products ({{ products.length }} active)</h2>
                <p class="text-xs text-esisama-muted">
                  Bulk-import products via validated CSV preview + atomic commit, or add items manually.
                </p>
              </div>
            </div>
            <div class="flex gap-1 rounded-lg border border-esisama-border bg-esisama-surface-alt p-1 text-xs">
              <button
                type="button"
                class="rounded px-2.5 py-1 font-semibold"
                :class="productMode === 'csv' ? 'bg-esisama-emerald text-white' : 'text-esisama-muted'"
                @click="productMode = 'csv'"
              >
                CSV Import
              </button>
              <button
                type="button"
                class="rounded px-2.5 py-1 font-semibold"
                :class="productMode === 'manual' ? 'bg-esisama-emerald text-white' : 'text-esisama-muted'"
                @click="productMode = 'manual'"
              >
                Manual Add
              </button>
            </div>
          </div>

          <div v-if="productMode === 'csv'" class="space-y-3 text-xs">
            <div class="flex flex-wrap items-center justify-between gap-2">
              <button
                type="button"
                class="inline-flex items-center gap-1.5 rounded border border-esisama-border bg-esisama-surface-alt px-3 py-1.5 font-semibold hover:border-esisama-emerald"
                @click="handleDownloadTemplate"
              >
                <Download class="h-3.5 w-3.5" />
                <span>Download CSV Template</span>
              </button>
              <label class="inline-flex cursor-pointer items-center gap-1.5 rounded border border-esisama-border bg-esisama-surface-alt px-3 py-1.5 font-semibold hover:border-esisama-emerald">
                <Upload class="h-3.5 w-3.5" />
                <span>Upload CSV File</span>
                <input type="file" accept=".csv,text/csv" class="hidden" @change="handleCsvFileSelected" />
              </label>
            </div>

            <div>
              <label for="onboarding-csv-textarea" class="block font-semibold">
                CSV Content (`sku,name,variant_name,category,barcode,unit_price,cost_price,tax_class,track_inventory,opening_stock`)
              </label>
              <textarea
                id="onboarding-csv-textarea"
                v-model="csvText"
                rows="5"
                placeholder="sku,name,unit_price,tax_class&#10;RICE-5KG,Jasmine Rice 5kg,120.00,standard"
                class="mt-1 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt p-2.5 font-mono text-[11px]"
              />
            </div>

            <div class="flex flex-wrap items-center gap-2">
              <button
                type="button"
                data-testid="csv-preview-btn"
                :disabled="busy"
                class="rounded-lg border border-esisama-emerald px-3 py-1.5 font-semibold text-esisama-emerald hover:bg-emerald-500/10"
                @click="handlePreviewCsv"
              >
                Preview &amp; Validate CSV
              </button>
              <button
                v-if="csvPreview && csvPreview.summary.valid_count > 0"
                type="button"
                data-testid="csv-commit-btn"
                :disabled="busy"
                class="rounded-lg bg-esisama-emerald px-3 py-1.5 font-semibold text-white hover:bg-esisama-emerald-hover"
                @click="handleCommitCsv"
              >
                Commit {{ csvPreview.summary.valid_count }} Valid Row(s)
              </button>
              <button
                v-if="csvPreview && csvPreview.summary.error_count > 0"
                type="button"
                class="inline-flex items-center gap-1 rounded border border-red-500/40 px-2.5 py-1.5 font-semibold text-esisama-danger"
                @click="handleDownloadErrorsCsv"
              >
                <Download class="h-3.5 w-3.5" />
                <span>Error Report CSV</span>
              </button>
            </div>

            <div
              v-if="csvPreview"
              data-testid="csv-preview-summary"
              class="rounded-lg border border-esisama-border bg-esisama-surface-alt p-3 space-y-2"
            >
              <p class="font-semibold">
                Preview batch · {{ csvPreview.summary.total_rows }} total ·
                <span class="text-esisama-emerald">{{ csvPreview.summary.valid_count }} valid</span> ·
                <span class="text-esisama-danger">{{ csvPreview.summary.error_count }} invalid</span> ·
                <span>{{ csvPreview.summary.duplicate_count }} duplicate(s)</span>
              </p>
              <ul v-if="csvPreview.error_rows.length > 0" class="list-disc pl-5 text-esisama-danger">
                <li v-for="errRow in csvPreview.error_rows.slice(0, 5)" :key="errRow.row_number">
                  Row {{ errRow.row_number }} ({{ errRow.sku || 'no-sku' }}): {{ errRow.errors.join('; ') }}
                </li>
              </ul>
            </div>
          </div>

          <form v-else class="grid gap-3 sm:grid-cols-2 text-xs" @submit.prevent="handleCreateManualProduct">
            <div>
              <label class="block font-semibold">Product Name</label>
              <input
                v-model="manualProduct.name"
                required
                placeholder="Voltic Water 750ml"
                class="mt-1 w-full rounded border border-esisama-border bg-esisama-surface-alt px-3 py-1.5"
              />
            </div>
            <div>
              <label class="block font-semibold">SKU</label>
              <input
                v-model="manualProduct.sku"
                required
                placeholder="WATER-750"
                class="mt-1 w-full rounded border border-esisama-border bg-esisama-surface-alt px-3 py-1.5 font-mono uppercase"
              />
            </div>
            <div>
              <label class="block font-semibold">Unit Price (GHS)</label>
              <input
                v-model="manualProduct.unit_price"
                required
                placeholder="6.50"
                class="mt-1 w-full rounded border border-esisama-border bg-esisama-surface-alt px-3 py-1.5 font-mono"
              />
            </div>
            <div>
              <label class="block font-semibold">Tax Class</label>
              <select
                v-model="manualProduct.tax_class"
                class="mt-1 w-full rounded border border-esisama-border bg-esisama-surface-alt px-2.5 py-1.5"
              >
                <option value="standard">Standard (VAT+NHIL+GETFund)</option>
                <option value="zero-rate">Zero-rated</option>
                <option value="exempt">Exempt</option>
              </select>
            </div>
            <div class="sm:col-span-2 flex justify-start">
              <button
                type="submit"
                :disabled="busy"
                class="inline-flex items-center gap-1.5 rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2 font-semibold hover:border-esisama-emerald"
              >
                <Plus class="h-3.5 w-3.5" />
                <span>Save Product</span>
              </button>
            </div>
          </form>

          <div class="flex justify-end border-t border-esisama-border pt-3 text-xs">
            <button
              type="button"
              :disabled="!stepIsDone('products_setup')"
              class="rounded-lg bg-esisama-emerald px-4 py-2 font-semibold text-white disabled:opacity-50"
              @click="advanceAfterStep('products_setup')"
            >
              Continue to Opening Stock
            </button>
          </div>
        </div>

        <!-- STEP 7: OPENING STOCK -->
        <div v-else-if="currentStep === 'opening_stock'" class="space-y-4">
          <div class="flex items-center gap-2 border-b border-esisama-border pb-3">
            <PackagePlus class="h-5 w-5 text-esisama-emerald" />
            <div>
              <h2 class="text-base font-bold">07 · Opening stock</h2>
              <p class="text-xs text-esisama-muted">
                Record starting stock quantities or explicitly opt out if your shop does not track inventory yet.
              </p>
            </div>
          </div>

          <div class="flex items-center justify-between rounded-lg border border-esisama-border bg-esisama-surface-alt p-3 text-xs">
            <div>
              <p class="font-semibold">Track inventory &amp; opening stock</p>
              <p class="text-[11px] text-esisama-muted">
                When enabled, at least one opening stock movement is required before Ready to Sell turns green.
              </p>
            </div>
            <button
              type="button"
              data-testid="toggle-inventory-tracking-btn"
              :disabled="busy"
              class="rounded-lg border px-3 py-1.5 font-semibold"
              :class="
                onboarding?.inventory_tracking_enabled
                  ? 'border-esisama-emerald bg-emerald-500/10 text-esisama-emerald'
                  : 'border-amber-500/40 bg-amber-500/10 text-amber-700 dark:text-amber-300'
              "
              @click="toggleInventoryTracking(!(onboarding?.inventory_tracking_enabled ?? true))"
            >
              {{ onboarding?.inventory_tracking_enabled ? 'Tracking Enabled (Click to Opt Out)' : 'Tracking Opted Out (Click to Enable)' }}
            </button>
          </div>

          <form
            v-if="onboarding?.inventory_tracking_enabled"
            class="grid gap-3 sm:grid-cols-3 text-xs"
            @submit.prevent="handleRecordOpeningStock"
          >
            <div>
              <label class="block font-semibold">Branch</label>
              <select
                v-model="stockForm.branch_id"
                class="mt-1 w-full rounded border border-esisama-border bg-esisama-surface-alt px-2.5 py-1.5"
              >
                <option v-for="b in branches" :key="b.id" :value="b.id">{{ b.code }}</option>
              </select>
            </div>
            <div>
              <label class="block font-semibold">Product</label>
              <select
                v-model="stockForm.variant_id"
                class="mt-1 w-full rounded border border-esisama-border bg-esisama-surface-alt px-2.5 py-1.5"
              >
                <option v-for="p in products" :key="p.variant_id" :value="p.variant_id">
                  {{ p.sku }} — {{ p.name }}
                </option>
              </select>
            </div>
            <div>
              <label class="block font-semibold">Opening Quantity</label>
              <input
                v-model="stockForm.quantity_delta"
                required
                class="mt-1 w-full rounded border border-esisama-border bg-esisama-surface-alt px-3 py-1.5 font-mono"
              />
            </div>
            <div class="sm:col-span-3">
              <button
                type="submit"
                :disabled="busy || products.length === 0 || branches.length === 0"
                class="rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2 font-semibold hover:border-esisama-emerald disabled:opacity-50"
              >
                Record Opening Stock
              </button>
            </div>
          </form>

          <div class="flex justify-end border-t border-esisama-border pt-3 text-xs">
            <button
              type="button"
              :disabled="!stepIsDone('opening_stock')"
              class="rounded-lg bg-esisama-emerald px-4 py-2 font-semibold text-white disabled:opacity-50"
              @click="advanceAfterStep('opening_stock')"
            >
              Review Ready-to-Sell Check
            </button>
          </div>
        </div>

        <!-- STEP 8: READY TO SELL -->
        <div v-else class="space-y-4">
          <div class="flex items-center justify-between border-b border-esisama-border pb-3">
            <div class="flex items-center gap-2">
              <ShieldCheck class="h-5 w-5 text-esisama-emerald" />
              <div>
                <h2 class="text-base font-bold">08 · Ready to sell</h2>
                <p class="text-xs text-esisama-muted">
                  Verified directly from live database records across your shop, terminals, staff, and catalogue.
                </p>
              </div>
            </div>
            <button
              type="button"
              data-testid="recheck-readiness-btn"
              class="inline-flex items-center gap-1 rounded border border-esisama-border px-2.5 py-1 text-xs font-semibold hover:border-esisama-emerald"
              @click="loadAll(true)"
            >
              <RefreshCw class="h-3.5 w-3.5" />
              <span>Re-check</span>
            </button>
          </div>

          <div v-if="onboarding" class="grid gap-2 sm:grid-cols-2 text-xs">
            <div
              v-for="item in [
                { label: 'Business profile completed', ok: onboarding.readiness.business_ready },
                { label: 'Currency & Ghana Act 1151 tax configured', ok: onboarding.readiness.operations_ready },
                { label: `Active branch (${onboarding.readiness.counts.branches})`, ok: onboarding.readiness.branch_ready },
                { label: `Terminal paired (${onboarding.readiness.counts.paired_terminals}/${onboarding.readiness.counts.terminals})`, ok: onboarding.readiness.terminal_paired },
                { label: `Terminal synced store data & staff (${onboarding.readiness.counts.synced_terminals}/${onboarding.readiness.counts.terminals})`, ok: onboarding.readiness.terminal_synced },
                { label: `Staff with POS PIN (${onboarding.readiness.counts.staff_with_pin})`, ok: onboarding.readiness.team_ready },
                { label: `Active products (${onboarding.readiness.counts.products})`, ok: onboarding.readiness.products_ready },
                { label: onboarding.inventory_tracking_enabled ? `Opening stock recorded (${onboarding.readiness.counts.stock_movements})` : 'Inventory tracking opted out', ok: onboarding.readiness.stock_ready },
              ]"
              :key="item.label"
              class="flex items-center gap-2 rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2"
            >
              <CheckCircle2 v-if="item.ok" class="h-4 w-4 shrink-0 text-esisama-emerald" />
              <AlertCircle v-else class="h-4 w-4 shrink-0 text-amber-500" />
              <span :class="item.ok ? 'font-medium' : 'text-esisama-muted'">{{ item.label }}</span>
            </div>
          </div>

          <div
            v-if="onboarding && !onboarding.readiness.ready_to_sell"
            class="rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-xs text-amber-800 dark:text-amber-200"
          >
            Complete all highlighted requirements above (including pairing and syncing a POS terminal) to unlock Go Live.
          </div>

          <div class="flex justify-end pt-2">
            <button
              type="button"
              data-testid="complete-onboarding-btn"
              :disabled="busy || !(onboarding?.readiness.ready_to_sell)"
              class="inline-flex items-center gap-2 rounded-lg bg-esisama-emerald px-5 py-2.5 text-xs font-semibold text-white hover:bg-esisama-emerald-hover disabled:opacity-50"
              @click="handleCompleteOnboarding"
            >
              <Sparkles class="h-4 w-4" />
              <span>Finish Setup &amp; Go to Dashboard</span>
            </button>
          </div>
        </div>
      </section>
    </div>
  </div>
</template>
