from datetime import UTC, datetime


def utc_now() -> datetime:
    """Return current timezone-aware UTC timestamp."""
    return datetime.now(UTC)


def ensure_utc(dt: datetime) -> datetime:
    """Normalize a datetime to timezone-aware UTC."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def to_utc_iso(dt: datetime) -> str:
    """Serialize a datetime to canonical ISO-8601 UTC string with millisecond precision."""
    normalized = ensure_utc(dt)
    return normalized.isoformat(timespec="milliseconds").replace("+00:00", "Z")
