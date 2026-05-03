"""Cross-cutting security primitives — HMAC state + Fernet token vault.

Two responsibilities, one module:
  * sign_state / verify_state — opaque HMAC-signed OAuth state tokens
  * encrypt_credentials / decrypt_credentials — Fernet (AES) at-rest
    encryption for OAuth credentials before they hit Redis

Both depend on key material from environment via config.py — keeping the
crypto code in one place simplifies key rotation later.
"""

import base64
import hashlib
import hmac
import json
import secrets
import time
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

from config import require_state_secret, settings

_STATE_VERSION = "v1"
_STATE_MAX_AGE_SECONDS = 600


def sign_state(payload: dict[str, Any]) -> str:
    """Encode and HMAC-sign a state payload. The returned token is opaque to
    the browser and verifiable by the callback without a Redis lookup.

    Format: <version>.<base64url(payload)>.<base64url(signature)>
    Payload is augmented with `iat` (issued-at) so verify_state can reject
    stale tokens.
    """
    body = dict(payload)
    body.setdefault("iat", int(time.time()))
    body_bytes = json.dumps(body, separators=(",", ":"), sort_keys=True).encode()
    body_b64 = base64.urlsafe_b64encode(body_bytes).rstrip(b"=")

    secret = require_state_secret().encode()
    sig = hmac.new(
        secret, _STATE_VERSION.encode() + b"." + body_b64, hashlib.sha256
    ).digest()
    sig_b64 = base64.urlsafe_b64encode(sig).rstrip(b"=")

    return f"{_STATE_VERSION}.{body_b64.decode()}.{sig_b64.decode()}"


def verify_state(token: str) -> dict[str, Any]:
    """Decode and verify a state token. Raises ValueError on any failure."""
    try:
        version, body_b64, sig_b64 = token.split(".")
    except ValueError as exc:
        raise ValueError("Malformed state token") from exc
    if version != _STATE_VERSION:
        raise ValueError("Unknown state token version")

    secret = require_state_secret().encode()
    expected_sig = hmac.new(
        secret, version.encode() + b"." + body_b64.encode(), hashlib.sha256
    ).digest()
    given_sig = base64.urlsafe_b64decode(_padded(sig_b64))
    if not hmac.compare_digest(expected_sig, given_sig):
        raise ValueError("State signature mismatch")

    body = json.loads(base64.urlsafe_b64decode(_padded(body_b64)).decode())
    iat = int(body.get("iat", 0))
    if iat <= 0 or time.time() - iat > _STATE_MAX_AGE_SECONDS:
        raise ValueError("State token expired")

    return body


def _padded(value: str) -> bytes:
    """Restore the `=` padding that base64.urlsafe_b64encode strips."""
    return (value + "=" * (-len(value) % 4)).encode()


def new_state_id() -> str:
    """Random ID used as the Redis replay-guard key."""
    return secrets.token_urlsafe(16)


# ---------------------------------------------------------------------------
# Fernet token vault
# ---------------------------------------------------------------------------

_FERNET: Fernet | None = None


def _fernet() -> Fernet:
    """Lazy singleton — surfaces a clear error if TOKEN_ENCRYPTION_KEY isn't
    configured rather than failing on the first encrypt call."""
    global _FERNET
    if _FERNET is None:
        key = settings.token_encryption_key
        if not key:
            raise RuntimeError(
                "TOKEN_ENCRYPTION_KEY not configured. Generate with: "
                "python -c \"from cryptography.fernet import Fernet; "
                "print(Fernet.generate_key().decode())\""
            )
        _FERNET = Fernet(key.encode() if isinstance(key, str) else key)
    return _FERNET


def encrypt_credentials(creds: dict[str, Any]) -> str:
    """Serialize and encrypt a credentials dict for at-rest storage."""
    return _fernet().encrypt(json.dumps(creds).encode()).decode()


def decrypt_credentials(token: str) -> dict[str, Any]:
    """Inverse of encrypt_credentials. Raises ValueError on tampering."""
    try:
        plaintext = _fernet().decrypt(token.encode())
    except InvalidToken as exc:
        raise ValueError("Credentials decryption failed (key rotated or tampered)") from exc
    return json.loads(plaintext.decode())
