import fs from 'node:fs';
import path from 'node:path';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import {
  assertAllowedInvokeChannel,
  buildHardenedWebPreferences,
  isNavigationOriginAllowed,
} from './preload-validators.js';
import { KeyboardWedgeInterceptor } from './scanner/barcode-scanner.js';
import { runUninstallBackupDialog } from './uninstall-backup.js';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const require = createRequire(import.meta.url);

interface ElectronAppLike {
  whenReady(): Promise<void>;
  getPath(name: 'userData' | 'logs' | 'appData' | 'desktop'): string;
  getVersion?(): string;
  on(event: string, listener: (...args: unknown[]) => void): void;
  quit(): void;
}

interface BrowserWindowLike {
  loadURL(url: string): Promise<void>;
  close(): void;
  webContents: {
    on(event: string, listener: (...args: unknown[]) => void): void;
    send(channel: string, payload: unknown): void;
    setWindowOpenHandler(handler: () => { action: 'deny' }): void;
  };
}

interface ElectronModuleLike {
  app: ElectronAppLike;
  BrowserWindow: new (opts: Record<string, unknown>) => BrowserWindowLike;
  ipcMain?: {
    handle(channel: string, handler: (...args: unknown[]) => unknown): void;
  };
  session?: {
    defaultSession?: {
      setPermissionRequestHandler(
        handler: (_wc: unknown, _permission: string, callback: (granted: boolean) => void) => void,
      ): void;
    };
  };
  dialog: {
    showErrorBox(title: string, content: string): void;
    showSaveDialog(opts: Record<string, unknown>): Promise<{ canceled: boolean; filePath?: string }>;
  };
}

let electronRef: ElectronModuleLike | null = null;

async function bootElectronShell(): Promise<void> {
  let electronMod: ElectronModuleLike;
  try {
    electronMod = require('electron') as ElectronModuleLike;
  } catch {
    throw new Error(
      'Electron runtime is not installed. Run "pnpm --filter @esisama/desktop add -D electron" outside the sandbox to launch the desktop shell.',
    );
  }

  electronRef = electronMod;
  const { app, BrowserWindow, ipcMain, session } = electronMod;
  await app.whenReady();

  // Deny all browser permission prompts (camera, microphone, geolocation, notifications).
  session?.defaultSession?.setPermissionRequestHandler((_wc, _permission, callback) => {
    callback(false);
  });

  if (process.argv.includes('--uninstall-backup')) {
    await runUninstallBackupDialog(electronMod);
    return;
  }

  if (!process.env.ESISAMA_DB_PATH && !process.env.WOOPOS_DB_PATH) {
    process.env.ESISAMA_DB_PATH = path.join(app.getPath('userData'), 'esisama-local.sqlite');
  }

  if (!process.env.ESISAMA_ENV_FILE && !process.env.WOOPOS_ENV_FILE) {
    const resourcesPath = (process as unknown as { resourcesPath?: string }).resourcesPath;
    const candidates = [
      path.join(app.getPath('userData'), '.env'),
      path.join(path.dirname(process.execPath), '.env'),
      ...(resourcesPath ? [path.join(resourcesPath, 'app.env')] : []),
    ];
    const found = candidates.find((p) => fs.existsSync(p));
    if (found) process.env.ESISAMA_ENV_FILE = found;
  }

  // Start the local 127.0.0.1 POS UI server in-process.
  const started = await import('./start-ui.js');

  const port = Number(process.env.ESISAMA_UI_PORT ?? process.env.WOOPOS_UI_PORT ?? 4173);
  const targetOrigin = `http://127.0.0.1:${port}`;

  if (ipcMain) {
    ipcMain.handle(assertAllowedInvokeChannel('esisama:get-runtime-info'), () => ({
      appVersion: app.getVersion?.() ?? '1.0.0',
      platform: process.platform,
      shell: 'electron',
    }));
    ipcMain.handle(assertAllowedInvokeChannel('esisama:get-update-gate'), () =>
      started.getUpdateGateStatus(),
    );
  }

  const win = new BrowserWindow({
    width: 1366,
    height: 860,
    minWidth: 1024,
    minHeight: 700,
    title: 'Esisama POS — Retail Terminal',
    autoHideMenuBar: true,
    webPreferences: buildHardenedWebPreferences(path.join(__dirname, 'preload.js')),
  });

  // Restrict all navigation, redirects, and popup windows strictly to the local loopback origin.
  win.webContents.setWindowOpenHandler(() => ({ action: 'deny' }));
  const guardNavigation = (event: unknown, url: unknown) => {
    const ev = event as { preventDefault?: () => void };
    if (typeof url !== 'string' || !isNavigationOriginAllowed(url, targetOrigin)) {
      ev.preventDefault?.();
    }
  };
  win.webContents.on('will-navigate', guardNavigation);
  win.webContents.on('will-redirect', guardNavigation);

  // Intercept keyboard-wedge hardware barcode bursts globally in the Electron shell.
  const wedge = new KeyboardWedgeInterceptor();
  wedge.onScan((scan) => {
    win.webContents.send('esisama:barcode-scan', scan);
  });
  win.webContents.on('before-input-event', (_event: unknown, input: unknown) => {
    const inp = input as { type?: string; key?: string };
    if (inp?.type === 'keyDown' && typeof inp.key === 'string') {
      wedge.handleKey(inp.key, Date.now());
    }
  });

  await win.loadURL(targetOrigin);

  app.on('window-all-closed', () => {
    app.quit();
  });
}

bootElectronShell().catch((err) => {
  const message = err instanceof Error ? err.stack || err.message : String(err);
  console.error('Failed to launch Esisama Electron shell:', err);
  const dbPath = process.env.ESISAMA_DB_PATH || process.env.WOOPOS_DB_PATH;
  const dataDir = dbPath ? path.dirname(dbPath) : null;
  if (dataDir) {
    try {
      fs.mkdirSync(dataDir, { recursive: true });
      fs.appendFileSync(path.join(dataDir, 'startup-error.log'), `[${new Date().toISOString()}] ${message}\n`);
    } catch {
      // ignore log write failure
    }
  }
  try {
    electronRef?.dialog.showErrorBox(
      'Esisama POS failed to start',
      `${err instanceof Error ? err.message : String(err)}\n\n` +
        `Place a .env file (with ESISAMA_ENV, ESISAMA_API_URL, etc.) in one of:\n` +
        `  • ${dataDir ?? '%APPDATA%\\Esisama POS'}\\.env\n` +
        `  • ${path.dirname(process.execPath)}\\.env\n\n` +
        (dataDir ? `Details logged to ${path.join(dataDir, 'startup-error.log')}` : ''),
    );
  } catch {
    // ignore dialog failure
  }
  process.exit(1);
});
