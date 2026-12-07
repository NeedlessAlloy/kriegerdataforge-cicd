"""
A stand in for GitHub's OIDC signing, for the anchor's tests in test_terraform_run_anchor.py.

An RSA key made from a fixed seed with the standard library alone, so no key is ever committed, its published form as
GitHub's key set writes one, and tokens signed RS256 as GitHub signs them. The encoding is built here from RFC 8017
apart from the module under test, so a wrong constant there fails the tests rather than agreeing with itself.
"""

from __future__ import annotations

import base64
import hashlib
import json
import random

# the DigestInfo of SHA-256 (RFC 8017, 9.2, note 1), written apart from terraform_run's own copy
DIGEST_INFO = bytes.fromhex("3031300d060960864801650304020105000420")

# the public exponent every key here takes, and the odd numbers below it a candidate is first divided by
EXPONENT = 65537
SMALL    = [p for p in range(3, 2000, 2) if all(p % q for q in range(3, int(p ** 0.5) + 1, 2))]


def _probable_prime(bits: int, rng: random.Random) -> int:
    """
    A probable prime of exactly this many bits whose predecessor is coprime to the exponent, by Miller and Rabin's
    test with 40 rounds.

    Args:
        bits: Its size
        rng: The seeded source

    Returns:
        The prime
    """
    while True:
        candidate = rng.getrandbits(bits) | (1 << (bits - 1)) | 1
        if any(candidate % p == 0 for p in SMALL) or (candidate - 1) % EXPONENT == 0:
            continue
        odd, twos = candidate - 1, 0
        while odd % 2 == 0:
            odd, twos = odd // 2, twos + 1
        if all(_passes(candidate, odd, twos, rng.randrange(2, candidate - 1)) for _ in range(40)):
            return candidate


def _passes(candidate: int, odd: int, twos: int, base: int) -> bool:
    """
    Whether a candidate passes one round of Miller and Rabin's test for a base.

    Args:
        candidate: The number tested
        odd: Its predecessor's odd part
        twos: How many times two divides its predecessor
        base: The round's base

    Returns:
        Whether it passes
    """
    witness = pow(base, odd, candidate)
    if witness in (1, candidate - 1):
        return True
    for _ in range(twos - 1):
        witness = pow(witness, 2, candidate)
        if witness == candidate - 1:
            return True
    return False


def make_key(seed: int, bits: int = 2048) -> tuple[int, int, int]:
    """
    An RSA key of exactly this many bits from a fixed seed, 2048 unless a width that is no whole number of bytes is
    wanted.

    Args:
        seed: The seed
        bits: The modulus's width

    Returns:
        Its modulus, public exponent and private exponent
    """
    rng = random.Random(seed)
    while True:
        first, second = _probable_prime((bits + 1) // 2, rng), _probable_prime(bits // 2, rng)
        modulus = first * second
        if first != second and modulus.bit_length() == bits:
            return modulus, EXPONENT, pow(EXPONENT, -1, (first - 1) * (second - 1))


def b64url(data: bytes) -> str:
    """
    Bytes in base64url without padding, as a token writes them.

    Args:
        data: The bytes

    Returns:
        The text
    """
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def token_part(value: dict) -> str:
    """
    A token's header or claims as it writes them.

    Args:
        value: The object

    Returns:
        The part
    """
    return b64url(json.dumps(value, separators = (",", ":")).encode("utf-8"))


def sign(signed: bytes, key: tuple[int, int, int]) -> bytes:
    """
    An RS256 signature, RSASSA-PKCS1-v1_5 with SHA-256 (RFC 8017, 8.2.1).

    Args:
        signed: The bytes signed
        key: The key

    Returns:
        The signature
    """
    modulus, _exponent, private = key
    size    = (modulus.bit_length() + 7) // 8
    info    = DIGEST_INFO + hashlib.sha256(signed).digest()
    encoded = b"\x00\x01" + b"\xff" * (size - len(info) - 3) + b"\x00" + info
    return pow(int.from_bytes(encoded, "big"), private, modulus).to_bytes(size, "big")


def signed_token(claims: dict, key: tuple[int, int, int], header: dict) -> str:
    """
    A token signed RS256 as GitHub signs one.

    Args:
        claims: Its claims
        key: The signing key
        header: Its header

    Returns:
        The token
    """
    head = token_part(header)
    body = token_part(claims)
    return f"{head}.{body}.{b64url(sign(f'{head}.{body}'.encode('ascii'), key))}"


def published_keys(*pairs: tuple[str, tuple[int, int, int]]) -> dict:
    """
    The key set as GitHub publishes one, each key by its id.

    Args:
        pairs: Each key id and its key

    Returns:
        The key set
    """
    keys = []
    for kid, (modulus, exponent, _private) in pairs:
        n = modulus.to_bytes((modulus.bit_length() + 7) // 8, "big")
        e = exponent.to_bytes((exponent.bit_length() + 7) // 8, "big")
        keys.append({"kty": "RSA", "kid": kid, "alg": "RS256", "use": "sig", "n": b64url(n), "e": b64url(e)})
    return {"keys": keys}


def cube_root(value: int) -> int:
    """
    The integer cube root of a value, rounded down, by Newton's method.

    Args:
        value: The value

    Returns:
        The root
    """
    root = 1 << ((value.bit_length() + 2) // 3)
    while True:
        lower = (2 * root + value // (root * root)) // 3
        if lower >= root:
            break
        root = lower
    while root ** 3 > value:
        root -= 1
    return root
