<script setup lang="ts">
import { computed } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { useQuery, useQueryClient } from '@tanstack/vue-query';
import {
  Activity,
  Boxes,
  Building2,
  CreditCard,
  LayoutDashboard,
  LogOut,
  Menu,
  Moon,
  Package,
  ReceiptText,
  Sparkles,
  Sun,
} from 'lucide-vue-next';
import { orgStaffApi } from '@/api/endpoints';
import { useAuthStore } from '@/stores/auth';
import { useUiStore } from '@/stores/ui';
import StatusBadge from '@/components/StatusBadge.vue';

const route = useRoute();
const router = useRouter();
const queryClient = useQueryClient();
const auth = useAuthStore();
const ui = useUiStore();

const { data: branchesData } = useQuery({
  queryKey: ['branches'],
  queryFn: () => orgStaffApi.listBranches(),
  enabled: computed(() => auth.isAuthenticated),
});

const branches = computed(() => branchesData.value ?? []);

interface NavItem {
  name: string;
  to: string;
  label: string;
  permission: string;
  icon: typeof LayoutDashboard;
}

const navItems: NavItem[] = [
  { name: 'dashboard', to: '/', label: 'Dashboard & Reports', permission: 'reports:view', icon: LayoutDashboard },
  { name: 'catalogue', to: '/catalogue', label: 'Catalogue & Pricing', permission: 'catalogue:manage', icon: Package },
  { name: 'inventory', to: '/inventory', label: 'Inventory Ledger', permission: 'inventory:adjust', icon: Boxes },
  { name: 'organisation', to: '/organisation', label: 'Branches & Staff', permission: 'users:manage', icon: Building2 },
  { name: 'sales', to: '/sales', label: 'Sales, MoMo & Audit', permission: 'reports:view', icon: ReceiptText },
  { name: 'sync', to: '/sync', label: 'Sync & Quarantine', permission: 'sync:manage', icon: Activity },
  { name: 'subscriptions', to: '/subscriptions', label: 'Billing & Entitlements', permission: 'subscriptions:manage', icon: CreditCard },
];

const visibleNavItems = computed(() => {
  const base = navItems.filter((item) => auth.hasPermission(item.permission));
  if (auth.onboardingStatus !== 'completed' && auth.hasPermission('settings:manage')) {
    return [
      {
        name: 'onboarding',
        to: '/onboarding',
        label: 'Setup Wizard',
        permission: 'settings:manage',
        icon: Sparkles,
      },
      ...base,
    ];
  }
  return base;
});

function onBranchChange(event: Event): void {
  const target = event.target as HTMLSelectElement;
  auth.setActiveBranchId(target.value || null);
}

async function handleLogout(): Promise<void> {
  await auth.logout();
  queryClient.clear();
  await router.push({ name: 'login' });
}
</script>

<template>
  <div class="flex min-h-screen flex-col bg-esisama-bg text-esisama-text">
    <!-- Demo Warning Banner (only shown when explicitly in preview simulation mode) -->
    <div
      v-if="auth.isDemoMode"
      class="border-b border-amber-500/40 bg-amber-500/15 px-4 py-1.5 text-center text-xs font-medium text-amber-800 dark:text-amber-200"
    >
      SIMULATED DEMO PREVIEW — Using in-memory mock data (no live FastAPI backend connected).
    </div>

    <!-- Top Context Header -->
    <header class="sticky top-0 z-30 flex flex-wrap items-center justify-between gap-3 border-b border-esisama-border bg-esisama-surface px-4 py-2.5 shadow-sm">
      <div class="flex items-center gap-3">
        <button
          type="button"
          class="rounded-lg border border-esisama-border p-1.5 text-esisama-muted hover:bg-esisama-surface-alt hover:text-esisama-text lg:hidden"
          aria-label="Toggle navigation"
          @click="ui.toggleSidebar"
        >
          <Menu class="h-4 w-4" />
        </button>

        <div class="flex items-center gap-2.5">
          <div class="flex h-8 w-8 items-center justify-center rounded-lg bg-esisama-emerald text-sm font-black text-white">
            E
          </div>
          <div>
            <div class="flex items-center gap-2">
              <span class="text-sm font-bold tracking-tight">Esisama Cloud</span>
              <StatusBadge tone="info" :label="auth.tenant?.currency_code ?? 'GHS'" />
            </div>
            <p class="text-xs text-esisama-muted">
              {{ auth.tenant?.name ?? 'Tenant Context' }}
              <span v-if="auth.tenant?.tin" class="ml-1 font-mono text-[11px]">
                · TIN {{ auth.tenant.tin }}
              </span>
            </p>
          </div>
        </div>
      </div>

      <div class="flex flex-wrap items-center gap-2.5">
        <label class="flex items-center gap-1.5 text-xs text-esisama-muted">
          <span class="hidden sm:inline font-medium">Branch:</span>
          <select
            aria-label="Active Branch Filter"
            :value="auth.activeBranchId ?? ''"
            class="rounded-lg border border-esisama-border bg-esisama-surface-alt px-2.5 py-1.5 text-xs font-medium text-esisama-text focus:border-esisama-emerald focus:outline-none"
            @change="onBranchChange"
          >
            <option value="">All Branches</option>
            <option v-for="branch in branches" :key="branch.id" :value="branch.id">
              {{ branch.code }} — {{ branch.name }}
            </option>
          </select>
        </label>

        <button
          type="button"
          class="rounded-lg border border-esisama-border bg-esisama-surface-alt p-1.5 text-esisama-muted hover:text-esisama-text"
          :aria-label="ui.theme === 'light' ? 'Switch to dark theme' : 'Switch to light theme'"
          @click="ui.toggleTheme"
        >
          <Moon v-if="ui.theme === 'light'" class="h-4 w-4" />
          <Sun v-else class="h-4 w-4" />
        </button>

        <div class="flex items-center gap-2 rounded-lg border border-esisama-border bg-esisama-surface-alt px-2.5 py-1">
          <div class="text-right">
            <p class="text-xs font-semibold leading-tight">{{ auth.user?.full_name }}</p>
            <p class="text-[10px] uppercase tracking-wider text-esisama-muted">{{ auth.role }}</p>
          </div>
          <button
            type="button"
            class="ml-1 rounded-md p-1 text-esisama-muted hover:bg-esisama-surface hover:text-esisama-danger"
            title="Sign out"
            aria-label="Sign out"
            @click="handleLogout"
          >
            <LogOut class="h-4 w-4" />
          </button>
        </div>
      </div>
    </header>

    <div class="flex flex-1">
      <!-- Sidebar Navigation -->
      <aside
        v-show="ui.sidebarOpen"
        class="w-60 shrink-0 border-r border-esisama-border bg-esisama-surface p-3"
      >
        <nav class="flex flex-col gap-1" aria-label="Primary">
          <RouterLink
            v-for="item in visibleNavItems"
            :key="item.name"
            :to="item.to"
            class="flex items-center gap-2.5 rounded-lg px-3 py-2 text-sm font-medium transition-colors"
            :class="
              route.name === item.name
                ? 'bg-emerald-500/15 text-esisama-emerald font-semibold'
                : 'text-esisama-muted hover:bg-esisama-surface-alt hover:text-esisama-text'
            "
          >
            <component :is="item.icon" class="h-4 w-4 shrink-0" />
            <span>{{ item.label }}</span>
          </RouterLink>
        </nav>

        <div class="mt-6 rounded-lg border border-esisama-border bg-esisama-surface-alt p-3 text-xs text-esisama-muted">
          <p class="font-semibold text-esisama-text">Ghana Act 1151 Mode</p>
          <p class="mt-1">VAT 15% · NHIL 2.5% · GETFund 2.5%</p>
          <p class="mt-1 text-[11px]">
            Tax mode: {{ auth.tenant?.prices_include_tax ? 'Tax-Inclusive' : 'Tax-Exclusive' }}
          </p>
        </div>
      </aside>

      <!-- Main View Content -->
      <main class="min-w-0 flex-1 p-4 sm:p-6">
        <RouterView />
      </main>
    </div>
  </div>
</template>
