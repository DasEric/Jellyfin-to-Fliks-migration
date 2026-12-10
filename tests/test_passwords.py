"""Jellyfin hashes made by .NET's Rfc2898DeriveBytes.Pbkdf2, the call Jellyfin's CryptographyProvider uses."""

from pathlib import Path

import bcrypt
import pytest

from jf2fliks import pbkdf2

VECTORS = [
    line.rstrip("\n").split("\t")
    for line in (Path(__file__).parent / "dotnet_vectors.tsv").read_text(encoding="utf-8").splitlines()
    if line.strip()
]


@pytest.mark.parametrize("password,stored", VECTORS)
def test_dotnet_hash_accepts_the_password(password, stored):
    assert pbkdf2.is_supported(stored)
    assert pbkdf2.verify(password, stored)


@pytest.mark.parametrize("password,stored", VECTORS)
def test_dotnet_hash_refuses_other_passwords(password, stored):
    assert not pbkdf2.verify(password + "x", stored)
    assert not pbkdf2.verify(password.upper(), stored)
    assert not pbkdf2.verify("", stored)


def test_parser_follows_jellyfin_layout():
    # Strings from Jellyfin's PasswordHashTests
    assert pbkdf2.parse("$PBKDF2$62FBA410").salt == b""
    h = pbkdf2.parse("$PBKDF2$iterations=1000,m=120$69F420$62FBA410")
    assert h.params == {"iterations": "1000", "m": "120"}
    assert h.salt == bytes.fromhex("69F420") and h.hash == bytes.fromhex("62FBA410")


@pytest.mark.parametrize("value", [None, "", "$SHA1$abcd", "$PBKDF2$62FBA410", "kein-hash", "$PBKDF2$iterations=x$aa$bb"])
def test_unsupported_hashes(value):
    assert not pbkdf2.is_supported(value)


def test_bcrypt_in_fliks_format():
    stored = pbkdf2.fliks_bcrypt("geheim123")
    assert stored.startswith("$2b$12$")
    assert bcrypt.checkpw(b"geheim123", stored.encode())


def test_bcrypt_long_password_truncated_like_fliks():
    long = "ä" * 60  # 120 bytes
    assert bcrypt.checkpw(long.encode()[:72], pbkdf2.fliks_bcrypt(long).encode())
