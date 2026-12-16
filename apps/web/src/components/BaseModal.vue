<script setup lang="ts">
import { onMounted, onUnmounted } from 'vue';
import { X } from 'lucide-vue-next';

const props = withDefaults(
  defineProps<{
    open: boolean;
    title: string;
    subtitle?: string;
    maxWidthClass?: string;
  }>(),
  { maxWidthClass: 'max-w-lg' },
);

const emit = defineEmits<{
  close: [];
}>();

function onKeydown(event: KeyboardEvent): void {
  if (event.key === 'Escape' && props.open) {
    emit('close');
  }
}

onMounted(() => window.addEventListener('keydown', onKeydown));
onUnmounted(() => window.removeEventListener('keydown', onKeydown));
</script>

<template>
  <Teleport to="body">
    <div
      v-if="open"
      class="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/60 p-4 backdrop-blur-sm"
      role="dialog"
      aria-modal="true"
      :aria-label="title"
      @click.self="emit('close')"
    >
      <div
        class="w-full rounded-esisama border border-esisama-border bg-esisama-surface shadow-2xl"
        :class="maxWidthClass"
      >
        <header class="flex items-start justify-between gap-4 border-b border-esisama-border px-5 py-4">
          <div>
            <h2 class="text-base font-semibold text-esisama-text">{{ title }}</h2>
            <p v-if="subtitle" class="mt-0.5 text-xs text-esisama-muted">{{ subtitle }}</p>
          </div>
          <button
            type="button"
            class="rounded-lg p-1 text-esisama-muted hover:bg-esisama-surface-alt hover:text-esisama-text"
            aria-label="Close modal"
            @click="emit('close')"
          >
            <X class="h-4 w-4" />
          </button>
        </header>
        <div class="max-h-[75vh] overflow-y-auto px-5 py-4">
          <slot />
        </div>
        <footer v-if="$slots.footer" class="flex justify-end gap-2 border-t border-esisama-border px-5 py-3">
          <slot name="footer" />
        </footer>
      </div>
    </div>
  </Teleport>
</template>
