import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

export interface SharedE2EState {
  tenantId?: string;
  branchId?: string;
  branchCode?: string;
  registerId?: string;
  terminalId?: string;
  terminalCode?: string;
  terminalSecret?: string;
  provisionedTerminalId?: string;
  provisionedTerminalSecret?: string;
  productId?: string;
  variantId?: string;
  productName?: string;
  sku?: string;
  barcode?: string;
  cashierId?: string;
  cashierPin?: string;
  adminUserId?: string;
  taxConfigurationId?: string;
  shiftId?: string;
  desktopSaleId?: string;
}

const STATE_FILE = path.join(os.tmpdir(), 'esisama-e2e-shared-state.json');

export function readSharedE2EState(): SharedE2EState {
  if (!fs.existsSync(STATE_FILE)) return {};
  return JSON.parse(fs.readFileSync(STATE_FILE, 'utf8')) as SharedE2EState;
}

export function writeSharedE2EState(patch: Partial<SharedE2EState>): SharedE2EState {
  const current = readSharedE2EState();
  const next = { ...current, ...patch };
  fs.writeFileSync(STATE_FILE, JSON.stringify(next, null, 2), 'utf8');
  return next;
}
