import { ref } from 'vue';
import { defineStore } from 'pinia';
import { generateUuidV7 } from '@/utils/uuidv7';

export type ToastLevel = 'success' | 'info' | 'warning' | 'error';

export interface UiToast {
  id: string;
  level: ToastLevel;
  title: string;
  message?: string;
  requestId?: string;
}

export const useUiStore = defineStore('ui', () => {
  const toasts = ref<UiToast[]>([]);
  const theme = ref<'light' | 'dark'>('light');
  const sidebarOpen = ref<boolean>(true);

  function pushToast(toast: Omit<UiToast, 'id'>): void {
    const id = generateUuidV7();
    toasts.value.push({ id, ...toast });
    setTimeout(() => {
      dismissToast(id);
    }, 6000);
  }

  function dismissToast(id: string): void {
    toasts.value = toasts.value.filter((t) => t.id !== id);
  }

  function toggleTheme(): void {
    theme.value = theme.value === 'light' ? 'dark' : 'light';
    if (typeof document !== 'undefined') {
      document.documentElement.classList.toggle('dark', theme.value === 'dark');
    }
  }

  function toggleSidebar(): void {
    sidebarOpen.value = !sidebarOpen.value;
  }

  return {
    toasts,
    theme,
    sidebarOpen,
    pushToast,
    dismissToast,
    toggleTheme,
    toggleSidebar,
  };
});
