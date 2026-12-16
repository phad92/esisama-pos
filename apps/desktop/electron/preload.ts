// Sandboxed Electron preload bridge (contextIsolation=true, nodeIntegration=false, sandbox=true).
// Zero Node.js globals, fs, sqlite, or secrets are exposed to the renderer.
import { createRequire } from 'node:module';
import {
  assertAllowedEventChannel,
  assertAllowedInvokeChannel,
  validateBarcodeScanPayload,
  type ValidatedBarcodeScan,
} from './preload-validators.js';

export const ESISAMA_SHELL_VERSION = '1.0.0';

interface ElectronPreloadApi {
  contextBridge: {
    exposeInMainWorld(key: string, api: Record<string, unknown>): void;
  };
  ipcRenderer: {
    invoke(channel: string, ...args: unknown[]): Promise<unknown>;
    on(channel: string, listener: (_event: unknown, payload: unknown) => void): void;
    removeListener(channel: string, listener: (_event: unknown, payload: unknown) => void): void;
  };
}

const require = createRequire(import.meta.url);
try {
  const electron = require('electron') as Partial<ElectronPreloadApi>;
  if (electron.contextBridge && electron.ipcRenderer) {
    const { contextBridge, ipcRenderer } = electron;
    contextBridge.exposeInMainWorld('esisamaDesktop', {
      shellVersion: ESISAMA_SHELL_VERSION,
      getRuntimeInfo: () => ipcRenderer.invoke(assertAllowedInvokeChannel('esisama:get-runtime-info')),
      getUpdateGate: () => ipcRenderer.invoke(assertAllowedInvokeChannel('esisama:get-update-gate')),
      onBarcodeScan: (callback: (scan: ValidatedBarcodeScan) => void) => {
        if (typeof callback !== 'function') {
          throw new TypeError('onBarcodeScan requires a callback function');
        }
        const channel = assertAllowedEventChannel('esisama:barcode-scan');
        const wrapped = (_event: unknown, rawPayload: unknown) => {
          try {
            callback(validateBarcodeScanPayload(rawPayload));
          } catch {
            // Drop malformed IPC payloads safely
          }
        };
        ipcRenderer.on(channel, wrapped);
        return () => ipcRenderer.removeListener(channel, wrapped);
      },
    });
  }
} catch {
  // Running outside Electron runtime (e.g. unit tests)
}
