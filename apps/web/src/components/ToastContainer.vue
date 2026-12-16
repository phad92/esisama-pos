<script setup lang="ts">
import { X, CheckCircle2, AlertTriangle, Info, OctagonAlert } from 'lucide-vue-next';
import { useUiStore } from '@/stores/ui';

const ui = useUiStore();
</script>

<template>
  <div
    class="pointer-events-none fixed bottom-4 right-4 z-50 flex w-full max-w-sm flex-col gap-2"
    aria-live="polite"
  >
    <div
      v-for="toast in ui.toasts"
      :key="toast.id"
      class="pointer-events-auto flex items-start gap-3 rounded-esisama border bg-esisama-surface p-3.5 shadow-lg"
      :class="{
        'border-emerald-500/40': toast.level === 'success',
        'border-amber-500/40': toast.level === 'warning',
        'border-red-500/40': toast.level === 'error',
        'border-sky-500/40': toast.level === 'info',
      }"
    >
      <CheckCircle2 v-if="toast.level === 'success'" class="mt-0.5 h-4 w-4 shrink-0 text-emerald-500" />
      <AlertTriangle v-else-if="toast.level === 'warning'" class="mt-0.5 h-4 w-4 shrink-0 text-amber-500" />
      <OctagonAlert v-else-if="toast.level === 'error'" class="mt-0.5 h-4 w-4 shrink-0 text-red-500" />
      <Info v-else class="mt-0.5 h-4 w-4 shrink-0 text-sky-500" />

      <div class="min-w-0 flex-1">
        <p class="text-sm font-semibold text-esisama-text">{{ toast.title }}</p>
        <p v-if="toast.message" class="mt-0.5 text-xs text-esisama-muted">{{ toast.message }}</p>
        <p v-if="toast.requestId" class="mt-1 font-mono text-[10px] text-esisama-muted">
          Req ID: {{ toast.requestId }}
        </p>
      </div>

      <button
        type="button"
        class="rounded p-1 text-esisama-muted hover:bg-esisama-surface-alt hover:text-esisama-text"
        aria-label="Dismiss notification"
        @click="ui.dismissToast(toast.id)"
      >
        <X class="h-3.5 w-3.5" />
      </button>
    </div>
  </div>
</template>
