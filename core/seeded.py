"""The lists every tournament starts with and its organizers then edit: contact kinds, badge kinds,
calendar item categories and field types.

Other records store a row's key, never its name, so a rename touches nothing else. Reading never
writes: a tournament without stored rows (one made outside the app) is shown the seed as unsaved
rows, which ``ensure`` stores. Wherever a method takes a tournament to read, its pk does too.
"""

import copy
from dataclasses import dataclass
from functools import cached_property

from django.db import transaction
from django.db.models import Model
from django.db.models.signals import post_save
from django.utils.text import slugify

from core.activity.audit import log_created, seed_context
from core.concurrency import snapshot_token
from core.models import Tournament


class ListError(Exception):
    """A change to a seeded list that cannot be made; the message is shown to the organizer."""


@dataclass(frozen=True, eq=False)
class SeededList[M: Model]:
    """One such list. Creating it also makes every new tournament start with its rows."""

    #: The starting rows, unsaved, in display order.
    seed: tuple[M, ...]
    #: ``clean_name``'s messages for a blank name and for a taken one (``{}`` is the name).
    no_name: str = ""
    taken: str = ""
    #: The field that holds the key, what joins its words, and the keys no added row may get.
    key: str = "key"
    separator: str = "_"
    reserved: frozenset[str] = frozenset()
    #: The fields that the list's page edits.
    edited: tuple[str, ...] = ("name",)

    def __post_init__(self):
        post_save.connect(
            self._seed_new_tournament,
            sender=Tournament,
            weak=False,
            dispatch_uid=f"core.seeded.{self.model.__name__}",
        )

    def _seed_new_tournament(self, sender, instance, created, raw=False, **kwargs):
        if created and not raw:
            self.ensure(instance)

    @cached_property
    def model(self) -> type[M]:
        return type(self.seed[0])

    def seed_rows(self, tournament) -> list[M]:
        rows = copy.deepcopy(list(self.seed))
        for place, row in enumerate(rows):
            row.tournament_id = getattr(tournament, "pk", tournament)
            row.order = place * 10
        return rows

    def ensure(self, tournament) -> None:
        """Store the seed when the tournament has no rows; never touches existing ones. A write.
        Each row gets its own CREATE entry, marked as a seed (``source: system``)."""
        stored = self.model.objects.filter(tournament=tournament)
        if stored.exists():
            return
        related_name = self.model._meta.get_field("tournament").remote_field.related_name
        with transaction.atomic(), seed_context(related_name):
            self.model.objects.bulk_create(self.seed_rows(tournament), ignore_conflicts=True)
            log_created(stored)

    def rows(self, tournament) -> list[M]:
        """The tournament's rows in order."""
        return list(self.model.objects.filter(tournament=tournament)) or self.seed_rows(tournament)

    def by_key(self, tournament) -> dict[str, M]:
        return {getattr(row, self.key): row for row in self.rows(tournament)}

    def names(self, tournament) -> dict[str, str]:
        """``{key: name}``, in order."""
        return {key: str(row) for key, row in self.by_key(tournament).items()}

    def token(self, tournament) -> str:
        """Snapshot what the list's page shows and saves. By key, so that the seed shown before
        it is stored counts as the rows ``ensure`` then stores."""
        fields = (self.key, *self.edited)
        return snapshot_token(
            tournament, [[getattr(row, f) for f in fields] for row in self.rows(tournament)]
        )

    def clean_name(self, tournament, name, *, exclude=None) -> str:
        """``name`` as it may be stored; ``exclude`` is the row being renamed."""
        name = (name or "").strip()
        if not name:
            raise ListError(self.no_name)
        if len(name) > 60:
            raise ListError("The name is too long (60 characters at most).")
        others = (r for r in self.rows(tournament) if exclude is None or r.pk != exclude.pk)
        if any(str(row).casefold() == name.casefold() for row in others):
            raise ListError(self.taken.format(name))
        return name

    def place(self, row: M) -> None:
        """Give a new unsaved ``row`` a key of its own, made from its name, and the last place."""
        rows = self.by_key(row.tournament)
        limit = self.model._meta.get_field(self.key).max_length
        words = slugify(str(row)) or self.model._meta.verbose_name.split()[-1]
        base = words.replace("-", self.separator)
        key, n = base[:limit], 2
        while key in rows or key in self.reserved:
            suffix = f"{self.separator}{n}"
            key = base[: limit - len(suffix)] + suffix
            n += 1
        setattr(row, self.key, key)
        row.order = max(r.order for r in rows.values()) + 10
