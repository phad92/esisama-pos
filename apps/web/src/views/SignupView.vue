<script setup lang="ts">
import { computed, reactive, ref } from 'vue';
import { RouterLink } from 'vue-router';
import { ArrowRight, CheckCircle2, Mail, ShieldCheck, Store } from 'lucide-vue-next';
import { onboardingApi } from '@/api/endpoints';
import { ApiClientError } from '@/api/errors';
import type { RegisterBusinessResponse } from '@/types/api';

const form = reactive({
  business_name: '',
  business_type: 'general_retail',
  owner_full_name: '',
  owner_email: '',
  owner_phone: '',
  tin: '',
  password: '',
  confirmPassword: '',
});

const loading = ref(false);
const errorMessage = ref<string | null>(null);
const registered = ref<RegisterBusinessResponse | null>(null);
const resendMessage = ref<string | null>(null);
const resendToken = ref<string | null>(null);

const passwordMismatch = computed(
  () => form.confirmPassword.length > 0 && form.password !== form.confirmPassword,
);

const activeDevToken = computed(() => resendToken.value || registered.value?.dev_verification_token || null);

async function handleSubmit(): Promise<void> {
  errorMessage.value = null;
  if (form.password.length < 8) {
    errorMessage.value = 'Password must be at least 8 characters.';
    return;
  }
  if (form.password !== form.confirmPassword) {
    errorMessage.value = 'Passwords do not match.';
    return;
  }

  loading.value = true;
  try {
    registered.value = await onboardingApi.register({
      business_name: form.business_name.trim(),
      business_type: form.business_type,
      owner_full_name: form.owner_full_name.trim(),
      owner_email: form.owner_email.trim(),
      owner_phone: form.owner_phone.trim() || undefined,
      tin: form.tin.trim() || undefined,
      password: form.password,
      country_code: 'GH',
      currency_code: 'GHS',
    });
  } catch (err) {
    if (err instanceof ApiClientError) {
      errorMessage.value = err.message;
    } else {
      errorMessage.value = 'Unable to create business account right now.';
    }
  } finally {
    loading.value = false;
  }
}

async function handleResend(): Promise<void> {
  if (!registered.value) return;
  resendMessage.value = null;
  loading.value = true;
  try {
    const res = await onboardingApi.resendVerification(registered.value.owner_email);
    if (res.dev_verification_token) {
      resendToken.value = res.dev_verification_token;
    }
    resendMessage.value = `Verification link sent to ${registered.value.owner_email}.`;
  } catch (err) {
    resendMessage.value =
      err instanceof ApiClientError ? err.message : 'Unable to resend verification email.';
  } finally {
    loading.value = false;
  }
}
</script>

<template>
  <div class="flex min-h-screen items-center justify-center bg-esisama-bg p-4">
    <div class="w-full max-w-lg rounded-2xl border border-esisama-border bg-esisama-surface p-7 shadow-xl">
      <div class="flex items-start justify-between gap-3">
        <div class="flex items-center gap-3">
          <div class="flex h-11 w-11 items-center justify-center rounded-xl bg-esisama-emerald text-lg font-black text-white">
            E
          </div>
          <div>
            <h1 class="text-xl font-bold tracking-tight text-esisama-text">Start with Esisama POS</h1>
            <p class="text-xs text-esisama-muted">Set up your shop in minutes · Ghana Act 1151 ready</p>
          </div>
        </div>
        <span class="rounded-full border border-emerald-500/40 bg-emerald-500/10 px-2.5 py-1 text-[11px] font-semibold text-emerald-700 dark:text-emerald-300">
          14-day free trial
        </span>
      </div>

      <div v-if="registered" class="mt-6 space-y-4">
        <div class="rounded-xl border border-emerald-500/40 bg-emerald-500/10 p-4 text-sm">
          <div class="flex items-center gap-2 font-bold text-emerald-800 dark:text-emerald-200">
            <CheckCircle2 class="h-5 w-5" />
            <span>Business workspace created</span>
          </div>
          <p class="mt-1.5 text-xs text-esisama-text">
            We sent a single-use verification link to
            <strong class="font-semibold">{{ registered.owner_email }}</strong>. Verify your email to unlock your setup wizard for
            <strong>{{ registered.name }}</strong>.
          </p>
          <p class="mt-1 text-[11px] text-esisama-muted">
            Trial ends: {{ new Date(registered.trial_ends_at_utc).toLocaleDateString() }}
          </p>
        </div>

        <div
          v-if="activeDevToken"
          class="rounded-xl border border-amber-500/40 bg-amber-500/10 p-3 text-xs"
        >
          <p class="font-semibold text-amber-800 dark:text-amber-200">
            Development / Test Verification Shortcut
          </p>
          <p class="mt-1 text-esisama-muted">
            Available only outside production so E2E and local setups can verify without SMTP.
          </p>
          <RouterLink
            :to="{ name: 'verify-email', query: { token: activeDevToken } }"
            data-testid="dev-verify-link"
            class="mt-2 inline-flex items-center gap-1.5 rounded-lg bg-esisama-emerald px-3 py-1.5 text-xs font-semibold text-white hover:bg-esisama-emerald-hover"
          >
            <span>Verify email &amp; continue</span>
            <ArrowRight class="h-3.5 w-3.5" />
          </RouterLink>
        </div>

        <p v-if="resendMessage" class="text-xs text-esisama-muted">{{ resendMessage }}</p>

        <div class="flex flex-wrap items-center justify-between gap-2 border-t border-esisama-border pt-4 text-xs">
          <button
            type="button"
            :disabled="loading"
            class="inline-flex items-center gap-1.5 rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-1.5 font-semibold hover:border-esisama-emerald"
            @click="handleResend"
          >
            <Mail class="h-3.5 w-3.5" />
            <span>Resend verification link</span>
          </button>
          <RouterLink to="/login" class="font-semibold text-esisama-emerald underline">
            Back to Sign In
          </RouterLink>
        </div>
      </div>

      <form v-else class="mt-6 space-y-4" @submit.prevent="handleSubmit">
        <div
          v-if="errorMessage"
          role="alert"
          class="rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-xs font-semibold text-red-700 dark:text-red-300"
        >
          {{ errorMessage }}
        </div>

        <div class="grid gap-4 sm:grid-cols-2">
          <div class="sm:col-span-2">
            <label for="signup-business-name" class="block text-xs font-semibold text-esisama-text">
              Business / Shop Name
            </label>
            <input
              id="signup-business-name"
              v-model="form.business_name"
              type="text"
              required
              minlength="2"
              placeholder="e.g. Osu Express Supermarket"
              class="mt-1 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2 text-sm text-esisama-text focus:border-esisama-emerald focus:outline-none"
            />
          </div>

          <div>
            <label for="signup-business-type" class="block text-xs font-semibold text-esisama-text">
              Business Type
            </label>
            <select
              id="signup-business-type"
              v-model="form.business_type"
              class="mt-1 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2 text-sm text-esisama-text focus:border-esisama-emerald focus:outline-none"
            >
              <option value="general_retail">General Retail / Minimart</option>
              <option value="supermarket">Supermarket</option>
              <option value="pharmacy">Pharmacy / Chemist</option>
              <option value="hardware">Hardware &amp; Building</option>
              <option value="boutique">Boutique / Fashion</option>
              <option value="other">Other Retail</option>
            </select>
          </div>

          <div>
            <label for="signup-tin" class="block text-xs font-semibold text-esisama-text">
              Ghana TIN (Optional)
            </label>
            <input
              id="signup-tin"
              v-model="form.tin"
              type="text"
              placeholder="C00XXXXXXXX"
              class="mt-1 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2 font-mono text-sm text-esisama-text focus:border-esisama-emerald focus:outline-none"
            />
          </div>

          <div>
            <label for="signup-owner-name" class="block text-xs font-semibold text-esisama-text">
              Owner Full Name
            </label>
            <input
              id="signup-owner-name"
              v-model="form.owner_full_name"
              type="text"
              required
              minlength="2"
              placeholder="Kwame Boateng"
              class="mt-1 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2 text-sm text-esisama-text focus:border-esisama-emerald focus:outline-none"
            />
          </div>

          <div>
            <label for="signup-owner-phone" class="block text-xs font-semibold text-esisama-text">
              Phone (Optional)
            </label>
            <input
              id="signup-owner-phone"
              v-model="form.owner_phone"
              type="tel"
              placeholder="+233 24 000 0000"
              class="mt-1 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2 text-sm text-esisama-text focus:border-esisama-emerald focus:outline-none"
            />
          </div>

          <div class="sm:col-span-2">
            <label for="signup-owner-email" class="block text-xs font-semibold text-esisama-text">
              Work Email
            </label>
            <input
              id="signup-owner-email"
              v-model="form.owner_email"
              type="email"
              required
              autocomplete="email"
              placeholder="owner@myshop.gh"
              class="mt-1 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2 text-sm text-esisama-text focus:border-esisama-emerald focus:outline-none"
            />
          </div>

          <div>
            <label for="signup-password" class="block text-xs font-semibold text-esisama-text">
              Password (8+ chars)
            </label>
            <input
              id="signup-password"
              v-model="form.password"
              type="password"
              required
              minlength="8"
              autocomplete="new-password"
              class="mt-1 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2 text-sm text-esisama-text focus:border-esisama-emerald focus:outline-none"
            />
          </div>

          <div>
            <label for="signup-confirm-password" class="block text-xs font-semibold text-esisama-text">
              Confirm Password
            </label>
            <input
              id="signup-confirm-password"
              v-model="form.confirmPassword"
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
        </div>

        <button
          type="submit"
          :disabled="loading || passwordMismatch"
          class="flex w-full items-center justify-center gap-2 rounded-lg bg-esisama-emerald px-4 py-2.5 text-sm font-semibold text-white transition-colors hover:bg-esisama-emerald-hover disabled:opacity-60"
        >
          <Store class="h-4 w-4" />
          <span>{{ loading ? 'Creating workspace...' : 'Create Free Trial Account' }}</span>
        </button>

        <div class="flex items-center justify-between border-t border-esisama-border pt-4 text-xs text-esisama-muted">
          <span class="flex items-center gap-1.5">
            <ShieldCheck class="h-3.5 w-3.5 text-esisama-emerald" />
            <span>Isolated tenant workspace · No credit card required</span>
          </span>
          <RouterLink to="/login" class="font-semibold text-esisama-emerald underline">
            Already registered? Sign In
          </RouterLink>
        </div>
      </form>
    </div>
  </div>
</template>
