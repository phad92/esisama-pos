<script setup lang="ts">
import { computed, ref } from 'vue';
import { RouterLink, useRoute, useRouter } from 'vue-router';
import { KeyRound } from 'lucide-vue-next';
import { onboardingApi } from '@/api/endpoints';
import { ApiClientError } from '@/api/errors';
import { useAuthStore } from '@/stores/auth';

const route = useRoute();
const router = useRouter();
const auth = useAuthStore();

const token = ref(typeof route.query.token === 'string' ? route.query.token : '');
const fullName = ref('');
const password = ref('');
const confirmPassword = ref('');
const loading = ref(false);
const errorMessage = ref<string | null>(null);

const passwordMismatch = computed(
  () => confirmPassword.value.length > 0 && password.value !== confirmPassword.value,
);

async function handleActivate(): Promise<void> {
  errorMessage.value = null;
  if (password.value.length < 8) {
    errorMessage.value = 'Password must be at least 8 characters.';
    return;
  }
  if (password.value !== confirmPassword.value) {
    errorMessage.value = 'Passwords do not match.';
    return;
  }

  loading.value = true;
  try {
    const res = await onboardingApi.activateOwner({
      token: token.value.trim(),
      password: password.value,
      full_name: fullName.value.trim() || undefined,
    });
    auth.applySession(res);
    auth.setOnboardingStatus(res.onboarding.onboarding_status);
    await router.push({ name: 'onboarding' });
  } catch (err) {
    errorMessage.value =
      err instanceof ApiClientError
        ? err.message
        : 'Unable to activate owner account. Link may be expired or already used.';
  } finally {
    loading.value = false;
  }
}
</script>

<template>
  <div class="flex min-h-screen items-center justify-center bg-esisama-bg p-4">
    <div class="w-full max-w-md rounded-2xl border border-esisama-border bg-esisama-surface p-7 shadow-xl">
      <div class="flex items-center gap-3">
        <div class="flex h-11 w-11 items-center justify-center rounded-xl bg-esisama-emerald text-white">
          <KeyRound class="h-5 w-5" />
        </div>
        <div>
          <h1 class="text-xl font-bold tracking-tight text-esisama-text">Activate Business Account</h1>
          <p class="text-xs text-esisama-muted">
            Set your owner password to claim your Esisama workspace
          </p>
        </div>
      </div>

      <form class="mt-6 space-y-4" @submit.prevent="handleActivate">
        <div
          v-if="errorMessage"
          role="alert"
          class="rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-xs font-semibold text-red-700 dark:text-red-300"
        >
          {{ errorMessage }}
        </div>

        <div>
          <label for="activate-token" class="block text-xs font-semibold text-esisama-text">
            Activation Token
          </label>
          <input
            id="activate-token"
            v-model="token"
            type="text"
            required
            placeholder="Paste single-use 72h activation token"
            class="mt-1 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2 font-mono text-xs text-esisama-text focus:border-esisama-emerald focus:outline-none"
          />
        </div>

        <div>
          <label for="activate-full-name" class="block text-xs font-semibold text-esisama-text">
            Confirm Full Name (Optional)
          </label>
          <input
            id="activate-full-name"
            v-model="fullName"
            type="text"
            placeholder="Leave blank to keep provisioned name"
            class="mt-1 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2 text-sm text-esisama-text focus:border-esisama-emerald focus:outline-none"
          />
        </div>

        <div>
          <label for="activate-password" class="block text-xs font-semibold text-esisama-text">
            New Password (8+ characters)
          </label>
          <input
            id="activate-password"
            v-model="password"
            type="password"
            required
            minlength="8"
            autocomplete="new-password"
            class="mt-1 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2 text-sm text-esisama-text focus:border-esisama-emerald focus:outline-none"
          />
        </div>

        <div>
          <label for="activate-confirm" class="block text-xs font-semibold text-esisama-text">
            Confirm Password
          </label>
          <input
            id="activate-confirm"
            v-model="confirmPassword"
            type="password"
            required
            minlength="8"
            autocomplete="new-password"
            class="mt-1 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2 text-sm text-esisama-text focus:border-esisama-emerald focus:outline-none"
          />
          <p v-if="passwordMismatch" class="mt-1 text-[11px] text-esisama-danger">
            Passwords do not match
          </p>
        </div>

        <button
          type="submit"
          :disabled="loading || passwordMismatch"
          class="flex w-full items-center justify-center gap-2 rounded-lg bg-esisama-emerald px-4 py-2.5 text-sm font-semibold text-white hover:bg-esisama-emerald-hover disabled:opacity-60"
        >
          {{ loading ? 'Activating...' : 'Activate Account & Start Setup' }}
        </button>

        <div class="text-right text-xs">
          <RouterLink to="/login" class="font-semibold text-esisama-emerald underline">
            Back to Sign In
          </RouterLink>
        </div>
      </form>
    </div>
  </div>
</template>
