"""The ballot signature: a linkable ring signature over the roll of an election.

The scheme is LSAG (Liu, Wei, Wong: "Linkable Spontaneous Anonymous Group Signature for Ad Hoc
Groups", ACISP 2004) over ristretto255. A signature shows that the holder of one of the keys on
the roll signed the ballot, without showing which key. Every signature made with the same key in
the same election carries the same ``tag`` (the key image), so a second ballot from one key is
seen and refused, while tags of different elections cannot be matched: the tag is taken on a base
derived from the election's id.

The bytes are fixed here and in ``static/js/regional_ballot.js``; the two must agree, which
``regional/tests/test_lsag.py`` checks against signatures made by the script.

    base(election)  = from_uniform(H("rcj-ballot-v1/base\\0" || election id))
    ring digest     = H("rcj-ballot-v1/ring\\0" || every key on the ring, in roll order)
    message         = H("rcj-ballot-v1/vote\\0" || election id "\\0" option "\\0" roll position)
    challenge(L, R) = H("rcj-ballot-v1/challenge\\0" || ring digest || tag || message || L || R)
                      read as a little-endian integer modulo the group order

H is SHA-512. Group elements and scalars travel as lowercase hex of their 32 bytes.
"""

import hashlib
import secrets
from dataclasses import dataclass

from regional.ballot import ristretto

DOMAIN = b"rcj-ballot-v1"


def _tagged(label: bytes, *parts: bytes) -> bytes:
    return hashlib.sha512(DOMAIN + b"/" + label + b"\0" + b"".join(parts)).digest()


def election_base(election_uid: str) -> ristretto.Point:
    """The election's second base. Derived by the one-way map, never as a multiple of the
    generator: a known multiple would let anyone link a voter's tags across elections."""
    return ristretto.from_uniform(_tagged(b"base", election_uid.encode()))


def ring_digest(ring: list[bytes]) -> bytes:
    return _tagged(b"ring", *ring)


def ballot_message(election_uid: str, option_id: int, roll_seq: int) -> bytes:
    return _tagged(b"vote", f"{election_uid}\0{option_id}\0{roll_seq}".encode())


def _challenge(prefix: bytes, left: ristretto.Point, right: ristretto.Point) -> int:
    digest = hashlib.sha512(prefix + ristretto.encode(left) + ristretto.encode(right)).digest()
    return int.from_bytes(digest, "little") % ristretto.ORDER


def _prefix(ring: list[bytes], tag: bytes, message: bytes) -> bytes:
    return DOMAIN + b"/challenge\0" + ring_digest(ring) + tag + message


@dataclass(frozen=True)
class Signature:
    tag: bytes
    c0: int
    responses: tuple[int, ...]

    @classmethod
    def from_hex(cls, tag: str, c0: str, responses: list[str]) -> Signature:
        """Parse what a browser posted. ``ValueError`` for anything malformed."""
        if not isinstance(tag, str) or not isinstance(c0, str) or not isinstance(responses, list):
            raise ValueError("malformed signature")
        if not all(isinstance(item, str) for item in responses):
            raise ValueError("malformed signature")
        return cls(
            tag=_unhex(tag),
            c0=ristretto.scalar_from_bytes(_unhex(c0)),
            responses=tuple(ristretto.scalar_from_bytes(_unhex(item)) for item in responses),
        )

    def as_hex(self) -> dict:
        return {
            "tag": self.tag.hex(),
            "c0": ristretto.scalar_to_bytes(self.c0).hex(),
            "s": [ristretto.scalar_to_bytes(item).hex() for item in self.responses],
        }


def _unhex(text: str) -> bytes:
    if len(text) != 64 or text != text.lower():
        raise ValueError("expected 64 lowercase hex digits")
    return bytes.fromhex(text)


def parse_public_key(text: str) -> bytes:
    """A voter's public key as posted: a canonical group element other than the identity."""
    data = _unhex(text)
    if ristretto.equals(ristretto.decode(data), ristretto.IDENTITY):
        raise ValueError("the identity is not a key")
    return data


def verify(ring: list[bytes], message: bytes, base: ristretto.Point, signature: Signature) -> bool:
    """Whether ``signature`` on ``message`` was made by the holder of one key on ``ring``."""
    if not ring or len(signature.responses) != len(ring):
        return False
    try:
        tag = ristretto.decode(signature.tag)
        keys = [ristretto.decode(key) for key in ring]
    except ValueError:
        return False
    if ristretto.equals(tag, ristretto.IDENTITY):
        return False
    prefix = _prefix(ring, signature.tag, message)
    c = signature.c0
    for key, s in zip(keys, signature.responses, strict=True):
        left = ristretto.double_multiply(s, ristretto.BASE, c, key)
        right = ristretto.double_multiply(s, base, c, tag)
        c = _challenge(prefix, left, right)
    return c == signature.c0


def public_key(secret: int) -> bytes:
    return ristretto.encode(ristretto.multiply(secret, ristretto.BASE))


def key_tag(secret: int, base: ristretto.Point) -> bytes:
    return ristretto.encode(ristretto.multiply(secret, base))


def sign(
    ring: list[bytes], message: bytes, base: ristretto.Point, secret: int, index: int
) -> Signature:
    """Sign as the key at ``index`` of ``ring``. For tests and invented demo data only: this code
    is not constant time, and a real voter's key never leaves the browser unwrapped."""
    n = len(ring)
    keys = [ristretto.decode(key) for key in ring]
    tag_point = ristretto.multiply(secret, base)
    tag = ristretto.encode(tag_point)
    prefix = _prefix(ring, tag, message)
    alpha = 1 + secrets.randbelow(ristretto.ORDER - 1)
    challenges = [0] * n
    responses = [0] * n
    challenges[(index + 1) % n] = _challenge(
        prefix, ristretto.multiply(alpha, ristretto.BASE), ristretto.multiply(alpha, base)
    )
    for step in range(1, n):
        i = (index + step) % n
        responses[i] = 1 + secrets.randbelow(ristretto.ORDER - 1)
        left = ristretto.double_multiply(responses[i], ristretto.BASE, challenges[i], keys[i])
        right = ristretto.double_multiply(responses[i], base, challenges[i], tag_point)
        challenges[(i + 1) % n] = _challenge(prefix, left, right)
    responses[index] = (alpha - challenges[index] * secret) % ristretto.ORDER
    return Signature(tag=tag, c0=challenges[0], responses=tuple(responses))
