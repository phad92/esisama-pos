import base64
import hashlib
import hmac
import json
import secrets
from datetime import timedelta
from typing import Any

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

from app.core.config import Settings, get_settings
from app.core.time import utc_now
from app.core.uuidv7 import uuid7

# OWASP-aligned Argon2id parameters
_ARGON2_HASHER = PasswordHasher(
    time_cost=3,
    memory_cost=65536,
    parallelism=4,
    hash_len=32,
    salt_len=16,
)


def hash_password(password: str) -> str:
    """Hash a user password or terminal secret using Argon2id."""
    return str(_ARGON2_HASHER.hash(password))


def verify_password(password_hash: str, plain_password: str) -> bool:
    """Verify a password against an Argon2id hash in constant time."""
    try:
        return bool(_ARGON2_HASHER.verify(password_hash, plain_password))
    except VerifyMismatchError:
        return False
    except Exception:
        return False


def hash_pin_offline_scrypt(pin: str, salt: str | None = None) -> tuple[str, str]:
    """
    Derive a salted scrypt verifier for offline cashier PIN caching (ADR-007).
    Returns (hex_verifier, salt).
    """
    used_salt = salt or secrets.token_hex(16)
    derived = hashlib.scrypt(
        password=pin.encode("utf-8"),
        salt=used_salt.encode("utf-8"),
        n=16384,
        r=8,
        p=1,
        dklen=32,
    )
    return derived.hex(), used_salt


def verify_pin_offline_scrypt(pin: str, salt: str, expected_hex: str) -> bool:
    """Verify a PIN against a stored scrypt hex verifier in constant time."""
    derived, _ = hash_pin_offline_scrypt(pin, salt=salt)
    return hmac.compare_digest(derived, expected_hex)


def generate_opaque_token(nbytes: int = 32) -> str:
    """Generate a cryptographically random URL-safe opaque token."""
    return secrets.token_urlsafe(nbytes)


def sha256_hex(value: str) -> str:
    """Compute SHA-256 hex digest (used for refresh tokens and payload hashes)."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def create_access_token(
    *,
    user_id: str,
    tenant_id: str,
    roles: list[str],
    permissions: list[str],
    settings: Settings | None = None,
) -> tuple[str, int]:
    """Create a short-lived JWT access token with verified tenant_id (`tid`) claim."""
    cfg = settings or get_settings()
    now = utc_now()
    expires_delta = timedelta(minutes=cfg.jwt_access_ttl_minutes)
    exp = now + expires_delta
    payload: dict[str, Any] = {
        "sub": user_id,
        "tid": tenant_id,
        "roles": roles,
        "perms": permissions,
        "jti": str(uuid7()),
        "iat": int(now.timestamp()),
        "exp": int(exp.timestamp()),
    }
    token = jwt.encode(payload, cfg.jwt_secret_key, algorithm=cfg.jwt_algorithm)
    return token, cfg.jwt_access_ttl_minutes * 60


def decode_access_token(token: str, settings: Settings | None = None) -> dict[str, Any]:
    """Decode and validate a JWT access token."""
    cfg = settings or get_settings()
    decoded = jwt.decode(
        token,
        cfg.jwt_secret_key,
        algorithms=[cfg.jwt_algorithm],
        options={"require": ["sub", "tid", "exp", "iat", "jti"]},
    )
    return dict(decoded)


def _normalize_pem(raw_pem: str) -> str:
    return raw_pem.strip().replace("\\r\\n", "\n").replace("\\n", "\n")


def load_entitlement_signing_keys(
    settings: Settings | None = None,
) -> tuple[Ed25519PrivateKey, Ed25519PublicKey]:
    """
    Load configured Ed25519 signing keys.
    In non-production environments when PEMs are omitted, deterministically derive a dev keypair.
    """
    cfg = settings or get_settings()
    priv_pem = _normalize_pem(cfg.entitlement_ed25519_private_key_pem)
    pub_pem = _normalize_pem(cfg.entitlement_ed25519_public_key_pem)
    if priv_pem:
        loaded_priv = serialization.load_pem_private_key(priv_pem.encode("utf-8"), password=None)
        if not isinstance(loaded_priv, Ed25519PrivateKey):
            raise ValueError("ENTITLEMENT_ED25519_PRIVATE_KEY_PEM must be an Ed25519 private key")
        if pub_pem:
            loaded_pub = serialization.load_pem_public_key(pub_pem.encode("utf-8"))
            if not isinstance(loaded_pub, Ed25519PublicKey):
                raise ValueError("ENTITLEMENT_ED25519_PUBLIC_KEY_PEM must be an Ed25519 public key")
            return loaded_priv, loaded_pub
        return loaded_priv, loaded_priv.public_key()

    if cfg.app_env in ("staging", "production"):
        raise ValueError("ENTITLEMENT_ED25519_PRIVATE_KEY_PEM is required in staging/production")

    seed = hashlib.sha256(f"esisama-dev-ed25519:{cfg.jwt_secret_key}".encode()).digest()
    dev_priv = Ed25519PrivateKey.from_private_bytes(seed)
    return dev_priv, dev_priv.public_key()


def canonical_json_bytes(payload: dict[str, Any]) -> bytes:
    """Produce deterministic canonical UTF-8 JSON bytes matching sync-protocol-spec §7."""
    return json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")


def sign_entitlement_payload(
    payload: dict[str, Any],
    settings: Settings | None = None,
) -> str:
    """Sign canonical entitlement payload JSON with Ed25519 and return base64 signature."""
    priv_key, _ = load_entitlement_signing_keys(settings)
    sig_bytes = priv_key.sign(canonical_json_bytes(payload))
    return base64.b64encode(sig_bytes).decode("ascii")


def verify_entitlement_signature(
    payload: dict[str, Any],
    signature_b64: str,
    public_key: Ed25519PublicKey | None = None,
    settings: Settings | None = None,
) -> bool:
    """Verify Ed25519 signature over canonical entitlement payload JSON."""
    pub = public_key or load_entitlement_signing_keys(settings)[1]
    try:
        sig_bytes = base64.b64decode(signature_b64.encode("ascii"), validate=True)
        pub.verify(sig_bytes, canonical_json_bytes(payload))
        return True
    except Exception:
        return False
