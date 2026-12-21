"""Server side of Cognito SRP, for tests."""

from __future__ import annotations

import hashlib

from custom_components.abralife.abra_client import SrpSession, _hex_hash, _hkdf, pad_hex


def server_key(
    pool_id: str, user_id: str, password: str, salt: int, large_a: int, small_b: int
) -> tuple[int, bytes]:
    """What Cognito computes: B and the shared key (RFC 5054 server side)."""
    n, g, k = SrpSession.big_n, SrpSession.g, SrpSession.k
    pool_name = pool_id.split("_")[1]
    user_hash = hashlib.sha256(f"{pool_name}{user_id}:{password}".encode()).hexdigest()
    x = int(_hex_hash(pad_hex(salt) + user_hash), 16)
    verifier = pow(g, x, n)
    large_b = (k * verifier + pow(g, small_b, n)) % n
    u = int(_hex_hash(pad_hex(large_a) + pad_hex(large_b)), 16)
    secret = pow(large_a * pow(verifier, u, n), small_b, n)
    key = _hkdf(bytes.fromhex(pad_hex(secret)), bytes.fromhex(pad_hex(u)))
    return large_b, key
