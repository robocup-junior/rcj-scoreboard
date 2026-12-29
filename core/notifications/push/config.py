"""The site's Firebase project (#746): what a site admin enters in Site settings.

The service account key is stored encrypted with a key derived from ``SECRET_KEY``, so the
database and its backups alone cannot send. It is written, never shown: pages and the change log
name only its account and key id (``account_label``).
"""

from __future__ import annotations

import base64
import json

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from django.conf import settings
from django.core.exceptions import ValidationError
from django.views.decorators.debug import sensitive_variables
from google.auth.exceptions import GoogleAuthError
from google.oauth2 import service_account

#: The only address the server sends a signed request for an access token to.
TOKEN_URI = "https://oauth2.googleapis.com/token"
MAX_KEY_BYTES = 20_000
MAX_VALUE = 200


class Unreadable(Exception):
    """The stored key cannot be decrypted: ``SECRET_KEY`` is not the one it was saved with."""


def _cipher() -> Fernet:
    key = HKDF(algorithm=SHA256(), length=32, salt=None, info=b"core.push.service_account").derive(
        settings.SECRET_KEY.encode()
    )
    return Fernet(base64.urlsafe_b64encode(key))


@sensitive_variables()
def seal(text: str) -> str:
    return _cipher().encrypt(text.encode()).decode()


@sensitive_variables()
def unseal(stored: str) -> str:
    try:
        return _cipher().decrypt(stored.encode()).decode()
    except InvalidToken:
        raise Unreadable from None


@sensitive_variables()
def check_key(data: bytes) -> tuple[str, dict]:
    """``(text, its values)`` of an uploaded service account key. ``ValidationError`` says what is
    wrong and never quotes the file."""
    try:
        text = data.decode()
        info = json.loads(text)
        kind, uri = info["type"], info["token_uri"]
        service_account.Credentials.from_service_account_info(info)
        for name in ("project_id", "client_email", "private_key_id"):
            if not (isinstance(info[name], str) and 0 < len(info[name]) <= MAX_VALUE):
                raise ValueError
    except ValueError, KeyError, TypeError, AttributeError, GoogleAuthError:
        # The cause can quote the key, so it is not chained.
        raise ValidationError(
            "This file is not a service account key. In the Firebase console, open Project "
            'settings, Service accounts, and choose "Generate new private key".'
        ) from None
    if kind != "service_account" or uri != TOKEN_URI:
        raise ValidationError("This key is not for a Google service account.")
    return text, info


@sensitive_variables()
def project_of(stored: str) -> str:
    """The project of the stored key, or "" when it cannot be read any more."""
    try:
        return json.loads(unseal(stored))["project_id"]
    except Unreadable:
        return ""


def account_label(info: dict) -> str:
    return f"{info['client_email']}, key {info['private_key_id'][:8]}"


def client_config(site) -> dict | None:
    """The public Firebase values for the app, for each platform that has all of them. None
    without a key: the phone would switch notifications on and never get one."""
    if not site.push_service_account:
        return None
    shared = {"project_id": site.push_project_id, "sender_id": site.push_sender_id}
    platforms = {
        "android": {"api_key": site.push_android_api_key, "app_id": site.push_android_app_id},
        "ios": {
            "api_key": site.push_ios_api_key,
            "app_id": site.push_ios_app_id,
            "bundle_id": site.push_ios_bundle_id,
        },
    }
    found = {
        name: {**values, **shared}
        for name, values in platforms.items()
        if all(values.values()) and all(shared.values())
    }
    return found or None
