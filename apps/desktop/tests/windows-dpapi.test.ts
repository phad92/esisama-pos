import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import { createRequire } from 'node:module';
import os from 'node:os';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
import { openPosDatabase } from '../local-db/schema.js';
import { SqlitePosRepository } from '../local-db/sqlite-repository.js';
import {
  ElectronSafeStorageProtector,
  type ElectronSafeStorageLike,
} from '../electron/security/dpapi.js';

const require = createRequire(import.meta.url);

function makeTempDbDir(): string {
  return fs.mkdtempSync(path.join(os.tmpdir(), 'esisama-dpapi-'));
}

function cleanupTempDir(dir: string): void {
  try {
    fs.rmSync(dir, { recursive: true, force: true, maxRetries: 5, retryDelay: 50 });
  } catch {
    // Ignore transient Windows SQLite WAL handle release timing in temp dir cleanup
  }
}

function resolveElectronBinary(): string {
  const electronMod = require('electron') as unknown;
  if (typeof electronMod !== 'string' || !electronMod) {
    throw new Error('Expected electron package to export binary path');
  }
  return electronMod;
}

describe('Windows DPAPI (Electron safeStorage) & Secret Protection', () => {
  it(
    'encrypts terminal_secret in Electron Process 1 with real Windows safeStorage/DPAPI, persists across SQLite restart in Process 2, and rejects tampered payloads',
    { skip: process.platform !== 'win32' },
    () => {
      const dir = makeTempDbDir();
      const dbPath = path.join(dir, 'terminal.sqlite');
      const userDataDir = path.join(dir, 'electron-userdata');
      const script1Path = path.join(dir, 'electron-phase1.cjs');
      const script2Path = path.join(dir, 'electron-phase2.cjs');
      const terminalSecret = 'est_win_real_safestorage_dpapi_2026_!@#$%';

      const distRoot = path.resolve(import.meta.dirname, '..');
      const schemaUrl = pathToFileURL(path.join(distRoot, 'local-db', 'schema.js')).href;
      const repoUrl = pathToFileURL(path.join(distRoot, 'local-db', 'sqlite-repository.js')).href;
      const dpapiUrl = pathToFileURL(path.join(distRoot, 'electron', 'security', 'dpapi.js')).href;

      const phase1Source = `
const assert = require('node:assert/strict');
const { app, safeStorage } = require('electron');

app.setPath('userData', ${JSON.stringify(userDataDir)});
app.whenReady().then(async () => {
  try {
    const { openPosDatabase } = await import(${JSON.stringify(schemaUrl)});
    const { DEFAULT_TERMINAL_IDENTITY, SqlitePosRepository } = await import(${JSON.stringify(repoUrl)});
    const { ElectronSafeStorageProtector, InMemoryTestProtector } = await import(${JSON.stringify(dpapiUrl)});

    assert.equal(safeStorage.isEncryptionAvailable(), true);
    const protector = new ElectronSafeStorageProtector(safeStorage);
    const encrypted = protector.protect(${JSON.stringify(terminalSecret)});
    assert.ok(encrypted.startsWith('ss:'));
    assert.notEqual(encrypted, ${JSON.stringify(terminalSecret)});

    // Confirm real DPAPI-backed safeStorage payload cannot be decoded by InMemoryTestProtector
    assert.throws(() => new InMemoryTestProtector().unprotect(encrypted));

    const db = openPosDatabase(${JSON.stringify(dbPath)});
    try {
      const repo = new SqlitePosRepository(db);
      repo.setSetting('esisama_terminal_secret_enc', encrypted);
      repo.setTerminalIdentity({
        ...DEFAULT_TERMINAL_IDENTITY,
        branchCode: 'KUM01',
        terminalCode: 'T09',
      });
      repo.setSetting('esisama_onboarding_completed', 'true');
    } finally {
      db.close();
    }
    app.quit();
  } catch (err) {
    console.error(err);
    app.exit(1);
  }
});
`;

      const phase2Source = `
const assert = require('node:assert/strict');
const { app, safeStorage } = require('electron');

app.setPath('userData', ${JSON.stringify(userDataDir)});
app.whenReady().then(async () => {
  try {
    const { openPosDatabase } = await import(${JSON.stringify(schemaUrl)});
    const { SqlitePosRepository } = await import(${JSON.stringify(repoUrl)});
    const { ElectronSafeStorageProtector } = await import(${JSON.stringify(dpapiUrl)});

    assert.equal(safeStorage.isEncryptionAvailable(), true);
    const protector = new ElectronSafeStorageProtector(safeStorage);

    const db = openPosDatabase(${JSON.stringify(dbPath)});
    let storedCiphertext = null;
    try {
      const repo = new SqlitePosRepository(db);
      storedCiphertext = repo.getSetting('esisama_terminal_secret_enc');
      assert.ok(storedCiphertext);
      assert.ok(storedCiphertext.startsWith('ss:'));
      assert.equal(repo.getSetting('esisama_onboarding_completed'), 'true');
      const identity = repo.getTerminalIdentity();
      assert.equal(identity.branchCode, 'KUM01');
      assert.equal(identity.terminalCode, 'T09');
    } finally {
      db.close();
    }

    assert.equal(protector.unprotect(storedCiphertext), ${JSON.stringify(terminalSecret)});

    // Tampered ciphertext must fail DPAPI decryption
    const rawBytes = Buffer.from(storedCiphertext.slice(3), 'base64');
    rawBytes[rawBytes.length - 1] = rawBytes[rawBytes.length - 1] ^ 0xff;
    const tampered = 'ss:' + rawBytes.toString('base64');
    assert.throws(() => protector.unprotect(tampered));

    app.quit();
  } catch (err) {
    console.error(err);
    app.exit(1);
  }
});
`;

      try {
        fs.mkdirSync(userDataDir, { recursive: true });
        fs.writeFileSync(script1Path, phase1Source, 'utf8');
        fs.writeFileSync(script2Path, phase2Source, 'utf8');

        const electronPath = resolveElectronBinary();
        const childEnv: NodeJS.ProcessEnv = { ...process.env };
        delete childEnv.ELECTRON_RUN_AS_NODE;

        execFileSync(electronPath, [script1Path, `--user-data-dir=${userDataDir}`], {
          env: childEnv,
          stdio: 'pipe',
          timeout: 30_000,
        });

        execFileSync(electronPath, [script2Path, `--user-data-dir=${userDataDir}`], {
          env: childEnv,
          stdio: 'pipe',
          timeout: 30_000,
        });
      } finally {
        cleanupTempDir(dir);
      }
    },
  );

  it('supports ElectronSafeStorageProtector ss: round-trip, fail-closed unavailability, and SQLite persistence across close/reopen', () => {
    const dir = makeTempDbDir();
    const dbPath = path.join(dir, 'terminal-safestorage.sqlite');
    const terminalSecret = 'est_safe_storage_secret_2026_xyz';

    const xorKey = 0x5a;
    const mockSafeStorage: ElectronSafeStorageLike = {
      isEncryptionAvailable: () => true,
      encryptString: (plainText: string) => {
        const buf = Buffer.from(plainText, 'utf8');
        return Buffer.from(buf.map((b) => b ^ xorKey));
      },
      decryptString: (encrypted: Buffer) => {
        return Buffer.from(encrypted.map((b) => b ^ xorKey)).toString('utf8');
      },
    };

    try {
      const protector = new ElectronSafeStorageProtector(mockSafeStorage);
      const encrypted = protector.protect(terminalSecret);
      assert.ok(encrypted.startsWith('ss:'));
      assert.notEqual(encrypted, terminalSecret);
      assert.equal(protector.unprotect(encrypted), terminalSecret);

      const db = openPosDatabase(dbPath);
      try {
        const repo = new SqlitePosRepository(db);
        repo.setSetting('esisama_terminal_secret_enc', encrypted);
      } finally {
        db.close();
      }

      const reopenedDb = openPosDatabase(dbPath);
      try {
        const reopenedRepo = new SqlitePosRepository(reopenedDb);
        const stored = reopenedRepo.getSetting('esisama_terminal_secret_enc');
        assert.ok(stored);
        assert.ok(stored.startsWith('ss:'));
        const freshProtector = new ElectronSafeStorageProtector(mockSafeStorage);
        assert.equal(freshProtector.unprotect(stored), terminalSecret);
      } finally {
        reopenedDb.close();
      }

      assert.throws(
        () => protector.unprotect(Buffer.from(terminalSecret, 'utf8').toString('base64')),
        /not an Electron safeStorage payload/,
      );

      const unavailableProtector = new ElectronSafeStorageProtector({
        ...mockSafeStorage,
        isEncryptionAvailable: () => false,
      });
      assert.throws(
        () => unavailableProtector.protect(terminalSecret),
        /safeStorage encryption is unavailable/,
      );
    } finally {
      cleanupTempDir(dir);
    }
  });
});
