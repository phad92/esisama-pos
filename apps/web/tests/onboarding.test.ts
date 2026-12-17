import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { flushPromises, mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { QueryClient, VueQueryPlugin } from '@tanstack/vue-query';
import { createMemoryHistory, createRouter } from 'vue-router';
import { apiClient } from '@/api/client';
import { routes } from '@/router';
import { useAuthStore } from '@/stores/auth';
import OnboardingWizardView from '@/views/OnboardingWizardView.vue';
import PlatformAdminView from '@/views/PlatformAdminView.vue';
import SignupView from '@/views/SignupView.vue';

function createTestPlugins() {
  const pinia = createPinia();
  setActivePinia(pinia);
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  const router = createRouter({
    history: createMemoryHistory(),
    routes,
  });
  return { pinia, queryClient, router };
}

function envelope(data: unknown, status = 200): Response {
  return new Response(JSON.stringify({ ok: true, data, meta: { request_id: 'req-1' } }), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

describe('Esisama Cloud Onboarding & Platform Views', () => {
  beforeEach(() => {
    setActivePinia(createPinia());
  });

  afterEach(() => {
    apiClient.resetFetchImpl();
  });

  it('SignupView registers business and only displays dev shortcut when token returned', async () => {
    const { pinia, queryClient, router } = createTestPlugins();
    let capturedBody: Record<string, unknown> = {};
    apiClient.setFetchImpl(async (_input, init) => {
      capturedBody = JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>;
      return envelope(
        {
          tenant_id: '0193b6b0-1111-7000-8000-000000000001',
          slug: 'osu-mart',
          name: 'Osu Mart Ltd',
          owner_email: 'owner@osumart.gh',
          subscription_status: 'trialing',
          trial_ends_at_utc: '2026-12-30T00:00:00Z',
          verification_required: true,
          dev_verification_token: 'tok-dev-1234567890',
        },
        201,
      );
    });

    await router.push('/signup');
    await router.isReady();

    const wrapper = mount(SignupView, {
      global: { plugins: [pinia, [VueQueryPlugin, { queryClient }], router] },
    });

    await wrapper.find('#signup-business-name').setValue('Osu Mart Ltd');
    await wrapper.find('#signup-owner-name').setValue('Ama K.');
    await wrapper.find('#signup-owner-email').setValue('owner@osumart.gh');
    await wrapper.find('#signup-password').setValue('StrongPass!2026');
    await wrapper.find('#signup-confirm-password').setValue('StrongPass!2026');
    await wrapper.find('form').trigger('submit.prevent');
    await flushPromises();

    expect(capturedBody.business_name).toBe('Osu Mart Ltd');
    expect(wrapper.text()).toContain('Business workspace created');
    expect(wrapper.find('[data-testid="dev-verify-link"]').exists()).toBe(true);
  });

  it('OnboardingWizardView computes live readiness, toggles inventory opt-out, and runs CSV import commit', async () => {
    const { pinia, queryClient, router } = createTestPlugins();
    const auth = useAuthStore();
    auth.applySession({
      access_token: 'tok-access',
      refresh_token: 'tok-refresh',
      token_type: 'bearer',
      expires_in_seconds: 900,
      user: { id: 'u1', email: 'owner@shop.gh', full_name: 'Shop Owner' },
      tenant: {
        id: 't1',
        slug: 'shop-gh',
        name: 'Shop GH',
        currency_code: 'GHS',
        onboarding_status: 'in_progress',
      },
      role: 'owner',
      permissions: ['settings:manage'],
    });

    let inventoryTracking = true;
    let terminalPaired = false;
    let terminalSynced = false;
    let productsCount = 0;
    let commitIdemKey: string | null = null;

    const buildReadiness = () => {
      const terminalReady = terminalPaired && terminalSynced;
      return {
        business_ready: true,
        operations_ready: true,
        branch_ready: true,
        terminal_created: true,
        terminal_paired: terminalPaired,
        terminal_synced: terminalSynced,
        terminal_ready: terminalReady,
        team_ready: true,
        products_ready: productsCount > 0,
        stock_ready: !inventoryTracking,
        inventory_tracking_enabled: inventoryTracking,
        ready_to_sell: terminalReady && productsCount > 0 && !inventoryTracking,
        last_terminal_sync_at_utc: terminalSynced ? '2026-12-17T10:00:00Z' : null,
        counts: {
          branches: 1,
          registers: 1,
          terminals: 1,
          paired_terminals: terminalPaired ? 1 : 0,
          synced_terminals: terminalSynced ? 1 : 0,
          staff_with_pin: 1,
          products: productsCount,
          stock_movements: 0,
        },
      };
    };

    apiClient.setFetchImpl(async (input, init) => {
      const url = typeof input === 'string' ? input : input.toString();
      const method = (init?.method ?? 'GET').toUpperCase();
      const headers = new Headers(init?.headers);

      if (url.endsWith('/onboarding/state') && method === 'GET') {
        return envelope({
          onboarding_status: 'in_progress',
          onboarding_current_step: 'ready_to_sell',
          onboarding_completed_steps: ['business_profile'],
          onboarding_completed_at_utc: null,
          inventory_tracking_enabled: inventoryTracking,
          readiness: buildReadiness(),
        });
      }
      if (url.endsWith('/onboarding/state') && method === 'PATCH') {
        const body = JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>;
        if (typeof body.inventory_tracking_enabled === 'boolean') {
          inventoryTracking = body.inventory_tracking_enabled;
        }
        return envelope({
          onboarding_status: 'in_progress',
          onboarding_current_step: String(body.current_step ?? 'ready_to_sell'),
          onboarding_completed_steps: ['business_profile'],
          onboarding_completed_at_utc: null,
          inventory_tracking_enabled: inventoryTracking,
          readiness: buildReadiness(),
        });
      }
      if (url.endsWith('/tenant/settings')) {
        return envelope({
          tenant_id: 't1',
          slug: 'shop-gh',
          name: 'Shop GH',
          country_code: 'GH',
          currency_code: 'GHS',
          tin: null,
          business_type: 'general_retail',
          contact_email: 'owner@shop.gh',
          contact_phone: null,
          prices_include_tax: true,
          default_tax_config_id: 'tax-1',
          receipt_footer: 'Thanks',
          allow_momo_supervisor_override: true,
          inventory_tracking_enabled: inventoryTracking,
          onboarding_status: 'in_progress',
        });
      }
      if (url.endsWith('/tax-configurations')) {
        return envelope([{ id: 'tax-1', code: 'GH_ACT_1151', name: 'Ghana Act 1151' }]);
      }
      if (url.endsWith('/branches')) {
        return envelope([{ id: 'b1', code: 'ACC01', name: 'Main', address: null, phone: null, is_active: true }]);
      }
      if (url.endsWith('/catalogue/import/preview') && method === 'POST') {
        return envelope({
          batch_id: 'batch-1',
          payload_sha256: 'a'.repeat(64),
          expires_at_utc: '2026-12-30T00:00:00Z',
          summary: { total_rows: 1, valid_count: 1, error_count: 0, duplicate_count: 0 },
          valid_rows: [
            {
              row_number: 2,
              sku: 'RICE-5KG',
              name: 'Jasmine Rice 5kg',
              variant_name: 'Jasmine Rice 5kg',
              category: null,
              barcode: null,
              unit_price: '120.00',
              cost_price: '0.00',
              tax_class: 'standard',
              track_inventory: true,
              opening_stock: '0.000',
            },
          ],
          error_rows: [],
          error_report_csv: '',
        });
      }
      if (url.endsWith('/catalogue/import/commit') && method === 'POST') {
        commitIdemKey = headers.get('Idempotency-Key');
        productsCount = 1;
        return envelope({
          batch_id: 'batch-1',
          status: 'committed',
          already_committed: false,
          summary: { total_rows: 1, valid_count: 1, error_count: 0, duplicate_count: 0, imported_count: 1 },
        });
      }
      return envelope([]);
    });

    const wrapper = mount(OnboardingWizardView, {
      global: { plugins: [pinia, [VueQueryPlugin, { queryClient }], router] },
    });
    await flushPromises();

    expect(wrapper.text()).toContain('14-day free trial');
    const finishBtn = wrapper.find('[data-testid="complete-onboarding-btn"]');
    expect((finishBtn.element as HTMLButtonElement).disabled).toBe(true);

    // Navigate to Step 6 Products CSV Import and preview + commit
    const stepBtns = wrapper.findAll('aside button');
    await stepBtns[5]!.trigger('click');
    await flushPromises();

    await wrapper.find('#onboarding-csv-textarea').setValue('sku,name,unit_price\nRICE-5KG,Jasmine Rice 5kg,120.00');
    await wrapper.find('[data-testid="csv-preview-btn"]').trigger('click');
    await flushPromises();
    expect(wrapper.find('[data-testid="csv-preview-summary"]').text()).toContain('1 valid');

    await wrapper.find('[data-testid="csv-commit-btn"]').trigger('click');
    await flushPromises();
    expect(commitIdemKey).toBeTruthy();

    // Navigate to Step 7 Opening Stock and opt out of tracking
    await wrapper.findAll('aside button')[6]!.trigger('click');
    await flushPromises();
    await wrapper.find('[data-testid="toggle-inventory-tracking-btn"]').trigger('click');
    await flushPromises();
    expect(inventoryTracking).toBe(false);

    // Navigate to Step 8: paired without sync must keep Ready to Sell disabled
    await wrapper.findAll('aside button')[7]!.trigger('click');
    await flushPromises();
    expect((wrapper.find('[data-testid="complete-onboarding-btn"]').element as HTMLButtonElement).disabled).toBe(true);

    terminalPaired = true;
    await wrapper.find('[data-testid="recheck-readiness-btn"]').trigger('click');
    await flushPromises();
    expect(wrapper.text()).toContain('Terminal paired (1/1)');
    expect(wrapper.text()).toContain('Terminal synced store data & staff (0/1)');
    expect((wrapper.find('[data-testid="complete-onboarding-btn"]').element as HTMLButtonElement).disabled).toBe(true);

    // Once terminal completes bootstrap sync, Ready to Sell unlocks
    terminalSynced = true;
    await wrapper.find('[data-testid="recheck-readiness-btn"]').trigger('click');
    await flushPromises();
    expect(wrapper.text()).toContain('Terminal synced store data & staff (1/1)');
    expect((wrapper.find('[data-testid="complete-onboarding-btn"]').element as HTMLButtonElement).disabled).toBe(false);
  });

  it('PlatformAdminView authenticates via JWT in memory, displays operator badge, creates assisted tenant, and logs out on Lock', async () => {
    const { pinia, queryClient, router } = createTestPlugins();
    let seenAuthHeader: string | null = null;
    let seenLegacyPlatformKey: string | null = null;
    let seenLegacyOperatorId: string | null = null;
    let loggedOut = false;

    window.localStorage.clear();

    apiClient.setFetchImpl(async (input, init) => {
      const url = typeof input === 'string' ? input : input.toString();
      const method = (init?.method ?? 'GET').toUpperCase();
      const headers = new Headers(init?.headers);
      seenAuthHeader = headers.get('Authorization');
      seenLegacyPlatformKey = headers.get('X-Esisama-Platform-Key');
      seenLegacyOperatorId = headers.get('X-Esisama-Operator-Id');

      if (url.endsWith('/platform/auth/login') && method === 'POST') {
        const body = JSON.parse(String(init?.body ?? '{}')) as { email: string; password: string };
        expect(body.email).toBe('ops@esisama.local');
        expect(body.password).toBe('EsisamaOps!2026');
        return envelope({
          access_token: 'platform-jwt-token',
          token_type: 'bearer',
          expires_in_seconds: 900,
          expires_at_utc: '2026-12-17T12:15:00Z',
          operator: {
            id: 'op-1',
            email: 'ops@esisama.local',
            full_name: 'Esisama Ops',
            role: 'super_admin',
            is_active: true,
            last_login_at_utc: null,
            created_at_utc: '2026-12-17T10:00:00Z',
          },
        });
      }
      if (url.endsWith('/platform/auth/logout') && method === 'POST') {
        loggedOut = headers.get('Authorization') === 'Bearer platform-jwt-token';
        return envelope({ logged_out: true });
      }
      if (url.endsWith('/platform/tenants') && method === 'GET') {
        return envelope([]);
      }
      if (url.endsWith('/platform/tenants') && method === 'POST') {
        return envelope(
          {
            tenant_id: 't-assisted',
            slug: 'tema-mart',
            name: 'Tema Mart',
            user_id: 'u-assisted',
            owner_email: 'owner@temamart.gh',
            subscription_status: 'trialing',
            trial_ends_at_utc: '2026-12-30T00:00:00Z',
            activation_token: 'act-token-123456',
            activation_url: 'http://localhost:5173/activate?token=act-token-123456',
          },
          201,
        );
      }
      return envelope([]);
    });

    const wrapper = mount(PlatformAdminView, {
      global: { plugins: [pinia, [VueQueryPlugin, { queryClient }], router] },
    });

    await wrapper.find('#platform-operator-email').setValue('ops@esisama.local');
    await wrapper.find('#platform-operator-password').setValue('EsisamaOps!2026');
    await wrapper.find('form').trigger('submit.prevent');
    await flushPromises();

    expect(seenAuthHeader).toBe('Bearer platform-jwt-token');
    expect(seenLegacyPlatformKey).toBeNull();
    expect(seenLegacyOperatorId).toBeNull();
    expect(window.localStorage.length).toBe(0);
    expect(wrapper.find('[data-testid="platform-operator-badge"]').text()).toContain('ops@esisama.local');
    expect(wrapper.find('[data-testid="platform-operator-badge"]').text()).toContain('super_admin');
    expect(wrapper.text()).toContain('Assisted Tenant Provisioning');

    const inputs = wrapper.findAll('input');
    await inputs[0]!.setValue('Tema Mart');
    await inputs[1]!.setValue('Abena Ofori');
    await inputs[2]!.setValue('owner@temamart.gh');
    await wrapper.find('form').trigger('submit.prevent');
    await flushPromises();

    expect(wrapper.find('[data-testid="assisted-activation-box"]').text()).toContain(
      'act-token-123456',
    );

    await wrapper.find('[data-testid="lock-operator-console-btn"]').trigger('click');
    await flushPromises();
    expect(loggedOut).toBe(true);
    expect(wrapper.find('#platform-operator-email').exists()).toBe(true);
  });
});
