"""A small implementation of the age file format (https://age-encryption.org/v1).

X25519 recipients (``age1…``) and identities (``AGE-SECRET-KEY-1…``) for
support bundles, and passphrases (scrypt, as ``age -p``) for backups.  Files
written here decrypt with the ``age`` command-line tool and with ``rage``, and
files those tools write for an X25519 recipient or a passphrase decrypt here.
The primitives come from ``cryptography`` and ``hashlib``.

Format (binary, not armored)::

    age-encryption.org/v1
    -> X25519 <ephemeral share, base64>        (or: -> scrypt <salt> <log2 N>)
    <file key wrapped for the recipient, base64>
    --- <header MAC, base64>
    <16-byte nonce><payload: ChaCha20-Poly1305 STREAM in 64 KiB chunks>
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import io
import os
from hashlib import sha256
from pathlib import Path
from typing import BinaryIO

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import (
    X25519PrivateKey,
    X25519PublicKey,
)
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

__all__ = [
    "AgeError",
    "decrypt",
    "decrypt_file",
    "decrypt_with_passphrase",
    "encrypt",
    "encrypt_file",
    "encrypt_with_passphrase",
    "generate_identity",
    "recipient_of",
]

_VERSION_LINE = b"age-encryption.org/v1"
_X25519_INFO = b"age-encryption.org/v1/X25519"
_CHUNK = 64 * 1024
_TAG = 16
_RECIPIENT_HRP = "age"
_IDENTITY_HRP = "age-secret-key-"
_SCRYPT_LABEL = b"age-encryption.org/v1/scrypt"
# log2 of scrypt's N, as ``age -p`` writes it (256 MiB of memory for a moment).
SCRYPT_WORK_FACTOR = 18
# Larger factors are refused when decrypting: N = 2**20 already needs 1 GiB.
_SCRYPT_MAX_WORK_FACTOR = 20
_MAX_LINE = 4096
_MAX_STANZAS = 64


class AgeError(ValueError):
    """A key or an encrypted file that is not valid (or not for this identity)."""


# ── bech32 (BIP 173), as age uses it for keys ────────────────────────────────

_CHARSET = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"
_GEN = (0x3B6A57B2, 0x26508E6D, 0x1EA119FA, 0x3D4233DD, 0x2A1462B3)


def _polymod(values: list[int]) -> int:
    chk = 1
    for v in values:
        top = chk >> 25
        chk = (chk & 0x1FFFFFF) << 5 ^ v
        for i in range(5):
            chk ^= _GEN[i] if (top >> i) & 1 else 0
    return chk


def _hrp_expand(hrp: str) -> list[int]:
    return [ord(c) >> 5 for c in hrp] + [0] + [ord(c) & 31 for c in hrp]


def _convert_bits(data: bytes | list[int], from_bits: int, to_bits: int, pad: bool) -> list[int]:
    acc = bits = 0
    out: list[int] = []
    maxv = (1 << to_bits) - 1
    for value in data:
        acc = (acc << from_bits) | value
        bits += from_bits
        while bits >= to_bits:
            bits -= to_bits
            out.append((acc >> bits) & maxv)
    if pad:
        if bits:
            out.append((acc << (to_bits - bits)) & maxv)
    elif bits >= from_bits or ((acc << (to_bits - bits)) & maxv):
        raise AgeError("invalid padding in key")
    return out


def _bech32_encode(hrp: str, data: bytes) -> str:
    values = _convert_bits(data, 8, 5, True)
    polymod = _polymod(_hrp_expand(hrp) + values + [0] * 6) ^ 1
    checksum = [(polymod >> 5 * (5 - i)) & 31 for i in range(6)]
    return hrp + "1" + "".join(_CHARSET[v] for v in values + checksum)


def _bech32_decode(text: str, hrp: str) -> bytes:
    if text.lower() != text and text.upper() != text:
        raise AgeError("mixed-case key")
    text = text.lower()
    pos = text.rfind("1")
    if pos < 1 or text[:pos] != hrp or len(text) - pos < 7:
        raise AgeError(f"not an age key (expected prefix {hrp}1)")
    try:
        values = [_CHARSET.index(c) for c in text[pos + 1:]]
    except ValueError:
        raise AgeError("invalid character in key") from None
    if _polymod(_hrp_expand(hrp) + values) != 1:
        raise AgeError("key checksum mismatch")
    return bytes(_convert_bits(values[:-6], 5, 8, False))


# ── keys ─────────────────────────────────────────────────────────────────────

def generate_identity() -> str:
    """A new identity (``AGE-SECRET-KEY-1…``)."""
    return _bech32_encode(_IDENTITY_HRP, os.urandom(32)).upper()


def _identity_key(identity: str) -> X25519PrivateKey:
    raw = _bech32_decode(identity.strip(), _IDENTITY_HRP)
    if len(raw) != 32:
        raise AgeError("identity must hold 32 bytes")
    return X25519PrivateKey.from_private_bytes(raw)


def _raw_public(key: X25519PublicKey) -> bytes:
    return key.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)


def recipient_of(identity: str) -> str:
    """The recipient (``age1…``) belonging to *identity*."""
    return _bech32_encode(_RECIPIENT_HRP, _raw_public(_identity_key(identity).public_key()))


def _recipient_bytes(recipient: str) -> bytes:
    raw = _bech32_decode(recipient.strip(), _RECIPIENT_HRP)
    if len(raw) != 32:
        raise AgeError("recipient must hold 32 bytes")
    return raw


def parse_recipient(recipient: str) -> str:
    """*recipient* if it is a valid ``age1…`` X25519 recipient, else AgeError."""
    _recipient_bytes(recipient)
    return recipient.strip()


# ── helpers ──────────────────────────────────────────────────────────────────

def _hkdf(ikm: bytes, salt: bytes, info: bytes) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=salt, info=info).derive(ikm)


def _b64(data: bytes) -> bytes:
    return base64.b64encode(data).rstrip(b"=")


def _unb64(data: bytes) -> bytes:
    if b"=" in data or b"\r" in data:
        raise AgeError("non-canonical base64")
    try:
        out = base64.b64decode(data + b"=" * (-len(data) % 4), validate=True)
    except ValueError:
        raise AgeError("invalid base64") from None
    if _b64(out) != data:
        raise AgeError("non-canonical base64")
    return out


def _wrap_lines(data: bytes) -> bytes:
    """Stanza body: base64 in lines of 64 columns; the last line is shorter
    than 64 (an empty line when the length is a multiple of 64)."""
    encoded = _b64(data)
    lines = [encoded[i:i + 64] for i in range(0, len(encoded), 64)]
    if not lines or len(lines[-1]) == 64:
        lines.append(b"")
    return b"\n".join(lines) + b"\n"


def _nonce(counter: int, last: bool) -> bytes:
    return counter.to_bytes(11, "big") + (b"\x01" if last else b"\x00")


# ── header ───────────────────────────────────────────────────────────────────

def _finish_header(file_key: bytes, stanzas: bytes) -> bytes:
    header = _VERSION_LINE + b"\n" + stanzas + b"---"
    mac = hmac.new(_hkdf(file_key, b"", b"header"), header, sha256).digest()
    return header + b" " + _b64(mac) + b"\n"


def _x25519_stanzas(file_key: bytes, recipients: list[str]) -> bytes:
    if not recipients:
        raise AgeError("no recipient")
    out = b""
    for recipient in recipients:
        their = _recipient_bytes(recipient)
        ephemeral = X25519PrivateKey.generate()
        share = _raw_public(ephemeral.public_key())
        shared = ephemeral.exchange(X25519PublicKey.from_public_bytes(their))
        if shared == bytes(32):
            raise AgeError("recipient is a low-order point")
        wrap_key = _hkdf(shared, share + their, _X25519_INFO)
        body = ChaCha20Poly1305(wrap_key).encrypt(bytes(12), file_key, None)
        out += b"-> X25519 " + _b64(share) + b"\n" + _wrap_lines(body)
    return out


def _scrypt_key(passphrase: str, salt: bytes, work_factor: int) -> bytes:
    n = 1 << work_factor
    return hashlib.scrypt(
        passphrase.encode(), salt=_SCRYPT_LABEL + salt, n=n, r=8, p=1, dklen=32,
        maxmem=256 * 8 * n + (1 << 20),
    )


def _scrypt_stanza(file_key: bytes, passphrase: str, work_factor: int) -> bytes:
    if not passphrase:
        raise AgeError("empty passphrase")
    if not 1 <= work_factor <= _SCRYPT_MAX_WORK_FACTOR:
        raise AgeError(f"scrypt work factor must be 1…{_SCRYPT_MAX_WORK_FACTOR}")
    salt = os.urandom(16)
    body = ChaCha20Poly1305(_scrypt_key(passphrase, salt, work_factor)).encrypt(
        bytes(12), file_key, None)
    return b"-> scrypt " + _b64(salt) + b" " + str(work_factor).encode() + b"\n" + _wrap_lines(body)


def _read_header(src: BinaryIO) -> tuple[bytes, bytes, list[tuple[list[bytes], bytes]]]:
    """(header up to and including ``---``, its MAC, [(stanza args, body)])."""
    first = src.readline(_MAX_LINE)
    if first != _VERSION_LINE + b"\n":
        raise AgeError("not an age file (or an armored one: remove the armor first)")
    header = first
    stanzas: list[tuple[list[bytes], bytes]] = []
    while True:
        line = src.readline(_MAX_LINE)
        if not line.endswith(b"\n"):
            raise AgeError("truncated header")
        if line.startswith(b"---"):
            header += b"---"
            mac_line = line[3:-1]
            if not mac_line.startswith(b" "):
                raise AgeError("malformed header MAC")
            return header, _unb64(mac_line[1:]), stanzas
        header += line
        args = line[:-1].split(b" ")
        if args[0] != b"->" or len(args) < 2 or len(stanzas) >= _MAX_STANZAS:
            raise AgeError("malformed stanza")
        body_lines: list[bytes] = []
        while True:
            body_line = src.readline(_MAX_LINE)
            if not body_line.endswith(b"\n"):
                raise AgeError("truncated stanza")
            header += body_line
            body_lines.append(body_line[:-1])
            if len(body_line) - 1 < 64:
                break
        stanzas.append((args[1:], _unb64(b"".join(body_lines))))


def _unwrap_x25519(stanzas: list[tuple[list[bytes], bytes]], identity: str) -> bytes:
    key = _identity_key(identity)
    ours = _raw_public(key.public_key())
    for args, wrapped in stanzas:
        if args[:1] != [b"X25519"] or len(args) != 2:
            continue
        share = _unb64(args[1])
        if len(share) != 32 or len(wrapped) != 32:
            raise AgeError("malformed X25519 stanza")
        shared = key.exchange(X25519PublicKey.from_public_bytes(share))
        wrap_key = _hkdf(shared, share + ours, _X25519_INFO)
        try:
            return ChaCha20Poly1305(wrap_key).decrypt(bytes(12), wrapped, None)
        except Exception:  # noqa: BLE001, S112 — a stanza for someone else
            continue
    raise AgeError("this file is not encrypted for this identity")


def _unwrap_scrypt(stanzas: list[tuple[list[bytes], bytes]], passphrase: str) -> bytes:
    if not any(args[:1] == [b"scrypt"] for args, _ in stanzas):
        raise AgeError("this file is not encrypted with a passphrase")
    if len(stanzas) != 1:
        raise AgeError("a passphrase-encrypted file must have only one stanza")
    args, wrapped = stanzas[0]
    if len(args) != 3 or not args[2].isdigit() or args[2].startswith(b"0"):
        raise AgeError("malformed scrypt stanza")
    salt = _unb64(args[1])
    work_factor = int(args[2])
    if len(salt) != 16 or len(wrapped) != 32:
        raise AgeError("malformed scrypt stanza")
    if work_factor > _SCRYPT_MAX_WORK_FACTOR:
        raise AgeError(f"scrypt work factor {work_factor} is too large")
    try:
        return ChaCha20Poly1305(_scrypt_key(passphrase, salt, work_factor)).decrypt(
            bytes(12), wrapped, None)
    except Exception:  # noqa: BLE001
        raise AgeError("wrong passphrase") from None


# ── payload (STREAM, chunk by chunk) ─────────────────────────────────────────

def _write_payload(file_key: bytes, src: BinaryIO, dst: BinaryIO) -> None:
    nonce = os.urandom(16)
    dst.write(nonce)
    aead = ChaCha20Poly1305(_hkdf(file_key, nonce, b"payload"))
    counter = 0
    chunk = src.read(_CHUNK)
    while True:
        following = src.read(_CHUNK) if len(chunk) == _CHUNK else b""
        last = not following
        dst.write(aead.encrypt(_nonce(counter, last), chunk, None))
        if last:
            return
        chunk = following
        counter += 1


def _read_payload(file_key: bytes, src: BinaryIO, dst: BinaryIO) -> None:
    nonce = src.read(16)
    if len(nonce) < 16:
        raise AgeError("truncated payload")
    aead = ChaCha20Poly1305(_hkdf(file_key, nonce, b"payload"))
    step = _CHUNK + _TAG
    counter = 0
    chunk = src.read(step)
    while True:
        following = src.read(step) if len(chunk) == step else b""
        last = not following
        try:
            plain = aead.decrypt(_nonce(counter, last), chunk, None)
        except Exception:  # noqa: BLE001
            raise AgeError("payload authentication failed") from None
        if last and not plain and counter > 0:
            raise AgeError("empty last chunk")
        dst.write(plain)
        if last:
            return
        chunk = following
        counter += 1


def _decrypt_stream(src: BinaryIO, dst: BinaryIO, unwrap) -> None:
    header, mac, stanzas = _read_header(src)
    file_key = unwrap(stanzas)
    expected = hmac.new(_hkdf(file_key, b"", b"header"), header, sha256).digest()
    if not hmac.compare_digest(expected, mac):
        raise AgeError("header MAC mismatch")
    _read_payload(file_key, src, dst)


# ── encrypt / decrypt ────────────────────────────────────────────────────────

def encrypt(plaintext: bytes, recipients: list[str]) -> bytes:
    """*plaintext* encrypted for every X25519 recipient in *recipients*."""
    file_key = os.urandom(16)
    out = io.BytesIO()
    out.write(_finish_header(file_key, _x25519_stanzas(file_key, recipients)))
    _write_payload(file_key, io.BytesIO(plaintext), out)
    return out.getvalue()


def decrypt(data: bytes, identity: str) -> bytes:
    """*data* (a binary age file) decrypted with *identity*."""
    out = io.BytesIO()
    _decrypt_stream(io.BytesIO(data), out, lambda stanzas: _unwrap_x25519(stanzas, identity))
    return out.getvalue()


def encrypt_file(
    src: Path, dst: Path, passphrase: str, *, work_factor: int = SCRYPT_WORK_FACTOR,
) -> None:
    """Encrypt the file *src* into *dst* with *passphrase* (age scrypt
    recipient, as ``age -p``), chunk by chunk: the file may be large."""
    file_key = os.urandom(16)
    header = _finish_header(file_key, _scrypt_stanza(file_key, passphrase, work_factor))
    with src.open("rb") as fin, dst.open("wb") as fout:
        fout.write(header)
        _write_payload(file_key, fin, fout)


def decrypt_file(src: Path, dst: Path, passphrase: str) -> None:
    """Decrypt the passphrase-encrypted age file *src* into *dst*.

    Raises AgeError on a wrong passphrase or a damaged file; *dst* may then
    hold part of the plaintext (the caller removes it)."""
    with src.open("rb") as fin, dst.open("wb") as fout:
        _decrypt_stream(fin, fout, lambda stanzas: _unwrap_scrypt(stanzas, passphrase))


def encrypt_with_passphrase(
    plaintext: bytes, passphrase: str, *, work_factor: int = SCRYPT_WORK_FACTOR,
) -> bytes:
    """*plaintext* encrypted with *passphrase* (in memory)."""
    file_key = os.urandom(16)
    out = io.BytesIO()
    out.write(_finish_header(file_key, _scrypt_stanza(file_key, passphrase, work_factor)))
    _write_payload(file_key, io.BytesIO(plaintext), out)
    return out.getvalue()


def decrypt_with_passphrase(data: bytes, passphrase: str) -> bytes:
    """*data* decrypted with *passphrase* (in memory)."""
    out = io.BytesIO()
    _decrypt_stream(io.BytesIO(data), out, lambda stanzas: _unwrap_scrypt(stanzas, passphrase))
    return out.getvalue()
