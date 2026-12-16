import fs from 'node:fs';
import { createRequire } from 'node:module';
import {
  ElectronSafeStorageProtector,
  InMemoryTestProtector,
  WindowsDpapiProtector,
  type ElectronSafeStorageLike,
  type SecretProtector,
} from './security/dpapi.js';
import {
  MemoryPrinterTransport,
  RetryingPrinterTransport,
  WindowsSpoolerTransport,
  type RawPrinterTransport,
} from './printing/windows-spooler.js';
import {
  HttpGraEvatClient,
  MockGraEvatClient,
  StubGraEvatClient,
  UnconfiguredGraEvatClient,
  type GraEvatClient,
  type GraEvatMode,
} from './sync/gra-evat.js';

export type RuntimeEnvironment = 'development' | 'production';

export interface ResolvedRuntimeConfig {
  env: RuntimeEnvironment;
  port: number;
  terminalId: string;
  apiUrl: string | null;
  terminalSecret: string;
  graMode: GraEvatMode;
  graUrl: string | null;
  graKey: string | null;
  printerName: string;
  shopName: string;
  shopTin: string | null;
  entitlementPublicKeyPem: string | null;
  allowDemoSeeding: boolean;
}

function isLocalhostHttp(urlStr: string): boolean {
  try {
    const u = new URL(urlStr);
    return u.protocol === 'http:' && (u.hostname === 'localhost' || u.hostname === '127.0.0.1' || u.hostname === '::1');
  } catch {
    return false;
  }
}

export function loadEnvFiles(candidatePaths: string[], targetEnv: NodeJS.ProcessEnv = process.env): string | null {
  for (const filePath of candidatePaths) {
    if (!filePath || !fs.existsSync(filePath)) continue;
    const raw = fs.readFileSync(filePath, 'utf8');
    for (const rawLine of raw.split(/\r?\n/)) {
      const line = rawLine.trim();
      if (!line || line.startsWith('#')) continue;
      const eq = line.indexOf('=');
      if (eq <= 0) continue;
      const key = line.slice(0, eq).trim();
      if (!key || targetEnv[key] !== undefined) continue;
      let val = line.slice(eq + 1).trim();
      if ((val.startsWith('"') && val.endsWith('"')) || (val.startsWith("'") && val.endsWith("'"))) {
        val = val.slice(1, -1);
      } else {
        val = val.replace(/\s+#.*$/, '').trim();
      }
      targetEnv[key] = val;
    }
    return filePath;
  }
  return null;
}

function pickEnv(env: NodeJS.ProcessEnv, primary: string, legacy?: string): string | undefined {
  return env[primary]?.trim() || (legacy ? env[legacy]?.trim() : undefined);
}

/**
 * Resolves and validates Esisama runtime configuration (with staged WOOPOS_* fallback).
 * Fails closed if ESISAMA_ENV is missing or unrecognized.
 */
export function resolveRuntimeConfig(env: NodeJS.ProcessEnv): ResolvedRuntimeConfig {
  const rawEnv = pickEnv(env, 'ESISAMA_ENV', 'WOOPOS_ENV');
  if (rawEnv !== 'production' && rawEnv !== 'development') {
    throw new Error(
      `Startup aborted: ESISAMA_ENV must be explicitly set to 'production' or 'development' (got '${rawEnv ?? ''}')`,
    );
  }
  const mode: RuntimeEnvironment = rawEnv;
  const port = Number(pickEnv(env, 'ESISAMA_UI_PORT', 'WOOPOS_UI_PORT') ?? 4173);
  const terminalId =
    pickEnv(env, 'ESISAMA_TERMINAL_ID', 'WOOPOS_TERMINAL_ID') ??
    '0193b6e0-1111-7000-8000-000000000001';
  if (!/^[a-z0-9][a-z0-9_-]{1,63}$/i.test(terminalId)) {
    throw new Error(`Invalid ESISAMA_TERMINAL_ID "${terminalId}": must be 2-64 alphanumeric/dash/underscore characters`);
  }

  const rawGraMode = pickEnv(env, 'ESISAMA_GRA_MODE') ?? (mode === 'production' ? 'production' : 'mock');
  const graMode: GraEvatMode =
    rawGraMode === 'production' || rawGraMode === 'sandbox' ? rawGraMode : 'mock';

  const entitlementPublicKeyPem =
    pickEnv(env, 'ESISAMA_ENTITLEMENT_PUBLIC_KEY_PEM')?.replace(/\\n/g, '\n') ?? null;

  if (mode === 'production') {
    const apiUrl = pickEnv(env, 'ESISAMA_API_URL', 'WOOPOS_WP_URL');
    const terminalSecret = pickEnv(env, 'ESISAMA_TERMINAL_SECRET', 'WOOPOS_HMAC_SECRET');
    const printerName = pickEnv(env, 'ESISAMA_PRINTER_NAME', 'WOOPOS_PRINTER_NAME');
    const shopTin = pickEnv(env, 'ESISAMA_SHOP_TIN', 'WOOPOS_SHOP_TIN');

    const missing: string[] = [];
    if (!apiUrl) missing.push('ESISAMA_API_URL');
    if (!terminalSecret) missing.push('ESISAMA_TERMINAL_SECRET');
    if (!printerName) missing.push('ESISAMA_PRINTER_NAME');
    if (!shopTin) missing.push('ESISAMA_SHOP_TIN');

    if (missing.length > 0) {
      throw new Error(
        `Production startup aborted: missing required environment variables: ${missing.join(', ')}`,
      );
    }

    if (!apiUrl!.startsWith('https://')) {
      throw new Error('Production startup aborted: ESISAMA_API_URL must use https://');
    }
    const graUrl = pickEnv(env, 'ESISAMA_GRA_URL', 'WOOPOS_GRA_URL') ?? null;
    if (graUrl && !graUrl.startsWith('https://')) {
      throw new Error('Production startup aborted: ESISAMA_GRA_URL must use https://');
    }
    if (!/^[A-Z0-9-]{6,20}$/i.test(shopTin!)) {
      throw new Error('Production startup aborted: ESISAMA_SHOP_TIN has invalid format');
    }

    return {
      env: 'production',
      port,
      terminalId,
      apiUrl: apiUrl!,
      terminalSecret: terminalSecret!,
      graMode,
      graUrl,
      graKey: pickEnv(env, 'ESISAMA_GRA_KEY', 'WOOPOS_GRA_KEY') ?? null,
      printerName: printerName!,
      shopName: pickEnv(env, 'ESISAMA_SHOP_NAME', 'WOOPOS_SHOP_NAME') ?? 'Esisama Merchant',
      shopTin: shopTin!,
      entitlementPublicKeyPem,
      allowDemoSeeding: false,
    };
  }

  const devApiUrl = pickEnv(env, 'ESISAMA_API_URL', 'WOOPOS_WP_URL') ?? null;
  if (devApiUrl && !devApiUrl.startsWith('https://') && !isLocalhostHttp(devApiUrl)) {
    throw new Error(
      'Development startup aborted: remote ESISAMA_API_URL must use https:// (plain http:// is only allowed for localhost/127.0.0.1)',
    );
  }

  return {
    env: 'development',
    port,
    terminalId,
    apiUrl: devApiUrl,
    terminalSecret: pickEnv(env, 'ESISAMA_TERMINAL_SECRET', 'WOOPOS_HMAC_SECRET') ?? 'local-dev-terminal-secret',
    graMode,
    graUrl: pickEnv(env, 'ESISAMA_GRA_URL', 'WOOPOS_GRA_URL') ?? null,
    graKey: pickEnv(env, 'ESISAMA_GRA_KEY', 'WOOPOS_GRA_KEY') ?? null,
    printerName: pickEnv(env, 'ESISAMA_PRINTER_NAME', 'WOOPOS_PRINTER_NAME') ?? 'Generic / Text Only',
    shopName: pickEnv(env, 'ESISAMA_SHOP_NAME', 'WOOPOS_SHOP_NAME') ?? 'Esisama Retail Ghana (Dev)',
    shopTin: pickEnv(env, 'ESISAMA_SHOP_TIN', 'WOOPOS_SHOP_TIN') ?? null,
    entitlementPublicKeyPem,
    allowDemoSeeding: (pickEnv(env, 'ESISAMA_ALLOW_DEMO', 'WOOPOS_ALLOW_DEMO') ?? '0') === '1',
  };
}

export function createRuntimeAdapters(cfg: ResolvedRuntimeConfig): {
  protector: SecretProtector;
  printer: RawPrinterTransport;
  graClient: GraEvatClient;
} {
  if (cfg.env === 'production') {
    let protector: SecretProtector | null = null;
    if (process.versions.electron) {
      try {
        const req = createRequire(import.meta.url);
        const electronMod = req('electron') as { safeStorage?: ElectronSafeStorageLike };
        if (electronMod.safeStorage?.isEncryptionAvailable()) {
          protector = new ElectronSafeStorageProtector(electronMod.safeStorage);
        }
      } catch {
        // Fall back to WindowsDpapiProtector if safeStorage cannot be loaded
      }
    }
    return {
      protector: protector ?? new WindowsDpapiProtector(),
      printer: new RetryingPrinterTransport(new WindowsSpoolerTransport(), 3, 150),
      graClient:
        cfg.graUrl && cfg.graKey
          ? new HttpGraEvatClient(cfg.graUrl, cfg.graKey, cfg.graMode)
          : new UnconfiguredGraEvatClient(),
    };
  }

  return {
    protector: new InMemoryTestProtector(),
    printer: new RetryingPrinterTransport(new MemoryPrinterTransport(), 2, 10),
    graClient:
      cfg.graUrl && cfg.graKey
        ? new HttpGraEvatClient(cfg.graUrl, cfg.graKey, cfg.graMode)
        : cfg.graMode === 'mock'
          ? new MockGraEvatClient('accepted')
          : new StubGraEvatClient(false),
  };
}
