"""Guards that keep a row's links inside its tournament. The path from a row to its tournament
is the one its audit registration names (``core.activity.audit``)."""

from django.core.exceptions import ObjectDoesNotExist
from django.db.models.signals import m2m_changed

from core.activity.audit import AuditScopeError, tournament_id_for


def _tournament_id(obj) -> int | None:
    try:
        return tournament_id_for(obj)
    except AuditScopeError, ObjectDoesNotExist:  # a site library row; a form's unset foreign key
        return None


def foreign_errors(obj, **messages: str) -> dict[str, str]:
    """For ``clean()``: the ``messages`` of the foreign keys of ``obj`` (by field name) that point
    outside its tournament. Nothing for an unset foreign key or an ``obj`` without a tournament."""
    own = _tournament_id(obj)
    if own is None:
        return {}
    return {
        name: message
        for name, message in messages.items()
        if (target := getattr(obj, name, None)) is not None and _tournament_id(target) != own
    }


def keep_in_tournament(relation) -> None:
    """Refuse (``ValueError``) an ``add()`` or ``set()`` on the many-to-many ``relation``
    (``Field.leagues``), from either side, that links rows of two tournaments. Both of its
    models have a ``tournament`` foreign key."""

    def check(sender, instance, action, model, pk_set, **kwargs):
        if action != "pre_add" or not pk_set:
            return
        outside = model.objects.filter(pk__in=pk_set).exclude(tournament_id=instance.tournament_id)
        if names := ", ".join(sorted(map(str, outside))):
            raise ValueError(f"{sender.__name__} cannot link rows of another tournament: {names}")

    m2m_changed.connect(check, sender=relation.through, weak=False)
