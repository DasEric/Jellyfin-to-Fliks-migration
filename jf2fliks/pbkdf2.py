"""Jellyfin password hashes (PHC-like strings with hex salt/hash) and bcrypt for Fliks.

Jellyfin format (MediaBrowser.Model/Cryptography/PasswordHash.cs):
    $<id>[$<param>=<value>(,<param>=<value>)*][$<salt-hex>]$<hash-hex>
Ids verified by Jellyfin's CryptographyProvider: PBKDF2 (SHA1) and PBKDF2-SHA512.
.NET's Rfc2898DeriveBytes.Pbkdf2(ReadOnlySpan<char>, ...) encodes the password as UTF-8.
"""

from __future__ import annotations

import hashlib
import hmac
from dataclasses import dataclass

import bcrypt

_ALGORITHMS = {"PBKDF2": "sha1", "PBKDF2-SHA512": "sha512"}

# Fliks hashes with bcrypt cost 12 (server/crates/server/src/auth/password.rs).
FLIKS_BCRYPT_COST = 12


@dataclass(frozen=True)
class JellyfinHash:
    id: str
    params: dict[str, str]
    salt: bytes
    hash: bytes


def parse(value: str) -> JellyfinHash:
    if not value or value[0] != "$":
        raise ValueError("not a Jellyfin hash string")
    segments = value[1:].split("$")
    hash_id, rest = segments[0], segments[1:]
    if not hash_id:
        raise ValueError("missing hash id")
    params: dict[str, str] = {}
    if rest and "=" in rest[0]:
        for pair in rest[0].split(","):
            key, _, val = pair.partition("=")
            params[key] = val
        rest = rest[1:]
    if len(rest) == 2:
        salt, digest = bytes.fromhex(rest[0]), bytes.fromhex(rest[1])
    elif len(rest) == 1:
        salt, digest = b"", bytes.fromhex(rest[0])
    else:
        raise ValueError("unexpected number of segments")
    return JellyfinHash(hash_id, params, salt, digest)


def is_supported(value: str | None) -> bool:
    if not value:
        return False
    try:
        h = parse(value)
    except ValueError:
        return False
    return h.id in _ALGORITHMS and h.params.get("iterations", "").isdigit()


def verify(password: str, value: str) -> bool:
    """Constant-time check of `password` against a stored Jellyfin hash."""
    h = parse(value)
    algorithm = _ALGORITHMS.get(h.id)
    iterations = int(h.params.get("iterations", "0") or 0)
    if algorithm is None or iterations <= 0 or not h.hash:
        return False
    derived = hashlib.pbkdf2_hmac(
        algorithm, password.encode("utf-8"), h.salt, iterations, dklen=len(h.hash)
    )
    return hmac.compare_digest(derived, h.hash)


def fliks_bcrypt(password: str) -> str:
    # bcrypt reads at most 72 bytes; the Rust crate Fliks uses truncates the same way.
    # Truncating here keeps newer Python bcrypt releases from refusing long passwords.
    raw = password.encode("utf-8")[:72]
    return bcrypt.hashpw(raw, bcrypt.gensalt(rounds=FLIKS_BCRYPT_COST)).decode("ascii")
