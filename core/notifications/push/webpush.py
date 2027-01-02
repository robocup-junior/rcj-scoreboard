"""Encrypting a push message for one phone, so that Google and Apple cannot read it (#746).

This is the encryption of browser push (RFC 8291, with the ``aes128gcm`` coding of RFC 8188).
The phone makes a P-256 key pair and a 16-byte secret and gives the scoreboard the public key and
the secret. Every message gets a new key pair and salt here, which are not kept, so nobody but
the phone can read it, this server included.
"""

from __future__ import annotations

import base64
import binascii
import os

from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

CURVE = ec.SECP256R1()
RECORD_SIZE = 4096
#: Shorter texts are filled up to this, so the length says nothing about them.
PADDED_BYTES = 2048


def encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _decode(text: str) -> bytes:
    return base64.b64decode(text + "=" * (-len(text) % 4), altchars=b"-_", validate=True)


def valid_keys(public_key, secret) -> bool:
    """Whether a phone's ``public_key`` and ``secret`` (base64url) can be used."""
    if not isinstance(public_key, str) or not isinstance(secret, str):
        return False
    try:
        point = _decode(public_key)
        ec.EllipticCurvePublicKey.from_encoded_point(CURVE, point)
        return len(point) == 65 and len(_decode(secret)) == 16
    except ValueError, binascii.Error:
        return False


def _derive(key: bytes, salt: bytes, info: bytes, length: int) -> bytes:
    return HKDF(algorithm=SHA256(), length=length, salt=salt, info=info).derive(key)


def encrypt(text: bytes, public_key: str, secret: str) -> str:
    padding = b"\0" * max(0, PADDED_BYTES - len(text) - 1)
    sender = ec.generate_private_key(CURVE)
    return encode(_encrypt(text + b"\x02" + padding, public_key, secret, sender, os.urandom(16)))


def _encrypt(record: bytes, public_key: str, secret: str, sender, salt: bytes) -> bytes:
    """``record`` is the text, the byte 2 and any padding."""
    theirs = _decode(public_key)
    ours = sender.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
    shared = sender.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(CURVE, theirs))
    both = _derive(shared, _decode(secret), b"WebPush: info\0" + theirs + ours, 32)
    key = _derive(both, salt, b"Content-Encoding: aes128gcm\0", 16)
    nonce = _derive(both, salt, b"Content-Encoding: nonce\0", 12)
    header = salt + RECORD_SIZE.to_bytes(4) + bytes([len(ours)]) + ours
    return header + AESGCM(key).encrypt(nonce, record, None)
