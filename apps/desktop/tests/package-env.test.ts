import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import test from 'node:test';
import { fileURLToPath, pathToFileURL } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(__dirname, '..', '..', '..', '..');
const scriptUrl = pathToFileURL(path.join(repoRoot, 'scripts', 'prepare-package-env.mjs')).href;

test('prepare-package-env allowlists safe config, blocks secrets, and supports --ci-defaults', async () => {
  const mod = (await import(scriptUrl)) as {
    preparePackageEnv: (opts?: Record<string, unknown>) => {
      sourceLabel: string;
      outPath: string;
      keys: string[];
    };
    parseEnvText: (raw: string) => Record<string, string>;
  };

  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'esisama-pkg-env-'));
  try {
    // 1. Valid non-secret production desktop config writes ONLY allowlisted keys
    const validSrc = path.join(tmpDir, 'valid.env');
    const validOut = path.join(tmpDir, 'valid-app.env');
    fs.writeFileSync(
      validSrc,
      [
        'ESISAMA_ENV=production',
        'ESISAMA_API_URL=https://api.esisama.test',
        'ESISAMA_PRINTER_NAME=POS-80',
        'ESISAMA_SHOP_TIN=C0001234567',
        'ESISAMA_SHOP_NAME="Accra Pilot Mart"',
        'ESISAMA_ENTITLEMENT_PUBLIC_KEY_PEM="-----BEGIN PUBLIC KEY-----\\nABC\\n-----END PUBLIC KEY-----"',
        'IGNORED_DEV_FLAG=1',
      ].join('\n'),
      'utf8',
    );
    const res = mod.preparePackageEnv({
      outPath: validOut,
      env: { ESISAMA_PACKAGE_ENV_FILE: validSrc },
    });
    assert.deepEqual(res.keys, [
      'ESISAMA_API_URL',
      'ESISAMA_ENTITLEMENT_PUBLIC_KEY_PEM',
      'ESISAMA_ENV',
      'ESISAMA_PRINTER_NAME',
      'ESISAMA_SHOP_NAME',
      'ESISAMA_SHOP_TIN',
    ]);
    const written = mod.parseEnvText(fs.readFileSync(validOut, 'utf8'));
    assert.equal(written.IGNORED_DEV_FLAG, undefined);
    assert.equal(written.ESISAMA_SHOP_NAME, 'Accra Pilot Mart');

    // 2. Rejects any secret or server credential in source file
    const forbiddenEntries = [
      'JWT_SECRET_KEY=super-secret',
      'DATABASE_URL=postgresql+psycopg://user:pass@host/db',
      'ESISAMA_TERMINAL_SECRET=est_123456',
      'ENTITLEMENT_ED25519_PRIVATE_KEY_PEM=secret-key',
      'MOMO_WEBHOOK_SECRET=momo-secret',
    ];
    for (const badLine of forbiddenEntries) {
      const badSrc = path.join(tmpDir, 'bad.env');
      const badOut = path.join(tmpDir, 'bad-app.env');
      fs.writeFileSync(
        badSrc,
        ['ESISAMA_ENV=development', 'ESISAMA_SHOP_NAME=Test', badLine].join('\n'),
        'utf8',
      );
      assert.throws(
        () =>
          mod.preparePackageEnv({
            outPath: badOut,
            env: { ESISAMA_PACKAGE_ENV_FILE: badSrc },
          }),
        /secret or server keys must never be bundled/i,
      );
    }

    // 3. --ci-defaults emits valid non-secret defaults without a source file
    const ciOut = path.join(tmpDir, 'ci-app.env');
    const ciRes = mod.preparePackageEnv({ ciDefaults: true, outPath: ciOut });
    assert.equal(ciRes.sourceLabel, '--ci-defaults');
    const ciWritten = mod.parseEnvText(fs.readFileSync(ciOut, 'utf8'));
    assert.equal(ciWritten.ESISAMA_ENV, 'development');
    assert.equal(ciWritten.ESISAMA_GRA_MODE, 'mock');
    assert.equal(ciWritten.ESISAMA_UI_PORT, '4173');
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
});
