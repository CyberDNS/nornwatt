"""The age implementation behind encrypted support bundles."""

from __future__ import annotations

import os
import shutil
import subprocess

import pytest

from nornwatt.support import age

# A throwaway key pair made with ``age-keygen`` (test use only).
IDENTITY = "AGE-SECRET-KEY-1X6XZD6X8MK3XZ5YER4CLZXZLJADQDED58NFU0E7XU7WTYA8UQ65Q05K3XV"
RECIPIENT = "age19vcy0xc09zmzh4sn2akz8jkhk4p7rhp3ktlhz5xql6njjsk5tezssf7e7a"


def test_recipient_of_identity_matches_age_keygen() -> None:
    assert age.recipient_of(IDENTITY) == RECIPIENT


def test_generated_identity_round_trips() -> None:
    identity = age.generate_identity()
    assert identity.startswith("AGE-SECRET-KEY-1")
    recipient = age.recipient_of(identity)
    assert recipient.startswith("age1")
    assert age.parse_recipient(recipient) == recipient


@pytest.mark.parametrize("size", [0, 1, 1000, 64 * 1024, 64 * 1024 + 1, 3 * 64 * 1024 + 7])
def test_encrypt_decrypt_round_trip(size: int) -> None:
    plain = os.urandom(size)
    data = age.encrypt(plain, [RECIPIENT])
    assert data.startswith(b"age-encryption.org/v1\n-> X25519 ")
    assert age.decrypt(data, IDENTITY) == plain


def test_several_recipients() -> None:
    other = age.generate_identity()
    data = age.encrypt(b"hello", [age.recipient_of(other), RECIPIENT])
    assert age.decrypt(data, IDENTITY) == b"hello"
    assert age.decrypt(data, other) == b"hello"


def test_wrong_identity_and_tampering_are_refused() -> None:
    data = age.encrypt(b"secret bundle", [RECIPIENT])
    with pytest.raises(age.AgeError, match="not encrypted for this identity"):
        age.decrypt(data, age.generate_identity())
    tampered = data[:-1] + bytes([data[-1] ^ 1])
    with pytest.raises(age.AgeError, match="authentication"):
        age.decrypt(tampered, IDENTITY)
    header_end = data.index(b"\n---")
    # Another ephemeral share: the header MAC (or the unwrap) fails.
    share_at = data.index(b"X25519 ") + len(b"X25519 ")
    flipped = b"B" if data[share_at:share_at + 1] != b"B" else b"C"
    tampered = data[:share_at] + flipped + data[share_at + 1:]
    assert header_end > share_at
    with pytest.raises(age.AgeError):
        age.decrypt(tampered, IDENTITY)


@pytest.mark.parametrize("key", [
    "age19vcy0xc09zmzh4sn2akz8jkhk4p7rhp3ktlhz5xql6njjsk5tezssf7e7b",  # checksum
    "age29vcy0xc09zmzh4sn2akz8jkhk4p7rhp3ktlhz5xql6njjsk5tezssf7e7a",  # prefix
    "Age19vcy0xc09zmzh4sn2akz8jkhk4p7rhp3ktlhz5xql6njjsk5tezssf7e7a",  # mixed case
    "",
])
def test_invalid_recipients(key: str) -> None:
    with pytest.raises(age.AgeError):
        age.parse_recipient(key)


@pytest.mark.skipif(shutil.which("age") is None, reason="age command-line tool not installed")
def test_interoperates_with_age_cli(tmp_path) -> None:
    identity_file = tmp_path / "key.txt"
    identity_file.write_text(IDENTITY + "\n")
    plain = os.urandom(150_000)

    ours = tmp_path / "ours.age"
    ours.write_bytes(age.encrypt(plain, [RECIPIENT]))
    out = subprocess.run(["age", "-d", "-i", str(identity_file), str(ours)],
                         capture_output=True, check=True)
    assert out.stdout == plain

    theirs = subprocess.run(["age", "-r", RECIPIENT], input=plain,
                            capture_output=True, check=True).stdout
    assert age.decrypt(theirs, IDENTITY) == plain


# ── passphrase (scrypt), for backups ─────────────────────────────────────────

# A low work factor keeps the tests fast; the format is the same.
_WF = 10


@pytest.mark.parametrize("size", [0, 1, 64 * 1024, 64 * 1024 + 1, 2 * 64 * 1024])
def test_passphrase_round_trip(size: int) -> None:
    plain = os.urandom(size)
    data = age.encrypt_with_passphrase(plain, "correct horse", work_factor=_WF)
    assert data.startswith(b"age-encryption.org/v1\n-> scrypt ")
    assert age.decrypt_with_passphrase(data, "correct horse") == plain


def test_passphrase_file_round_trip(tmp_path) -> None:
    src, enc, out = tmp_path / "plain", tmp_path / "enc", tmp_path / "out"
    src.write_bytes(os.urandom(300_000))
    age.encrypt_file(src, enc, "correct horse", work_factor=_WF)
    age.decrypt_file(enc, out, "correct horse")
    assert out.read_bytes() == src.read_bytes()


def test_wrong_passphrase_and_wrong_kind_are_refused() -> None:
    data = age.encrypt_with_passphrase(b"backup", "correct horse", work_factor=_WF)
    with pytest.raises(age.AgeError, match="wrong passphrase"):
        age.decrypt_with_passphrase(data, "wrong horse")
    with pytest.raises(age.AgeError, match="not encrypted with a passphrase"):
        age.decrypt_with_passphrase(age.encrypt(b"x", [RECIPIENT]), "correct horse")
    with pytest.raises(age.AgeError):
        age.decrypt_with_passphrase(b"not an age file", "correct horse")
    tampered = data[:-1] + bytes([data[-1] ^ 1])
    with pytest.raises(age.AgeError, match="authentication"):
        age.decrypt_with_passphrase(tampered, "correct horse")
    with pytest.raises(age.AgeError, match="truncated|authentication"):
        age.decrypt_with_passphrase(data[:-20], "correct horse")


def test_empty_passphrase_is_refused() -> None:
    with pytest.raises(age.AgeError):
        age.encrypt_with_passphrase(b"x", "", work_factor=_WF)


def _with_tty(command: str, typed: bytes) -> subprocess.CompletedProcess:
    # age reads a passphrase from the terminal only: give it one with script(1).
    return subprocess.run(["script", "-qec", command, "/dev/null"], input=typed,
                          capture_output=True, timeout=60, check=True)


@pytest.mark.slow      # runs the external age tool, whose key derivation takes seconds
@pytest.mark.skipif(shutil.which("age") is None or shutil.which("script") is None,
                    reason="age command-line tool (or script) not installed")
def test_passphrase_interoperates_with_age_cli(tmp_path) -> None:
    plain = tmp_path / "plain"
    plain.write_bytes(os.urandom(150_000))

    ours, out = tmp_path / "ours.age", tmp_path / "out"
    age.encrypt_file(plain, ours, "correct horse", work_factor=_WF)
    _with_tty(f"age -d -o {out} {ours}", b"correct horse\n")
    assert out.read_bytes() == plain.read_bytes()

    theirs, back = tmp_path / "theirs.age", tmp_path / "back"
    _with_tty(f"age -p -o {theirs} {plain}", b"correct horse\ncorrect horse\n")
    age.decrypt_file(theirs, back, "correct horse")
    assert back.read_bytes() == plain.read_bytes()
