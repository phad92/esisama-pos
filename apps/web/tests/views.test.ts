import { describe, expect, it, beforeEach } from 'vitest';
import { flushPromises, mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { QueryClient, VueQueryPlugin } from '@tanstack/vue-query';
import { createMemoryHistory, createRouter } from 'vue-router';
import { routes } from '@/router';
import { useAuthStore } from '@/stores/auth';
import DashboardView from '@/views/DashboardView.vue';
import LoginView from '@/views/LoginView.vue';
import SyncHealthView from '@/views/SyncHealthView.vue';
import TenancyStaffView from '@/views/TenancyStaffView.vue';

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

describe('Esisama Web Admin Views & Guards', () => {
  beforeEach(() => {
    setActivePinia(createPinia());
  });

  it('redirects unauthenticated users to /login via router guard', async () => {
    const { pinia, queryClient, router } = createTestPlugins();
    router.beforeEach((to) => {
      const auth = useAuthStore(pinia);
      if (!to.meta.public && !auth.isAuthenticated) {
        return { name: 'login', query: { redirect: to.fullPath } };
      }
      return true;
    });

    await router.push('/inventory');
    await router.isReady();
    expect(router.currentRoute.value.name).toBe('login');
    expect(queryClient).toBeTruthy();
  });

  it('renders LoginView and enters demo preview session', async () => {
    const { pinia, queryClient, router } = createTestPlugins();
    await router.push('/login');
    await router.isReady();

    const wrapper = mount(LoginView, {
      global: {
        plugins: [pinia, [VueQueryPlugin, { queryClient }], router],
      },
    });

    expect(wrapper.text()).toContain('Esisama Cloud Admin');
    const demoButton = wrapper.findAll('button').find((b) => b.text().includes('Enter Demo Preview'));
    expect(demoButton).toBeDefined();
    await demoButton!.trigger('click');
    await flushPromises();

    const auth = useAuthStore();
    expect(auth.isAuthenticated).toBe(true);
    expect(auth.isDemoMode).toBe(true);
    expect(auth.tenant?.currency_code).toBe('GHS');

    auth.applyTokensOnly({
      access_token: 'rotated-access',
      refresh_token: 'rotated-refresh',
      token_type: 'bearer',
      expires_in_seconds: 900,
    });
    expect(auth.accessToken).toBe('rotated-access');
    expect(auth.user?.email).toBe('kwame.mensah@accracentral.gh');
    expect(auth.tenant?.name).toBe('Accra Central Supermarket Ltd');
  });

  it('renders Ghana Act 1151 tax breakdown and tender split on DashboardView', async () => {
    const { pinia, queryClient, router } = createTestPlugins();
    const auth = useAuthStore();
    await auth.enterDemoSession();

    const wrapper = mount(DashboardView, {
      global: {
        plugins: [pinia, [VueQueryPlugin, { queryClient }], router],
      },
    });

    await flushPromises();
    await new Promise((r) => setTimeout(r, 30));
    await flushPromises();

    expect(wrapper.text()).toContain('Ghana Act 1151 Tax Breakdown');
    expect(wrapper.text()).toContain('NHIL (2.5%)');
    expect(wrapper.text()).toContain('GETFund (2.5%)');
    expect(wrapper.text()).toContain('VAT (15.0%)');
    expect(wrapper.text()).toContain('Cash Confirmed');
    expect(wrapper.text()).toContain('Mobile Money Confirmed');
    expect(wrapper.text()).toContain('GHS 12,840.00');
  });

  it('redacts secrets in SyncHealthView Quarantine Inspector and supports controlled retry', async () => {
    const { pinia, queryClient, router } = createTestPlugins();
    const auth = useAuthStore();
    await auth.enterDemoSession();

    const wrapper = mount(SyncHealthView, {
      global: {
        plugins: [pinia, [VueQueryPlugin, { queryClient }], router],
      },
    });

    await flushPromises();
    await new Promise((r) => setTimeout(r, 30));
    await flushPromises();

    expect(wrapper.text()).toContain('TAX_CONFIG_NOT_FOUND');

    const inspectBtn = wrapper.findAll('button').find((b) => b.text().includes('Inspect Safe Payload'));
    expect(inspectBtn).toBeDefined();
    await inspectBtn!.trigger('click');
    await flushPromises();

    // Teleport renders modal in document.body
    expect(document.body.textContent).toContain('[REDACTED]');
    expect(document.body.textContent).not.toContain('should-be-redacted-by-ui');

    const retryBtn = wrapper.findAll('button').find((b) => b.text().includes('Trigger Controlled Retry'));
    expect(retryBtn).toBeDefined();
    await retryBtn!.trigger('click');
    await flushPromises();
    await new Promise((r) => setTimeout(r, 30));
    await flushPromises();

    expect(wrapper.text()).toContain('RETRY_PENDING');
  });

  it('displays shown-once terminal secret modal on rotation and wipes it on dismiss', async () => {
    const { pinia, queryClient, router } = createTestPlugins();
    const auth = useAuthStore();
    await auth.enterDemoSession();

    const wrapper = mount(TenancyStaffView, {
      global: {
        plugins: [pinia, [VueQueryPlugin, { queryClient }], router],
      },
    });

    await flushPromises();
    await new Promise((r) => setTimeout(r, 30));
    await flushPromises();

    const rotateBtn = wrapper.findAll('button').find((b) => b.text().includes('Rotate Secret'));
    expect(rotateBtn).toBeDefined();
    await rotateBtn!.trigger('click');
    await flushPromises();
    await new Promise((r) => setTimeout(r, 30));
    await flushPromises();

    expect(document.body.textContent).toContain('Terminal API Credential Issued (Shown Once)');
    const saveConfirmBtn = Array.from(document.body.querySelectorAll('button')).find((b) =>
      b.textContent?.includes('I Have Saved It'),
    );
    expect(saveConfirmBtn).toBeDefined();
    saveConfirmBtn!.click();
    await flushPromises();

    expect(document.body.textContent).not.toContain('Terminal API Credential Issued (Shown Once)');
  });
});
