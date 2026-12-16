export const ALLOWED_IPC_INVOKE_CHANNELS = [
  'esisama:get-runtime-info',
  'esisama:get-update-gate',
] as const;

export const ALLOWED_IPC_EVENT_CHANNELS = ['esisama:barcode-scan'] as const;

export type AllowedInvokeChannel = (typeof ALLOWED_IPC_INVOKE_CHANNELS)[number];
export type AllowedEventChannel = (typeof ALLOWED_IPC_EVENT_CHANNELS)[number];

export interface ValidatedBarcodeScan {
  barcode: string;
  source: 'keyboard-wedge' | 'usb-com' | 'hid-pos';
  scannedAt: string;
}

export function assertAllowedInvokeChannel(channel: string): AllowedInvokeChannel {
  if (!(ALLOWED_IPC_INVOKE_CHANNELS as readonly string[]).includes(channel)) {
    throw new Error(`Rejected disallowed IPC invoke channel: ${channel}`);
  }
  return channel as AllowedInvokeChannel;
}

export function assertAllowedEventChannel(channel: string): AllowedEventChannel {
  if (!(ALLOWED_IPC_EVENT_CHANNELS as readonly string[]).includes(channel)) {
    throw new Error(`Rejected disallowed IPC event channel: ${channel}`);
  }
  return channel as AllowedEventChannel;
}

export function validateBarcodeScanPayload(raw: unknown): ValidatedBarcodeScan {
  if (!raw || typeof raw !== 'object') {
    throw new RangeError('Barcode scan payload must be an object.');
  }
  const obj = raw as Record<string, unknown>;
  const barcode = typeof obj.barcode === 'string' ? obj.barcode.trim() : '';
  if (!barcode || barcode.length > 128 || /[\x00-\x1f\x7f]/.test(barcode)) {
    throw new RangeError('Invalid barcode scan string.');
  }
  const source =
    obj.source === 'usb-com' || obj.source === 'hid-pos' ? obj.source : 'keyboard-wedge';
  const scannedAt =
    typeof obj.scannedAt === 'string' && !Number.isNaN(Date.parse(obj.scannedAt))
      ? obj.scannedAt
      : new Date().toISOString();
  return { barcode, source, scannedAt };
}

export function isNavigationOriginAllowed(targetUrl: string, allowedOrigin: string): boolean {
  try {
    const parsed = new URL(targetUrl);
    return parsed.origin === allowedOrigin;
  } catch {
    return false;
  }
}

export function buildHardenedWebPreferences(preloadPath: string): {
  preload: string;
  contextIsolation: true;
  nodeIntegration: false;
  sandbox: true;
  webSecurity: true;
  allowRunningInsecureContent: false;
  experimentalFeatures: false;
} {
  return {
    preload: preloadPath,
    contextIsolation: true,
    nodeIntegration: false,
    sandbox: true,
    webSecurity: true,
    allowRunningInsecureContent: false,
    experimentalFeatures: false,
  };
}
