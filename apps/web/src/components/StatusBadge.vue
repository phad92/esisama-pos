<script setup lang="ts">
import { computed } from 'vue';

export type BadgeTone = 'success' | 'warning' | 'danger' | 'info' | 'neutral';

const props = withDefaults(
  defineProps<{
    tone?: BadgeTone;
    label: string;
  }>(),
  { tone: 'neutral' },
);

const toneClasses = computed(() => {
  switch (props.tone) {
    case 'success':
      return 'bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 border-emerald-500/30';
    case 'warning':
      return 'bg-amber-500/15 text-amber-800 dark:text-amber-300 border-amber-500/30';
    case 'danger':
      return 'bg-red-500/15 text-red-700 dark:text-red-300 border-red-500/30';
    case 'info':
      return 'bg-sky-500/15 text-sky-700 dark:text-sky-300 border-sky-500/30';
    default:
      return 'bg-slate-500/15 text-slate-700 dark:text-slate-300 border-slate-500/30';
  }
});
</script>

<template>
  <span
    class="inline-flex items-center rounded-full border px-2.5 py-0.5 text-xs font-semibold tracking-wide"
    :class="toneClasses"
  >
    {{ label }}
  </span>
</template>
