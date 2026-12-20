"""Which enquiry an e-mail answers.

Every reply we send carries a Message-ID that names its enquiry and is signed with the site's
secret key. A mail program that answers copies that ID into ``In-Reply-To`` and ``References``.
An inbound e-mail joins an enquiry only when one of those IDs carries a valid signature: a
subject or a typed number never does, so nobody can write into an enquiry they got no reply to.
"""

import re
import secrets

from django.conf import settings
from django.utils.crypto import constant_time_compare, salted_hmac

_SALT = "core.enquiries.reply"
_SIGNED = re.compile(r"<enquiry\.(\d{1,18})\.([A-Za-z0-9_-]{8,24})\.([0-9a-f]{40})@[^<>\s]+>")
#: A Message-ID as mail programs write it. Anything else from an inbound e-mail is not kept.
MESSAGE_ID = re.compile(r"<[^<>\s]{1,250}>")


def _signature(pk: str, nonce: str) -> str:
    return salted_hmac(_SALT, f"{pk}.{nonce}", algorithm="sha256").hexdigest()[:40]


def _domain(address: str) -> str:
    domain = address.rpartition("@")[2].strip().strip(">").lower()
    return domain if re.fullmatch(r"[a-z0-9.-]+", domain) else "localhost"


def new_message_id(enquiry, reply_address: str = "") -> str:
    """The Message-ID of a new reply to ``enquiry``, on the domain of ``reply_address`` (the
    site's sender address when empty)."""
    nonce = secrets.token_urlsafe(9)
    domain = _domain(reply_address or settings.DEFAULT_FROM_EMAIL)
    return f"<enquiry.{enquiry.pk}.{nonce}.{_signature(str(enquiry.pk), nonce)}@{domain}>"


def answered_enquiry_pk(references: str) -> int | None:
    """The enquiry the e-mail with these ``In-Reply-To``/``References`` headers answers: the
    last ID of ours whose signature holds. None when there is none."""
    for pk, nonce, signature in reversed(_SIGNED.findall(references or "")):
        if constant_time_compare(signature, _signature(pk, nonce)):
            return int(pk)
    return None
