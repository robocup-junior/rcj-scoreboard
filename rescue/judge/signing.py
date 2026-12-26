"""Signing a run (D13, D115): the judge's and the captain's signature, one ``RunSignature`` row per
role, written in place. A signature is a drawn PNG or, with no image, a typed name. The captain
answers (agrees, or does not agree with a comment) or says why they cannot sign. The caller holds the
run's row lock and has checked the run may still be signed."""

from __future__ import annotations

import base64
import binascii
import io

from django.utils import timezone
from PIL import Image, UnidentifiedImageError

from core.people.seats import user_names
from rescue.judge.models import RunSignature

PREFIX = "data:image/png;base64,"
#: The most a drawn signature may weigh, as PNG bytes, and its longest side in pixels.
IMAGE_MAX_BYTES = 200_000
IMAGE_MAX_SIDE = 2000
NAME_MAX = 120
COMMENT_MAX = 1000
REASON_MAX = 300

ROLES = (RunSignature.Role.JUDGE, RunSignature.Role.CAPTAIN)


class InvalidSignature(ValueError):
    """The posted signature is refused; ``code`` names why and the message is a plain sentence."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _text(value, *, limit: int, what: str) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise InvalidSignature("invalid", f"The {what} must be text.")
    value = " ".join(value.split()) if what == "name" else value.strip()
    if len(value) > limit:
        raise InvalidSignature("invalid", f"The {what} is too long (at most {limit} characters).")
    return value


def decode_image(data) -> bytes:
    """The PNG bytes of a ``data:image/png;base64,…`` URL; ``b""`` for no image (a typed name). Raises
    :class:`InvalidSignature` for anything but a PNG within the size cap."""
    if data in (None, ""):
        return b""
    if not isinstance(data, str) or not data.startswith(PREFIX):
        raise InvalidSignature("invalid_image", "The signature must be a PNG image.")
    encoded = data[len(PREFIX) :]
    if len(encoded) > IMAGE_MAX_BYTES * 4 // 3 + 4:
        raise InvalidSignature("invalid_image", "The signature image is too large.")
    try:
        raw = base64.b64decode(encoded, validate=True)
    except binascii.Error:
        raise InvalidSignature("invalid_image", "The signature image is not valid.") from None
    if len(raw) > IMAGE_MAX_BYTES:
        raise InvalidSignature("invalid_image", "The signature image is too large.")
    try:
        with Image.open(io.BytesIO(raw)) as image:
            image.verify()
            png, side = image.format == "PNG", max(image.size)
    except UnidentifiedImageError, OSError, SyntaxError, Image.DecompressionBombError:
        png, side = False, 0
    if not png or side > IMAGE_MAX_SIDE:
        raise InvalidSignature("invalid_image", "The signature must be a PNG image.")
    return raw


def clean(body: dict) -> dict:
    """The fields of a ``RunSignature`` from a posted ``{role, name, image, agrees, comment,
    cannot_sign_reason}``. Raises :class:`InvalidSignature`."""
    role = body.get("role")
    if role not in ROLES:
        raise InvalidSignature("invalid", "Sign as the judge or as the captain.")
    name = _text(body.get("name"), limit=NAME_MAX, what="name")
    if not name:
        raise InvalidSignature("name_missing", "Write the name of the person signing.")
    image = decode_image(body.get("image"))
    agrees, comment = (
        body.get("agrees"),
        _text(body.get("comment"), limit=COMMENT_MAX, what="comment"),
    )
    reason = _text(body.get("cannot_sign_reason"), limit=REASON_MAX, what="reason")
    if agrees is not None and not isinstance(agrees, bool):
        raise InvalidSignature("invalid", "The answer must be yes or no.")
    if role == RunSignature.Role.JUDGE:
        if agrees is not None or comment or reason:
            raise InvalidSignature("invalid", "The judge only signs; the captain answers.")
    elif reason:
        if agrees is not None or comment or image:
            raise InvalidSignature(
                "invalid", "A captain who cannot sign gives the reason and nothing else."
            )
    elif agrees is None:
        raise InvalidSignature(
            "answer_missing", "The captain says if the team agrees, or why they cannot sign."
        )
    elif agrees is False and not comment:
        raise InvalidSignature(
            "comment_missing", "Say why the team does not agree: a comment is needed."
        )
    return {
        "name": name,
        "image": image,
        "agrees": agrees,
        "comment": comment,
        "cannot_sign_reason": reason,
    }


def sign(run, body: dict, seen) -> RunSignature:
    """Store the signature in ``body`` on ``run``. One live row per role: the judge signing again
    replaces theirs in place; a captain's earlier signature is withdrawn, not overwritten (D115: a
    signature is never deleted, and the team's answer keeps its history). ``seen()`` gives the score
    and time kept with the captain's, or refuses."""
    fields = clean(body)
    if body["role"] == RunSignature.Role.CAPTAIN:
        fields.update(seen())
        RunSignature.withdraw(run, "The captain signed again.", role=RunSignature.Role.CAPTAIN)
        return RunSignature.objects.create(
            run=run, role=body["role"], signed_at=timezone.now(), **fields
        )
    row, _ = RunSignature.objects.update_or_create(
        run=run, role=body["role"], defaults={**fields, "signed_at": timezone.now()}
    )
    return row


def rows(run) -> dict[str, RunSignature | None]:
    """``{role: its row or None}`` of ``run``."""
    found = {row.role: row for row in RunSignature.objects.filter(run=run)}
    return {role: found.get(role) for role in ROLES}


def dump(row: RunSignature | None) -> dict | None:
    """A signature as the judge pages read it (``image_url`` is a data URL; None: not signed)."""
    if row is None:
        return None
    image = bytes(row.image)
    return {
        "name": row.name,
        "signed_at": row.signed_at.isoformat(),
        "agrees": row.agrees,
        "comment": row.comment,
        "cannot_sign_reason": row.cannot_sign_reason,
        "image_url": PREFIX + base64.b64encode(image).decode("ascii") if image else None,
        "typed": not image,
    }


def dump_all(run) -> dict[str, dict | None]:
    return {role: dump(row) for role, row in rows(run).items()}


def withdrawn(run) -> list[RunSignature]:
    """The signatures taken back from ``run``, oldest first: the run page's signature history. Each
    row carries ``by_name``, the tournament's name for who took it back."""
    rows = list(
        RunSignature.every.filter(run=run, withdrawn_at__isnull=False)
        .defer("image")
        .order_by("withdrawn_at", "role")
    )
    ids = {row.withdrawn_by_id for row in rows if row.withdrawn_by_id}
    names = user_names(run.stage.league.tournament, ids) if ids else {}
    for row in rows:
        row.by_name = names.get(row.withdrawn_by_id, "")
    return rows


def disputed_ids(runs) -> set[int]:
    """The ids of ``runs`` whose captain did not agree (*Disputed*): one query for all of them."""
    return set(
        RunSignature.objects.filter(
            run__in=runs, role=RunSignature.Role.CAPTAIN, agrees=False
        ).values_list("run_id", flat=True)
    )


def is_disputed(run) -> bool:
    return bool(disputed_ids([run.pk]))
