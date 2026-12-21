"""Check the Cognito SRP maths against a simulated Cognito server."""

from __future__ import annotations

import base64
from datetime import UTC, datetime
import hashlib
import hmac
import os

import pytest

from custom_components.abralife.abra_client import (
    SrpSession,
    cognito_timestamp,
    pad_hex,
)

from .srp_server import server_key

POOL_ID = "eu-west-1_TESTPOOL"


def _server_key(
    user_id: str, password: str, salt: int, large_a: int, small_b: int
) -> tuple[int, bytes]:
    return server_key(POOL_ID, user_id, password, salt, large_a, small_b)


def test_group_is_the_rfc_prime() -> None:
    """N is the 3072-bit safe prime (a typo would fail this)."""
    n = SrpSession.big_n
    assert n.bit_length() == 3072
    assert pow(2, n - 1, n) == 1
    assert pow(2, (n - 1) // 2 - 1, (n - 1) // 2) == 1


def test_k_matches_formula() -> None:
    """k = H(pad(N) | pad(g)), as in AWS Amplify."""
    expected = int(
        hashlib.sha256(
            bytes.fromhex(pad_hex(SrpSession.big_n)) + bytes.fromhex(pad_hex(2))
        ).hexdigest(),
        16,
    )
    assert SrpSession.k == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [(0x1, "01"), (0x7F, "7f"), (0x80, "0080"), (0xABC, "0abc"), (0xFFEE, "00ffee")],
)
def test_pad_hex(value: int, expected: str) -> None:
    """Padding never makes the number look negative."""
    assert pad_hex(value) == expected


def test_timestamp_has_unpadded_day() -> None:
    """Cognito rejects zero-padded days."""
    moment = datetime(2026, 12, 6, 9, 5, 3, tzinfo=UTC)
    assert cognito_timestamp(moment) == "Sun Dec 6 09:05:03 UTC 2026"


@pytest.mark.parametrize("password", ["correct horse", "pässwörd-ÆØÅ", "x" * 64])
def test_client_and_server_agree(password: str) -> None:
    """Client key equals server key when the password is right."""
    srp = SrpSession(POOL_ID)
    salt = int.from_bytes(os.urandom(16), "big")
    small_b = int.from_bytes(os.urandom(32), "big")
    large_b, expected_key = _server_key(
        "user-id-123", password, salt, srp.large_a, small_b
    )
    client_key = srp.password_key("user-id-123", password, large_b, salt)
    assert client_key == expected_key


def test_wrong_password_gives_different_key() -> None:
    """A wrong password does not produce the server's key."""
    srp = SrpSession(POOL_ID)
    salt = int.from_bytes(os.urandom(16), "big")
    small_b = int.from_bytes(os.urandom(32), "big")
    large_b, expected_key = _server_key("user", "right", salt, srp.large_a, small_b)
    assert srp.password_key("user", "wrong", large_b, salt) != expected_key


def test_challenge_signature_verifies() -> None:
    """The PASSWORD_CLAIM_SIGNATURE is what Cognito would compute."""
    srp = SrpSession(POOL_ID)
    salt = int.from_bytes(os.urandom(16), "big")
    small_b = int.from_bytes(os.urandom(32), "big")
    large_b, expected_key = _server_key("uid", "pw", salt, srp.large_a, small_b)
    secret_block = base64.b64encode(os.urandom(64)).decode()
    now = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)

    responses = srp.challenge_responses(
        {
            "USER_ID_FOR_SRP": "uid",
            "SRP_B": format(large_b, "x"),
            "SALT": format(salt, "x"),
            "SECRET_BLOCK": secret_block,
        },
        "pw",
        now,
    )

    message = (
        b"TESTPOOL"
        + b"uid"
        + base64.b64decode(secret_block)
        + cognito_timestamp(now).encode()
    )
    expected = base64.b64encode(
        hmac.new(expected_key, message, hashlib.sha256).digest()
    ).decode()
    assert responses == {
        "USERNAME": "uid",
        "PASSWORD_CLAIM_SECRET_BLOCK": secret_block,
        "PASSWORD_CLAIM_SIGNATURE": expected,
        "TIMESTAMP": "Fri Jan 2 03:04:05 UTC 2026",
    }


def test_matches_pycognito_known_answer() -> None:
    """Same inputs give the same proof as pycognito, an independent implementation.

    The expected values were produced by pycognito's AWSSRP (the SRP client
    Home Assistant Cloud uses) with these fixed inputs. This catches bugs that
    a client-versus-simulated-server test can't, because both sides there
    share this module's helpers.
    """
    srp = SrpSession(POOL_ID, small_a=int("1f" * 64, 16))
    server_b = pow(5, 123456789, SrpSession.big_n)
    salt = "a1b2c3d4e5f60718293a4b5c6d7e8f90"
    password = "correct horse ÆØÅ"

    assert format(srp.large_a, "x").startswith("80dfc948288090d51538f995547b5892")
    key = srp.password_key("user-id-123", password, server_b, int(salt, 16))
    assert key.hex() == "32095b311064d67cb1c1a71b2c03ccea"

    responses = srp.challenge_responses(
        {
            "USER_ID_FOR_SRP": "user-id-123",
            "SRP_B": format(server_b, "x"),
            "SALT": salt,
            "SECRET_BLOCK": base64.b64encode(bytes(range(64))).decode(),
        },
        password,
        datetime(2026, 3, 5, 7, 8, 9, tzinfo=UTC),
    )
    assert responses["TIMESTAMP"] == "Thu Mar 5 07:08:09 UTC 2026"
    assert (
        responses["PASSWORD_CLAIM_SIGNATURE"]
        == "eKP6IM+7ZmMrvRRBAIXmqcIBkk8pLN73yOtobEqw6lE="
    )
