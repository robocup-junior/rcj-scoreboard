"""Team contact kinds (TP-12 b): the seed, the lookups and the one delete rule."""

from __future__ import annotations

from dataclasses import dataclass

from django.db import transaction
from django.db.models import Count
from django.db.models.signals import post_save
from django.dispatch import receiver
from django.utils.translation import gettext as _

from core.models import ContactKind, TeamContact, Tournament
from core.seeded_vocab import attach_map, clean_vocab_name, ensure_seeded, unique_slug


@dataclass(frozen=True)
class Seed:
    key: str
    name: str


#: In display order. Both are built in; the names are stored.
SEED = (Seed("member", "Member"), Seed("mentor", "Mentor"))  # not translated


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
    """Give the tournament its seeded kinds when it has none; never touches existing rows."""
    ensure_seeded(ContactKind, tournament, seed_rows, "contact_kinds")


def kinds_of(tournament) -> list[ContactKind]:
    return list(ContactKind.objects.filter(tournament=tournament)) or seed_rows(tournament.pk)


def keys_of(tournament) -> tuple[str, ...]:
    return tuple(k.key for k in kinds_of(tournament))


def name_map(tournament) -> dict[str, str]:
    return {k.key: k.name for k in kinds_of(tournament)}


def attach_names(tournament, contacts):
    """Hand every contact the name map, so ``get_kind_display`` costs no query."""
    return attach_map(contacts, "_kind_names", name_map(tournament))


def in_use(kind: ContactKind) -> int:
    return TeamContact.objects.filter(
        team__league__tournament_id=kind.tournament_id, kind=kind.key
    ).count()


def usage_counts(tournament) -> dict[str, int]:
    """Contact counts per kind key in one grouped query."""
    return dict(
        TeamContact.objects.filter(team__league__tournament=tournament)
        .values_list("kind")
        .annotate(n=Count("pk"))
    )


def _clean_name(name, tournament, exclude_pk=None) -> str:
    return clean_vocab_name(
        name,
        ContactKind.objects.filter(tournament=tournament),
        error_cls=KindError,
        blank_msg=_("Give the kind a name."),
        dup_msg=_("There is already a contact kind called {name}."),
        exclude_pk=exclude_pk,
    )


def add_kind(tournament, name) -> ContactKind:
    ensure(tournament)
    name = _clean_name(name, tournament)
    existing = kinds_of(tournament)
    return ContactKind.objects.create(
        tournament=tournament,
        key=unique_slug(name, {k.key for k in existing}, max_length=40, fallback="kind", sep="_"),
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
    """Delete a kind. Contacts of it move to ``move_to`` (each saved on its own for audit)."""
    if kind.built_in:
        raise KindError(_("Member and Mentor are built in and cannot be deleted."))
    contacts = list(
        TeamContact.objects.filter(team__league__tournament_id=kind.tournament_id, kind=kind.key)
    )
    if contacts and move_to is None:
        raise KindError(_("Choose which kind the contacts move to first."))
    if move_to is not None and (
        move_to.tournament_id != kind.tournament_id or move_to.pk == kind.pk
    ):
        raise KindError(_("Choose another kind of this tournament."))
    for contact in contacts:
        contact.kind = move_to.key
        contact.save(update_fields=["kind"])
    kind.delete()
    return len(contacts)


@receiver(post_save, sender=Tournament, dispatch_uid="core.teams.contact_kinds.seed")
def _seed_new_tournament(sender, instance, created, raw=False, **kwargs):
    if created and not raw:
        ensure(instance)
