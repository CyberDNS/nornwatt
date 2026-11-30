"""A small implementation of the age file format (https://age-encryption.org/v1).

Only what support bundles need: X25519 recipients (``age1…``) and
identities (``AGE-SECRET-KEY-1…``).  Files written here decrypt with the
``age`` command-line tool and with ``rage``, and files those tools write for an
X25519 recipient decrypt here.  The primitives come from ``cryptography``.

Format (binary, not armored)::

    age-encryption.org/v1
    -> X25519 <ephemeral share, base64>
    <file key wrapped for the recipient, base64>
    --- <header MAC, base64>
    <16-byte nonce><payload: ChaCha20-Poly1305 STREAM in 64 KiB chunks>
"""

from __future__ import annotations

import base64
import hmac
import os
from hashlib import sha256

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
    "encrypt",
    "generate_identity",
    "recipient_of",
]

_VERSION_LINE = b"age-encryption.org/v1"
_X25519_INFO = b"age-encryption.org/v1/X25519"
_CHUNK = 64 * 1024
_TAG = 16
_RECIPIENT_HRP = "age"
_IDENTITY_HRP = "age-secret-key-"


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


# ── encrypt / decrypt ────────────────────────────────────────────────────────

def encrypt(plaintext: bytes, recipients: list[str]) -> bytes:
    """*plaintext* encrypted for every X25519 recipient in *recipients*."""
    if not recipients:
        raise AgeError("no recipient")
    file_key = os.urandom(16)
    header = _VERSION_LINE + b"\n"
    for recipient in recipients:
        their = _recipient_bytes(recipient)
        ephemeral = X25519PrivateKey.generate()
        share = _raw_public(ephemeral.public_key())
        shared = ephemeral.exchange(X25519PublicKey.from_public_bytes(their))
        if shared == bytes(32):
            raise AgeError("recipient is a low-order point")
        wrap_key = _hkdf(shared, share + their, _X25519_INFO)
        body = ChaCha20Poly1305(wrap_key).encrypt(bytes(12), file_key, None)
        header += b"-> X25519 " + _b64(share) + b"\n" + _wrap_lines(body)
    header += b"---"
    mac = hmac.new(_hkdf(file_key, b"", b"header"), header, sha256).digest()
    header += b" " + _b64(mac) + b"\n"

    nonce = os.urandom(16)
    aead = ChaCha20Poly1305(_hkdf(file_key, nonce, b"payload"))
    chunks = [plaintext[i:i + _CHUNK] for i in range(0, len(plaintext), _CHUNK)] or [b""]
    payload = b"".join(
        aead.encrypt(_nonce(i, i == len(chunks) - 1), chunk, None)
        for i, chunk in enumerate(chunks)
    )
    return header + nonce + payload


def decrypt(data: bytes, identity: str) -> bytes:
    """*data* (a binary age file) decrypted with *identity*."""
    key = _identity_key(identity)
    ours = _raw_public(key.public_key())
    lines_end = data.find(b"\n---")
    if not data.startswith(_VERSION_LINE + b"\n") or lines_end < 0:
        raise AgeError("not an age file (or an armored one: remove the armor first)")
    mac_end = data.find(b"\n", lines_end + 4)
    if mac_end < 0:
        raise AgeError("truncated header")
    header = data[: lines_end + 4]
    mac_line = data[lines_end + 4: mac_end]
    if not mac_line.startswith(b" "):
        raise AgeError("malformed header MAC")
    mac = _unb64(mac_line[1:])
    body = data[mac_end + 1:]

    stanza_lines = header[len(_VERSION_LINE) + 1:].split(b"\n")[:-1]  # drop "---"
    file_key: bytes | None = None
    i = 0
    while i < len(stanza_lines):
        args = stanza_lines[i].split(b" ")
        if args[0] != b"->":
            raise AgeError("malformed stanza")
        i += 1
        body_lines: list[bytes] = []
        while True:
            if i >= len(stanza_lines):
                raise AgeError("truncated stanza")
            line = stanza_lines[i]
            i += 1
            body_lines.append(line)
            if len(line) < 64:
                break
        if file_key is not None or args[1:2] != [b"X25519"] or len(args) != 3:
            continue
        share = _unb64(args[2])
        wrapped = _unb64(b"".join(body_lines))
        if len(share) != 32 or len(wrapped) != 32:
            raise AgeError("malformed X25519 stanza")
        shared = key.exchange(X25519PublicKey.from_public_bytes(share))
        wrap_key = _hkdf(shared, share + ours, _X25519_INFO)
        try:
            file_key = ChaCha20Poly1305(wrap_key).decrypt(bytes(12), wrapped, None)
        except Exception:  # noqa: BLE001, S112 — a stanza for someone else
            continue
    if file_key is None:
        raise AgeError("this file is not encrypted for this identity")
    expected = hmac.new(_hkdf(file_key, b"", b"header"), header, sha256).digest()
    if not hmac.compare_digest(expected, mac):
        raise AgeError("header MAC mismatch")

    if len(body) < 16:
        raise AgeError("truncated payload")
    aead = ChaCha20Poly1305(_hkdf(file_key, body[:16], b"payload"))
    payload = body[16:]
    out: list[bytes] = []
    step = _CHUNK + _TAG
    count = max(1, -(-len(payload) // step))
    for n in range(count):
        chunk = payload[n * step:(n + 1) * step]
        last = n == count - 1
        try:
            plain = aead.decrypt(_nonce(n, last), chunk, None)
        except Exception:  # noqa: BLE001
            raise AgeError("payload authentication failed") from None
        if last and not plain and n > 0:
            raise AgeError("empty last chunk")
        out.append(plain)
    return b"".join(out)
