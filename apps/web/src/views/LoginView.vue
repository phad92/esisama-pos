<script setup lang="ts">
import { ref } from 'vue';
import { RouterLink, useRoute, useRouter } from 'vue-router';
import { Lock, Play, ShieldCheck } from 'lucide-vue-next';
import { ApiClientError } from '@/api/errors';
import { useAuthStore } from '@/stores/auth';

const auth = useAuthStore();
const route = useRoute();
const router = useRouter();

const email = ref('');
const password = ref('');
const tenantId = ref('');
const showTenantOverride = ref(false);
const loading = ref(false);
const errorMessage = ref<string | null>(null);
const errorRequestId = ref<string | null>(null);

function redirectTarget(): string {
  const redir = route.query.redirect;
  return typeof redir === 'string' && redir.startsWith('/') ? redir : '/';
}

async function handleSubmit(): Promise<void> {
  errorMessage.value = null;
  errorRequestId.value = null;
  loading.value = true;
  try {
    await auth.login({
      email: email.value.trim(),
      password: password.value,
      tenant_id: tenantId.value.trim() || undefined,
    });
    const explicitRedir = typeof route.query.redirect === 'string' && route.query.redirect.startsWith('/');
    if (!explicitRedir && auth.onboardingStatus !== 'completed' && auth.hasPermission('settings:manage')) {
      await router.push({ name: 'onboarding' });
    } else {
      await router.push(redirectTarget());
    }
  } catch (err) {
    if (err instanceof ApiClientError) {
      errorMessage.value = err.message;
      errorRequestId.value = err.requestId;
    } else {
      errorMessage.value = 'Unable to sign in. Please verify your credentials.';
    }
  } finally {
    loading.value = false;
  }
}

async function handleDemoPreview(): Promise<void> {
  errorMessage.value = null;
  loading.value = true;
  try {
    await auth.enterDemoSession();
    await router.push(redirectTarget());
  } finally {
    loading.value = false;
  }
}
</script>

<template>
  <div class="flex min-h-screen items-center justify-center bg-esisama-bg p-4">
    <div class="w-full max-w-md rounded-2xl border border-esisama-border bg-esisama-surface p-7 shadow-xl">
      <div class="flex items-center gap-3">
        <div class="flex h-11 w-11 items-center justify-center rounded-xl bg-esisama-emerald text-lg font-black text-white">
          E
        </div>
        <div>
          <h1 class="text-xl font-bold tracking-tight text-esisama-text">Esisama Cloud Admin</h1>
          <p class="text-xs text-esisama-muted">Multi-tenant Retail POS & Operations</p>
        </div>
      </div>

      <form class="mt-6 space-y-4" @submit.prevent="handleSubmit">
        <div
          v-if="errorMessage"
          role="alert"
          class="rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-xs text-red-700 dark:text-red-300"
        >
          <p class="font-semibold">{{ errorMessage }}</p>
          <p v-if="errorRequestId" class="mt-1 font-mono text-[10px] opacity-80">
            Request ID: {{ errorRequestId }}
          </p>
        </div>

        <div>
          <label for="login-email" class="block text-xs font-semibold text-esisama-text">
            Work Email
          </label>
          <input
            id="login-email"
            v-model="email"
            type="email"
            required
            autocomplete="email"
            placeholder="manager@business.gh"
            class="mt-1.5 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2 text-sm text-esisama-text focus:border-esisama-emerald focus:outline-none"
          />
        </div>

        <div>
          <label for="login-password" class="block text-xs font-semibold text-esisama-text">
            Password
          </label>
          <input
            id="login-password"
            v-model="password"
            type="password"
            required
            autocomplete="current-password"
            placeholder="••••••••••••"
            class="mt-1.5 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2 text-sm text-esisama-text focus:border-esisama-emerald focus:outline-none"
          />
        </div>

        <div>
          <button
            type="button"
            class="text-xs font-medium text-esisama-muted underline hover:text-esisama-text"
            @click="showTenantOverride = !showTenantOverride"
          >
            {{ showTenantOverride ? 'Hide optional Tenant ID' : 'Belong to multiple businesses? Specify Tenant ID' }}
          </button>
          <input
            v-if="showTenantOverride"
            v-model="tenantId"
            type="text"
            placeholder="Optional Tenant UUIDv7"
            class="mt-2 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2 font-mono text-xs text-esisama-text focus:border-esisama-emerald focus:outline-none"
          />
        </div>

        <button
          type="submit"
          :disabled="loading"
          class="flex w-full items-center justify-center gap-2 rounded-lg bg-esisama-emerald px-4 py-2.5 text-sm font-semibold text-white transition-colors hover:bg-esisama-emerald-hover disabled:opacity-60"
        >
          <Lock class="h-4 w-4" />
          <span>{{ loading ? 'Signing in...' : 'Sign In to Esisama' }}</span>
        </button>
      </form>

      <div class="mt-5 border-t border-esisama-border pt-4">
        <button
          type="button"
          :disabled="loading"
          class="flex w-full items-center justify-center gap-2 rounded-lg border border-esisama-border bg-esisama-surface-alt px-4 py-2 text-xs font-semibold text-esisama-text hover:border-esisama-emerald"
          @click="handleDemoPreview"
        >
          <Play class="h-3.5 w-3.5 text-esisama-emerald" />
          <span>Enter Demo Preview (Simulated Ghana Retail Data)</span>
        </button>
        <p class="mt-3 flex items-center gap-1.5 text-[11px] text-esisama-muted">
          <ShieldCheck class="h-3.5 w-3.5 text-esisama-emerald" />
          <span>Tokens are held in memory only and rotated automatically on expiry.</span>
        </p>
        <div class="mt-3 flex items-center justify-between border-t border-esisama-border pt-3 text-xs">
          <RouterLink to="/signup" class="font-semibold text-esisama-emerald underline">
            New shop? Start 14-day trial
          </RouterLink>
          <RouterLink to="/platform" class="text-[11px] text-esisama-muted hover:text-esisama-text">
            Platform Operator
          </RouterLink>
        </div>
      </div>
    </div>
  </div>
</template>
