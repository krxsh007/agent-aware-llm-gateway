"""API key generation, SHA-256 hashing, and constant-time comparison."""

from __future__ import annotations

import hashlib
import hmac
import secrets


def generate_api_key() -> tuple[str, str, str]:
    """Generate a new gateway API key and return (plaintext, key_prefix, key_hash)."""
    plaintext = f"gw_live_{secrets.token_urlsafe(32)}"
    key_prefix = plaintext[:16]
    key_hash = hash_api_key(plaintext)
    return plaintext, key_prefix, key_hash


def hash_api_key(plaintext: str) -> str:
    """Compute SHA-256 hex digest of a plaintext API key."""
    return hashlib.sha256(plaintext.encode("utf-8")).hexdigest()


def constant_time_equals(a: str, b: str) -> bool:
    """Constant-time string comparison resistant to timing side-channels."""
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))
