<script setup lang="ts">
defineProps<{
  label: string;
  value: string;
  subtitle?: string;
  accent?: 'emerald' | 'gold' | 'danger' | 'neutral';
}>();
</script>

<template>
  <article
    class="rounded-esisama border border-esisama-border bg-esisama-surface p-4 shadow-sm transition-colors"
  >
    <div class="flex items-start justify-between gap-2">
      <p class="text-xs font-semibold uppercase tracking-wider text-esisama-muted">
        {{ label }}
      </p>
      <slot name="badge" />
    </div>
    <p
      class="mt-2 text-2xl font-bold tracking-tight tabular-money"
      :class="{
        'text-esisama-emerald': accent === 'emerald',
        'text-esisama-gold': accent === 'gold',
        'text-esisama-danger': accent === 'danger',
        'text-esisama-text': !accent || accent === 'neutral',
      }"
    >
      {{ value }}
    </p>
    <p v-if="subtitle" class="mt-1 text-xs text-esisama-muted">
      {{ subtitle }}
    </p>
  </article>
</template>
