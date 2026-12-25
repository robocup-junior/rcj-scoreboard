"""Team contact kinds: a contact, an audience and a mail name a ``ContactKind`` by its ``key``."""

from django.db import transaction
from django.db.models import Count

from core.models import ContactKind, TeamContact
from core.seeded import ListError, SeededList

#: The sending code speaks of mentors, so both are built in.
SEED = (
    ContactKind(key="member", name="Member", built_in=True),
    ContactKind(key="mentor", name="Mentor", built_in=True),
)
KINDS = SeededList(
    SEED,
    no_name="Give the kind a name.",
    taken="There is already a contact kind called {}.",
)
kinds_of = KINDS.rows
name_map = KINDS.names


def keys_of(tournament) -> tuple[str, ...]:
    return tuple(name_map(tournament))


def attach_names(tournament, contacts) -> None:
    """Hand every contact the name map, so ``get_kind_display`` costs no query."""
    names = name_map(tournament)
    for contact in contacts:
        contact._kind_names = names


def use_counts(tournament) -> dict[str, int]:
    """Contacts per kind key, for the whole list in one query."""
    return dict(
        TeamContact.objects.filter(team__league__tournament=tournament)
        .order_by()
        .values_list("kind")
        .annotate(n=Count("pk"))
    )


def contacts_of(kind: ContactKind):
    return TeamContact.objects.filter(team__league__tournament_id=kind.tournament_id, kind=kind.key)


def add_kind(tournament, name) -> ContactKind:
    KINDS.ensure(tournament)
    kind = ContactKind(tournament=tournament, name=KINDS.clean_name(tournament, name))
    KINDS.place(kind)
    kind.save()
    return kind


def rename_kind(kind: ContactKind, name) -> None:
    name = KINDS.clean_name(kind.tournament, name, exclude=kind)
    if name != kind.name:
        kind.name = name
        kind.save(update_fields=["name"])


@transaction.atomic
def delete_kind(kind: ContactKind, *, move_to: ContactKind | None = None) -> int:
    """Delete a kind. Contacts of it move to ``move_to`` (a kind of the same tournament). The
    built-in Member and Mentor cannot go. Each moved contact is saved on its own, so the audit
    log shows the move."""
    if kind.built_in:
        raise ListError("Member and Mentor are built in and cannot be deleted.")
    contacts = list(contacts_of(kind))
    if contacts and move_to is None:
        raise ListError("Choose which kind the contacts move to first.")
    if move_to is not None and (
        move_to.tournament_id != kind.tournament_id or move_to.pk == kind.pk
    ):
        raise ListError("Choose another kind of this tournament.")
    for contact in contacts:
        contact.kind = move_to.key
        contact.save(update_fields=["kind"])
    kind.delete()
    return len(contacts)
