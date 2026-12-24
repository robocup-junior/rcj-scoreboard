"""Team contact kinds (TP-12 b): the seed, the lookups and the one delete rule.

A kind is a tournament-local row (``ContactKind``) keyed like a calendar item category: a
contact, an audience and a mail name it by ``key``, and the host can rename it without touching
any of them. ``ensure`` seeds Member and Mentor; it runs when a tournament is created, in the
migration for existing ones, and on the POST paths that change kinds. Reading never writes.
"""

from __future__ import annotations

from dataclasses import dataclass

from auditlog.models import LogEntry
from django.db import transaction
from django.db.models import Count
from django.db.models.signals import post_save
from django.dispatch import receiver

from core.activity.audit import created_changes, log_bulk, not_yet_logged, seed_context
from core.concurrency import snapshot_token
from core.models import ContactKind, TeamContact, Tournament


@dataclass(frozen=True)
class Seed:
    key: str
    name: str


#: In display order. The sending code speaks of mentors, so both are built in.
SEED = (Seed("member", "Member"), Seed("mentor", "Mentor"))


class KindError(Exception):
    pass


def seed_rows(tournament_id: int) -> list[ContactKind]:
    return [
        ContactKind(
            tournament_id=tournament_id, key=s.key, name=s.name, order=i * 10, built_in=True
        )
        for i, s in enumerate(SEED)
    ]


def ensure(tournament) -> None:
    """Give the tournament its seeded kinds when it has none; never touches existing rows.

    A write. Each seeded row gets its own CREATE entry, marked as a seed (``source: system``)."""
    if ContactKind.objects.filter(tournament=tournament).exists():
        return
    with transaction.atomic(), seed_context("contact_kinds"):
        ContactKind.objects.bulk_create(seed_rows(tournament.pk), ignore_conflicts=True)
        log_bulk(
            not_yet_logged(ContactKind.objects.filter(tournament=tournament)),
            action=LogEntry.Action.CREATE,
            actor=None,
            changes_for=created_changes,
        )


def kinds_of(tournament) -> list[ContactKind]:
    """The tournament's kinds in order. A tournament with no stored rows (one made outside the
    app) is shown the seed as unsaved rows, which ``ensure`` stores."""
    rows = list(ContactKind.objects.filter(tournament=tournament))
    return rows or seed_rows(tournament.pk)


def edit_token(tournament) -> str:
    """Snapshot what the Contact kinds page shows and saves. By key, so that the seed shown
    before it is stored counts as the rows ``ensure`` then stores."""
    return snapshot_token(tournament, [(k.key, k.name) for k in kinds_of(tournament)])


def keys_of(tournament) -> tuple[str, ...]:
    return tuple(k.key for k in kinds_of(tournament))


def name_map(tournament) -> dict[str, str]:
    return {k.key: k.name for k in kinds_of(tournament)}


def attach_names(tournament, contacts):
    """Hand every contact the name map, so ``get_kind_display`` costs no query."""
    names = name_map(tournament)
    contacts = list(contacts)
    for contact in contacts:
        contact._kind_names = names
    return contacts


def use_counts(tournament) -> dict[str, int]:
    """Contacts per kind key, for the whole list in one query."""
    return dict(
        TeamContact.objects.filter(team__league__tournament=tournament)
        .order_by()
        .values_list("kind")
        .annotate(n=Count("pk"))
    )


def in_use(kind: ContactKind) -> int:
    return TeamContact.objects.filter(
        team__league__tournament_id=kind.tournament_id, kind=kind.key
    ).count()


def _slugify_key(name: str, taken: set[str]) -> str:
    from django.utils.text import slugify

    base = (slugify(name).replace("-", "_") or "kind")[:36]
    key, n = base, 2
    while key in taken:
        key = f"{base}_{n}"
        n += 1
    return key


def _clean_name(name, tournament, exclude_pk=None) -> str:
    name = (name or "").strip()
    if not name:
        raise KindError("Give the kind a name.")
    if len(name) > 60:
        raise KindError("The name is too long (60 characters at most).")
    clash = ContactKind.objects.filter(tournament=tournament, name__iexact=name)
    if exclude_pk:
        clash = clash.exclude(pk=exclude_pk)
    if clash.exists():
        raise KindError(f"There is already a contact kind called {name}.")
    return name


def add_kind(tournament, name) -> ContactKind:
    ensure(tournament)
    name = _clean_name(name, tournament)
    existing = kinds_of(tournament)
    return ContactKind.objects.create(
        tournament=tournament,
        key=_slugify_key(name, {k.key for k in existing}),
        name=name,
        order=max((k.order for k in existing), default=0) + 10,
    )


def rename_kind(kind: ContactKind, name) -> ContactKind:
    name = _clean_name(name, kind.tournament, exclude_pk=kind.pk)
    if name != kind.name:
        kind.name = name
        kind.save(update_fields=["name"])
    return kind


@transaction.atomic
def delete_kind(kind: ContactKind, *, move_to: ContactKind | None = None) -> int:
    """Delete a kind. Contacts of it move to ``move_to`` (a kind of the same tournament). The
    built-in Member and Mentor cannot go. Each moved contact is saved on its own, so the audit
    log shows the move."""
    if kind.built_in:
        raise KindError("Member and Mentor are built in and cannot be deleted.")
    contacts = list(
        TeamContact.objects.filter(team__league__tournament_id=kind.tournament_id, kind=kind.key)
    )
    if contacts and move_to is None:
        raise KindError("Choose which kind the contacts move to first.")
    if move_to is not None and (
        move_to.tournament_id != kind.tournament_id or move_to.pk == kind.pk
    ):
        raise KindError("Choose another kind of this tournament.")
    for contact in contacts:
        contact.kind = move_to.key
        contact.save(update_fields=["kind"])
    kind.delete()
    return len(contacts)


@receiver(post_save, sender=Tournament, dispatch_uid="core.teams.contact_kinds.seed")
def _seed_new_tournament(sender, instance, created, raw=False, **kwargs):
    if created and not raw:
        ensure(instance)
