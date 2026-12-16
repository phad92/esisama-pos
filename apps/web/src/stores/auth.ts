import { computed, ref } from 'vue';
import { defineStore } from 'pinia';
import type { TenantRole } from '@esisama/shared-types';
import { apiClient } from '@/api/client';
import { authApi } from '@/api/endpoints';
import { createDemoFetchAdapter } from '@/api/demo-adapter';
import type {
  AuthSessionResponse,
  AuthTenantDto,
  AuthTokensResponse,
  AuthUserDto,
  LoginRequest,
  OnboardingStatus,
} from '@/types/api';

/**
 * Auth & Session Store (Client/UI state only — §5, §13).
 * Stores short-lived JWT access token & opaque refresh token STRICTLY in memory
 * (never localStorage/sessionStorage) to mitigate token exfiltration.
 */
export const useAuthStore = defineStore('auth', () => {
  const accessToken = ref<string | null>(null);
  const refreshToken = ref<string | null>(null);
  const user = ref<AuthUserDto | null>(null);
  const tenant = ref<AuthTenantDto | null>(null);
  const role = ref<TenantRole | null>(null);
  const permissions = ref<string[]>([]);
  const activeBranchId = ref<string | null>(null);
  const isDemoMode = ref<boolean>(false);

  const isAuthenticated = computed(() => accessToken.value !== null && user.value !== null);
  const onboardingStatus = computed<OnboardingStatus>(() => tenant.value?.onboarding_status ?? 'completed');

  function setOnboardingStatus(status: OnboardingStatus): void {
    if (tenant.value) {
      tenant.value = { ...tenant.value, onboarding_status: status };
    }
  }

  function applySession(session: AuthSessionResponse): void {
    accessToken.value = session.access_token;
    refreshToken.value = session.refresh_token;
    user.value = session.user;
    tenant.value = {
      country_code: 'GH',
      prices_include_tax: true,
      ...session.tenant,
    };
    role.value = session.role ?? session.roles?.[0] ?? 'cashier';
    permissions.value = session.permissions;
  }

  function applyTokensOnly(tokens: AuthTokensResponse): void {
    accessToken.value = tokens.access_token;
    refreshToken.value = tokens.refresh_token;
  }

  function clearSession(): void {
    accessToken.value = null;
    refreshToken.value = null;
    user.value = null;
    tenant.value = null;
    role.value = null;
    permissions.value = [];
    activeBranchId.value = null;
    if (isDemoMode.value) {
      isDemoMode.value = false;
      apiClient.resetFetchImpl();
    }
  }

  function hasPermission(permission: string): boolean {
    if (!isAuthenticated.value) return false;
    if (role.value === 'owner' || role.value === 'admin') return true;
    return permissions.value.includes(permission);
  }

  function setActiveBranchId(branchId: string | null): void {
    activeBranchId.value = branchId;
  }

  async function login(credentials: LoginRequest): Promise<void> {
    if (isDemoMode.value) {
      isDemoMode.value = false;
      apiClient.resetFetchImpl();
    }
    const session = await authApi.login(credentials);
    applySession(session);
  }

  async function enterDemoSession(): Promise<void> {
    isDemoMode.value = true;
    apiClient.setFetchImpl(createDemoFetchAdapter());
    const session = await authApi.login({
      email: 'kwame.mensah@accracentral.gh',
      password: 'demo-preview-session',
    });
    applySession(session);
  }

  async function logout(): Promise<void> {
    const tokenToRevoke = refreshToken.value;
    try {
      if (accessToken.value) {
        await authApi.logout(tokenToRevoke);
      }
    } catch {
      // Clear local session regardless of network failure
    } finally {
      clearSession();
    }
  }

  apiClient.setTokenAccessor({
    getAccessToken: () => accessToken.value,
    getRefreshToken: () => refreshToken.value,
    onTokensRefreshed: (tokens) => applyTokensOnly(tokens),
    onAuthInvalidated: () => clearSession(),
  });

  return {
    accessToken,
    user,
    tenant,
    role,
    permissions,
    activeBranchId,
    isDemoMode,
    isAuthenticated,
    onboardingStatus,
    setOnboardingStatus,
    hasPermission,
    setActiveBranchId,
    applySession,
    applyTokensOnly,
    clearSession,
    login,
    enterDemoSession,
    logout,
  };
});
