"""Signed tie-at-the-cut confirmation tokens for seeding a stage from its source standings."""

from django.core import signing

from soccer.services import ConfirmedCutSnapshot

# The salt keeps tokens signed for other purposes (e.g. password reset) from replaying here.
_CONFIRM_SALT = "soccer.auto_seed.cut_snapshot"
# Long enough to review the tie, short enough that a stale tab can't confirm drifted state.
_CONFIRM_MAX_AGE_SECONDS = 3600


def _serialize_cut_snapshot(snapshot):
    """Signed token for a hidden field; sets are sorted so equal snapshots encode equally."""
    return signing.dumps(
        {
            "cut": snapshot.cut_position,
            "tied": sorted(snapshot.tied_ids),
            "qual": sorted(snapshot.qualifying_ids),
        },
        salt=_CONFIRM_SALT,
    )


def _is_int_list(value) -> bool:
    return isinstance(value, list) and all(isinstance(x, int) for x in value)


def _deserialize_cut_snapshot(token):
    """The ``ConfirmedCutSnapshot`` in ``token``, or ``None`` if missing/forged/expired/malformed."""
    if not token:
        return None
    try:
        payload = signing.loads(token, salt=_CONFIRM_SALT, max_age=_CONFIRM_MAX_AGE_SECONDS)
    except signing.BadSignature:
        return None
    if not isinstance(payload, dict) or not isinstance(payload.get("cut"), int):
        return None
    tied, qual = payload.get("tied"), payload.get("qual")
    if not _is_int_list(tied) or not _is_int_list(qual):
        return None
    return ConfirmedCutSnapshot(
        cut_position=payload["cut"], tied_ids=frozenset(tied), qualifying_ids=frozenset(qual)
    )
