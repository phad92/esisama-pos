import path from 'node:path';
import { fileURLToPath } from 'node:url';
import type { Config } from 'tailwindcss';

const rootDir = path.dirname(fileURLToPath(import.meta.url)).replace(/\\/g, '/');

const config: Config = {
  content: [
    `${rootDir}/index.html`,
    `${rootDir}/src/**/*.{vue,ts,tsx}`,
  ],
  darkMode: 'class',
  theme: {
    extend: {
      colors: {
        esisama: {
          bg: 'var(--bg)',
          surface: 'var(--surface)',
          'surface-alt': 'var(--surface-2)',
          border: 'var(--border)',
          text: 'var(--text)',
          muted: 'var(--muted)',
          emerald: 'var(--emerald)',
          'emerald-hover': 'var(--emerald-hover)',
          gold: 'var(--gold)',
          danger: 'var(--danger)',
        },
      },
      fontFamily: {
        sans: ['Inter', 'Segoe UI', 'system-ui', '-apple-system', 'sans-serif'],
        mono: ['Cascadia Mono', 'Consolas', 'ui-monospace', 'monospace'],
      },
      borderRadius: {
        esisama: 'var(--radius)',
      },
    },
  },
  plugins: [],
};

export default config;
