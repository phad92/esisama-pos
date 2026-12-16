import crypto from 'node:crypto';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { DatabaseSync } from 'node:sqlite';

const ESISAMA_BACKUP_MAGIC = Buffer.from('ESISAMABAK1', 'ascii');
const LEGACY_BACKUP_MAGIC = Buffer.from('WOOPOSBAK1', 'ascii');
const SALT_BYTES = 16;
const IV_BYTES = 12;
const TAG_BYTES = 16;

function deriveBackupKey(passphrase: string, salt: Buffer): Buffer {
  return crypto.scryptSync(passphrase, salt, 32);
}

/**
 * Creates a transient SQLite WAL snapshot via VACUUM INTO, encrypts it with
 * AES-256-GCM using a scrypt-derived key, and immediately deletes the temp file.
 */
export function createEncryptedSqliteBackupBuffer(
  db: DatabaseSync,
  passphrase: string,
): { fileName: string; buffer: Buffer } {
  if (passphrase.length < 8) {
    throw new RangeError('Backup passphrase must be at least 8 characters.');
  }
  const stamp = new Date().toISOString().replace(/[:.]/g, '-');
  const tmpPath = path.join(os.tmpdir(), `esisama-tmp-${crypto.randomUUID()}.sqlite`);
  const escaped = tmpPath.replace(/'/g, "''");

  try {
    db.exec(`VACUUM INTO '${escaped}';`);
    const plain = fs.readFileSync(tmpPath);
    const salt = crypto.randomBytes(SALT_BYTES);
    const iv = crypto.randomBytes(IV_BYTES);
    const key = deriveBackupKey(passphrase, salt);
    const cipher = crypto.createCipheriv('aes-256-gcm', key, iv);
    const ciphertext = Buffer.concat([cipher.update(plain), cipher.final()]);
    const tag = cipher.getAuthTag();
    return {
      fileName: `esisama-backup-${stamp}.esisamabak`,
      buffer: Buffer.concat([ESISAMA_BACKUP_MAGIC, salt, iv, tag, ciphertext]),
    };
  } finally {
    try {
      if (fs.existsSync(tmpPath)) fs.unlinkSync(tmpPath);
    } catch {
      // ignore cleanup error
    }
  }
}

/**
 * Decrypts a `.esisamabak` (or legacy `.wooposbak`) payload created by `createEncryptedSqliteBackupBuffer`.
 */
export function decryptSqliteBackupBuffer(payload: Buffer, passphrase: string): Buffer {
  const hasEsisamaMagic =
    payload.length > ESISAMA_BACKUP_MAGIC.length &&
    payload.subarray(0, ESISAMA_BACKUP_MAGIC.length).equals(ESISAMA_BACKUP_MAGIC);
  const hasLegacyMagic =
    !hasEsisamaMagic &&
    payload.length > LEGACY_BACKUP_MAGIC.length &&
    payload.subarray(0, LEGACY_BACKUP_MAGIC.length).equals(LEGACY_BACKUP_MAGIC);

  if (!hasEsisamaMagic && !hasLegacyMagic) {
    throw new RangeError('Invalid Esisama encrypted backup file.');
  }

  const magicLen = hasEsisamaMagic ? ESISAMA_BACKUP_MAGIC.length : LEGACY_BACKUP_MAGIC.length;
  const minLen = magicLen + SALT_BYTES + IV_BYTES + TAG_BYTES + 1;
  if (payload.length < minLen) {
    throw new RangeError('Invalid Esisama encrypted backup file.');
  }

  let offset = magicLen;
  const salt = payload.subarray(offset, offset + SALT_BYTES);
  offset += SALT_BYTES;
  const iv = payload.subarray(offset, offset + IV_BYTES);
  offset += IV_BYTES;
  const tag = payload.subarray(offset, offset + TAG_BYTES);
  offset += TAG_BYTES;
  const ciphertext = payload.subarray(offset);

  const key = deriveBackupKey(passphrase, salt);
  const decipher = crypto.createDecipheriv('aes-256-gcm', key, iv);
  decipher.setAuthTag(tag);
  try {
    return Buffer.concat([decipher.update(ciphertext), decipher.final()]);
  } catch {
    throw new RangeError('Incorrect passphrase or corrupted backup file.');
  }
}

/**
 * Decrypts an `.esisamabak` payload, validates SQLite `PRAGMA integrity_check(1)`,
 * and stages an atomic `.pending-restore` file beside `dbPath`.
 */
export function verifyAndStageSqliteRestore(
  encryptedPayload: Buffer,
  passphrase: string,
  dbPath: string,
): { integrityOk: boolean; pendingRestorePath: string } {
  const plainSqlite = decryptSqliteBackupBuffer(encryptedPayload, passphrase);
  const tmpRestorePath = path.join(os.tmpdir(), `esisama-restore-${crypto.randomUUID()}.sqlite`);
  const pendingRestorePath = `${dbPath}.pending-restore`;
  try {
    fs.writeFileSync(tmpRestorePath, plainSqlite);
    const checkDb = new DatabaseSync(tmpRestorePath, { readOnly: true });
    let integrityOk = false;
    try {
      const row = checkDb.prepare('PRAGMA integrity_check(1)').get() as { integrity_check?: string } | undefined;
      integrityOk = row?.integrity_check === 'ok';
    } finally {
      checkDb.close();
    }
    if (!integrityOk) {
      throw new Error('Decrypted backup failed integrity check and cannot be restored.');
    }
    const stagedTmp = `${pendingRestorePath}.tmp-${crypto.randomUUID()}`;
    fs.copyFileSync(tmpRestorePath, stagedTmp);
    fs.renameSync(stagedTmp, pendingRestorePath);
    return { integrityOk: true, pendingRestorePath };
  } finally {
    try {
      if (fs.existsSync(tmpRestorePath)) fs.unlinkSync(tmpRestorePath);
    } catch {
      // ignore cleanup error
    }
  }
}

/**
 * Atomically swaps any staged `.pending-restore` into `dbPath` before opening SQLite.
 */
export function applyPendingRestoreIfPresent(dbPath: string): boolean {
  const pendingRestorePath = `${dbPath}.pending-restore`;
  if (!fs.existsSync(pendingRestorePath)) {
    return false;
  }
  for (const suffix of ['-wal', '-shm']) {
    if (fs.existsSync(`${dbPath}${suffix}`)) {
      fs.unlinkSync(`${dbPath}${suffix}`);
    }
  }
  fs.renameSync(pendingRestorePath, dbPath);
  return true;
}

/**
 * Writes an encrypted `.esisamabak` snapshot to `targetDir` and prunes older snapshots.
 */
export function runPeriodicEncryptedBackup(
  db: DatabaseSync,
  targetDir: string,
  passphrase: string,
  retainCount = 7,
): { fileName: string; filePath: string; sizeBytes: number } {
  fs.mkdirSync(targetDir, { recursive: true });
  const { fileName, buffer } = createEncryptedSqliteBackupBuffer(db, passphrase);
  const filePath = path.join(targetDir, fileName);
  fs.writeFileSync(filePath, buffer);

  const files = fs
    .readdirSync(targetDir)
    .filter(
      (f) =>
        (f.startsWith('esisama-backup-') && f.endsWith('.esisamabak')) ||
        (f.startsWith('woopos-backup-') && f.endsWith('.wooposbak')),
    )
    .sort()
    .reverse();

  for (const old of files.slice(Math.max(1, retainCount))) {
    try {
      fs.unlinkSync(path.join(targetDir, old));
    } catch {
      // ignore prune error
    }
  }

  return { fileName, filePath, sizeBytes: buffer.length };
}

/**
 * Performs an online SQLite WAL backup using VACUUM INTO and prunes old backups.
 */
export function createSqliteBackup(
  db: DatabaseSync,
  backupDir: string,
  retainCount = 10,
): string {
  fs.mkdirSync(backupDir, { recursive: true });
  const stamp = new Date().toISOString().replace(/[:.]/g, '-');
  const destPath = path.join(backupDir, `esisama-backup-${stamp}.sqlite`);
  const escaped = destPath.replace(/'/g, "''");

  db.exec(`VACUUM INTO '${escaped}';`);

  const files = fs
    .readdirSync(backupDir)
    .filter((f) => (f.startsWith('esisama-backup-') || f.startsWith('woopos-backup-')) && f.endsWith('.sqlite'))
    .sort()
    .reverse();

  for (const old of files.slice(retainCount)) {
    fs.unlinkSync(path.join(backupDir, old));
  }

  return destPath;
}
