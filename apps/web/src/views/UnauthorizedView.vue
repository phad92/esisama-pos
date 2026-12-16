<script setup lang="ts">
import { useRoute, useRouter } from 'vue-router';
import { ShieldAlert } from 'lucide-vue-next';

const route = useRoute();
const router = useRouter();
</script>

<template>
  <div class="mx-auto max-w-lg rounded-esisama border border-esisama-border bg-esisama-surface p-6 text-center shadow-sm">
    <ShieldAlert class="mx-auto h-10 w-10 text-amber-500" />
    <h1 class="mt-3 text-lg font-bold text-esisama-text">Access Restricted</h1>
    <p class="mt-1.5 text-sm text-esisama-muted">
      Your active role does not include permission
      <code v-if="route.query.required" class="rounded bg-esisama-surface-alt px-1.5 py-0.5 font-mono text-xs">
        {{ route.query.required }}
      </code>
      required for this workspace view.
    </p>
    <button
      type="button"
      class="mt-4 rounded-lg bg-esisama-emerald px-4 py-2 text-xs font-semibold text-white hover:bg-esisama-emerald-hover"
      @click="router.push({ name: 'dashboard' })"
    >
      Return to Dashboard
    </button>
  </div>
</template>
