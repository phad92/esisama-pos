export function formatUtcTimestamp(isoUtc: string | null | undefined): string {
  if (!isoUtc) return '—';
  const parsed = Date.parse(isoUtc);
  if (!Number.isFinite(parsed)) return isoUtc;
  const d = new Date(parsed);
  const yyyy = d.getUTCFullYear();
  const mm = String(d.getUTCMonth() + 1).padStart(2, '0');
  const dd = String(d.getUTCDate()).padStart(2, '0');
  const hh = String(d.getUTCHours()).padStart(2, '0');
  const min = String(d.getUTCMinutes()).padStart(2, '0');
  return `${yyyy}-${mm}-${dd} ${hh}:${min} UTC`;
}

export function todayUtcDateString(): string {
  return new Date().toISOString().slice(0, 10);
}
