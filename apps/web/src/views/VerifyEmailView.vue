<script setup lang="ts">
import { onMounted, ref } from 'vue';
import { RouterLink, useRoute, useRouter } from 'vue-router';
import { CheckCircle2, Loader2, MailCheck } from 'lucide-vue-next';
import { onboardingApi } from '@/api/endpoints';
import { ApiClientError } from '@/api/errors';
import { useAuthStore } from '@/stores/auth';

const route = useRoute();
const router = useRouter();
const auth = useAuthStore();

const tokenInput = ref(typeof route.query.token === 'string' ? route.query.token : '');
const verifying = ref(false);
const errorMessage = ref<string | null>(null);
const verified = ref(false);

const resendEmail = ref('');
const resendStatus = ref<string | null>(null);

async function verifyNow(): Promise<void> {
  const token = tokenInput.value.trim();
  if (!token) {
    errorMessage.value = 'Enter the verification token from your email.';
    return;
  }
  errorMessage.value = null;
  verifying.value = true;
  try {
    const res = await onboardingApi.verifyEmail(token);
    auth.applySession(res);
    auth.setOnboardingStatus(res.onboarding.onboarding_status);
    verified.value = true;
    await router.push({ name: 'onboarding' });
  } catch (err) {
    errorMessage.value =
      err instanceof ApiClientError
        ? err.message
        : 'Verification failed. The link may be expired or already used.';
  } finally {
    verifying.value = false;
  }
}

async function handleResend(): Promise<void> {
  resendStatus.value = null;
  if (!resendEmail.value.trim()) return;
  try {
    const res = await onboardingApi.resendVerification(resendEmail.value.trim());
    if (res.dev_verification_token) {
      tokenInput.value = res.dev_verification_token;
    }
    resendStatus.value = 'If that email has an unverified workspace, a new link was sent.';
  } catch (err) {
    resendStatus.value = err instanceof ApiClientError ? err.message : 'Unable to resend right now.';
  }
}

onMounted(() => {
  if (tokenInput.value.trim().length >= 12) {
    void verifyNow();
  }
});
</script>

<template>
  <div class="flex min-h-screen items-center justify-center bg-esisama-bg p-4">
    <div class="w-full max-w-md rounded-2xl border border-esisama-border bg-esisama-surface p-7 shadow-xl">
      <div class="flex items-center gap-3">
        <div class="flex h-11 w-11 items-center justify-center rounded-xl bg-esisama-emerald text-white">
          <MailCheck class="h-5 w-5" />
        </div>
        <div>
          <h1 class="text-xl font-bold tracking-tight text-esisama-text">Verify Your Email</h1>
          <p class="text-xs text-esisama-muted">Confirm ownership before setting up your shop</p>
        </div>
      </div>

      <div v-if="verifying" class="mt-6 flex items-center gap-2 text-sm text-esisama-muted">
        <Loader2 class="h-4 w-4 animate-spin text-esisama-emerald" />
        <span>Verifying email link...</span>
      </div>

      <div v-else-if="verified" class="mt-6 flex items-center gap-2 text-sm font-semibold text-esisama-emerald">
        <CheckCircle2 class="h-5 w-5" />
        <span>Email verified! Redirecting to Business Setup...</span>
      </div>

      <form v-else class="mt-6 space-y-4" @submit.prevent="verifyNow">
        <div
          v-if="errorMessage"
          role="alert"
          class="rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-xs font-semibold text-red-700 dark:text-red-300"
        >
          {{ errorMessage }}
        </div>

        <div>
          <label for="verify-token-input" class="block text-xs font-semibold text-esisama-text">
            Verification Token
          </label>
          <input
            id="verify-token-input"
            v-model="tokenInput"
            type="text"
            required
            placeholder="Paste token from verification email"
            class="mt-1.5 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2 font-mono text-xs text-esisama-text focus:border-esisama-emerald focus:outline-none"
          />
        </div>

        <button
          type="submit"
          class="flex w-full items-center justify-center gap-2 rounded-lg bg-esisama-emerald px-4 py-2.5 text-sm font-semibold text-white hover:bg-esisama-emerald-hover"
        >
          Verify &amp; Start Setup
        </button>

        <div class="border-t border-esisama-border pt-4">
          <p class="text-xs font-semibold text-esisama-text">Need a new link?</p>
          <div class="mt-2 flex gap-2">
            <input
              v-model="resendEmail"
              type="email"
              placeholder="owner@myshop.gh"
              class="flex-1 rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-1.5 text-xs text-esisama-text focus:border-esisama-emerald focus:outline-none"
            />
            <button
              type="button"
              class="rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-1.5 text-xs font-semibold hover:border-esisama-emerald"
              @click="handleResend"
            >
              Resend
            </button>
          </div>
          <p v-if="resendStatus" class="mt-1.5 text-[11px] text-esisama-muted">{{ resendStatus }}</p>
        </div>

        <div class="text-right text-xs">
          <RouterLink to="/login" class="font-semibold text-esisama-emerald underline">
            Back to Sign In
          </RouterLink>
        </div>
      </form>
    </div>
  </div>
</template>
