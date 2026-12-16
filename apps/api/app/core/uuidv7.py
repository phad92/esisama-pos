import os
import threading
import time
import uuid
from typing import Annotated

from pydantic import AfterValidator

_LOCK = threading.Lock()
_LAST_MS = 0
_COUNTER = 0


def uuid7() -> uuid.UUID:
    """Generate an RFC 9562 time-sortable UUIDv7 with monotonic sub-millisecond counter."""
    global _LAST_MS, _COUNTER
    with _LOCK:
        now_ms = time.time_ns() // 1_000_000
        if now_ms < _LAST_MS:
            now_ms = _LAST_MS
        if now_ms == _LAST_MS:
            _COUNTER = (_COUNTER + 1) & 0x0FFF
            if _COUNTER == 0:
                now_ms += 1
        else:
            _COUNTER = int.from_bytes(os.urandom(2), "big") & 0x03FF
        _LAST_MS = now_ms
        rand_a = _COUNTER & 0x0FFF

    rand_b = int.from_bytes(os.urandom(8), "big") & ((1 << 62) - 1)

    value = (now_ms & ((1 << 48) - 1)) << 80
    value |= 0x7 << 76
    value |= rand_a << 64
    value |= 0b10 << 62
    value |= rand_b
    return uuid.UUID(int=value)


def is_valid_uuidv7(value: uuid.UUID) -> bool:
    """Verify RFC 9562 version 7 nibble and RFC 4122 variant bits."""
    return value.version == 7 and value.variant == uuid.RFC_4122


def _validate_uuidv7(value: uuid.UUID) -> uuid.UUID:
    if not is_valid_uuidv7(value):
        raise ValueError(f"Expected valid RFC 9562 UUIDv7, got {value}")
    return value


UUIDv7 = Annotated[uuid.UUID, AfterValidator(_validate_uuidv7)]
