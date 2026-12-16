import { createRouter, createWebHistory, type RouteRecordRaw } from 'vue-router';
import { useAuthStore } from '@/stores/auth';

export const routes: RouteRecordRaw[] = [
  {
    path: '/login',
    name: 'login',
    component: () => import('@/views/LoginView.vue'),
    meta: { public: true, title: 'Sign In' },
  },
  {
    path: '/signup',
    name: 'signup',
    component: () => import('@/views/SignupView.vue'),
    meta: { public: true, title: 'Start 14-Day Free Trial' },
  },
  {
    path: '/verify-email',
    name: 'verify-email',
    component: () => import('@/views/VerifyEmailView.vue'),
    meta: { public: true, title: 'Verify Email' },
  },
  {
    path: '/activate',
    name: 'activate-owner',
    component: () => import('@/views/ActivateOwnerView.vue'),
    meta: { public: true, title: 'Activate Business Account' },
  },
  {
    path: '/platform',
    name: 'platform-admin',
    component: () => import('@/views/PlatformAdminView.vue'),
    meta: { public: true, title: 'Esisama Platform Operator' },
  },
  {
    path: '/',
    component: () => import('@/components/AppShell.vue'),
    meta: { requiresAuth: true },
    children: [
      {
        path: '',
        name: 'dashboard',
        component: () => import('@/views/DashboardView.vue'),
        meta: { title: 'Dashboard & Daily Reports', permission: 'reports:view' },
      },
      {
        path: 'catalogue',
        name: 'catalogue',
        component: () => import('@/views/CatalogueView.vue'),
        meta: { title: 'Catalogue & Pricing', permission: 'catalogue:manage' },
      },
      {
        path: 'inventory',
        name: 'inventory',
        component: () => import('@/views/InventoryView.vue'),
        meta: { title: 'Inventory Ledger', permission: 'inventory:adjust' },
      },
      {
        path: 'organisation',
        name: 'organisation',
        component: () => import('@/views/TenancyStaffView.vue'),
        meta: { title: 'Branches, Terminals & Staff', permission: 'users:manage' },
      },
      {
        path: 'sales',
        name: 'sales',
        component: () => import('@/views/SalesAuditView.vue'),
        meta: { title: 'Sales, MoMo & Audit Trail', permission: 'reports:view' },
      },
      {
        path: 'sync',
        name: 'sync',
        component: () => import('@/views/SyncHealthView.vue'),
        meta: { title: 'Sync Health & Quarantine', permission: 'sync:manage' },
      },
      {
        path: 'subscriptions',
        name: 'subscriptions',
        component: () => import('@/views/SubscriptionsView.vue'),
        meta: { title: 'Subscriptions & Entitlements', permission: 'subscriptions:manage' },
      },
      {
        path: 'onboarding',
        name: 'onboarding',
        component: () => import('@/views/OnboardingWizardView.vue'),
        meta: { title: 'Business Setup Wizard', permission: 'settings:manage' },
      },
      {
        path: 'unauthorized',
        name: 'unauthorized',
        component: () => import('@/views/UnauthorizedView.vue'),
        meta: { title: 'Access Restricted' },
      },
    ],
  },
];

export function createAppRouter() {
  const router = createRouter({
    history: createWebHistory(),
    routes,
  });

  // Usability guard (§5, §13): Backend enforces real security & RBAC.
  router.beforeEach((to) => {
    const auth = useAuthStore();
    if (!to.meta.public && !auth.isAuthenticated) {
      return { name: 'login', query: { redirect: to.fullPath } };
    }
    if (to.name === 'login' && auth.isAuthenticated) {
      return { name: 'dashboard' };
    }
    const requiredPermission = typeof to.meta.permission === 'string' ? to.meta.permission : null;
    if (requiredPermission && !auth.hasPermission(requiredPermission)) {
      return { name: 'unauthorized', query: { required: requiredPermission } };
    }
    return true;
  });

  return router;
}
