"""A phone that receives encrypted push messages, as the app does it (RFC 8291)."""

import base64
import json

from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from core.notifications.push.webpush import encode


def decode(text):
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def private_key(text):
    return ec.derive_private_key(int.from_bytes(decode(text)), ec.SECP256R1())


class Phone:
    def __init__(self, key=None, secret=b"0123456789abcdef"):
        self._key, self._secret = key or ec.generate_private_key(ec.SECP256R1()), secret
        self._point = self._key.public_key().public_bytes(
            Encoding.X962, PublicFormat.UncompressedPoint
        )
        self.keys = (encode(self._point), encode(secret))

    def decrypt(self, data):
        raw = decode(data)
        salt, theirs, sealed = raw[:16], raw[21:86], raw[86:]

        def derive(key, salt, info, length):
            return HKDF(algorithm=SHA256(), length=length, salt=salt, info=info).derive(key)

        point = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), theirs)
        shared = self._key.exchange(ec.ECDH(), point)
        both = derive(shared, self._secret, b"WebPush: info\0" + self._point + theirs, 32)
        key = derive(both, salt, b"Content-Encoding: aes128gcm\0", 16)
        nonce = derive(both, salt, b"Content-Encoding: nonce\0", 12)
        return AESGCM(key).decrypt(nonce, sealed, None).rstrip(b"\0")[:-1]

    def read(self, message):
        return json.loads(self.decrypt(message["data"]["encrypted"]))
