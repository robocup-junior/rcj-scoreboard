"""The site libraries: rows a site admin keeps for every tournament, and the copies made of them.

A library is one model whose rows without an owner (a tournament, or a stage) are the site
library. A copy is a starting point: it takes the library row's content once and remembers the row
as its ``source``. Editing either side never touches the other; :meth:`Library.update` is the way
back. Deleting a library row leaves the copies as they are, without a source.

Each app declares its library as a subclass and one instance, ``LIBRARY``.
"""

from copy import deepcopy

from django.db import transaction
from django.db.models import Model

from core.names import copied, free_name_in


class Library:
    model: type[Model]
    #: The columns a copy takes. With "name" among them a copy always has its row's name, even when
    #: the owner has another row called that; without, it gets a free name and keeps it.
    fields: tuple[str, ...]
    #: Columns only a copy with a source takes, when it is made.
    identity: tuple[str, ...] = ()
    #: The foreign key that is empty on a library row.
    owner = "tournament"
    #: What a row that was not deleted has.
    live: dict = {}
    #: The columns a bundled entry finds its library row by.
    bundled_key: tuple[str, ...] = ("name",)

    def rows(self, owner=None):
        """The rows of ``owner``; without one, the site library."""
        return self.model.objects.filter(**{self.owner: owner}, **self.live)

    def beside(self, row, owner):
        """The rows of ``owner`` that a copy of ``row`` may not share its name with."""
        return self.rows(owner)

    def fill(self, copy, row, **own):
        """Give ``copy`` the content of ``row``, with ``own`` in place of the row's columns."""
        for field in self.fields:
            setattr(copy, field, deepcopy(getattr(row, field)))
        for field, value in own.items():
            setattr(copy, field, value)
        return copy

    def take(self, copy, row, **own):
        """:meth:`fill` ``copy`` and save it."""
        self.fill(copy, row, **own).save()

    def name_for(self, row, owner) -> str:
        """What a copy of ``row`` is called for ``owner``."""
        if "name" in self.fields:
            return row.name
        return free_name_in(self.beside(row, owner), row.name, copied)

    @transaction.atomic
    def copy(self, row, owner, **own):
        """A new copy of ``row`` for ``owner``, with ``own`` in place of the row's columns (a
        ``name`` the caller made sure is free). Its ``source`` is the library row: ``row``, or the
        one ``row`` came from."""
        in_library = getattr(row, self.owner) is None
        source = own.pop("source", row if in_library else row.source)
        copy = self.model(**{self.owner: owner}, source=source)
        if source is not None:
            for field in self.identity:
                setattr(copy, field, getattr(row, field))
        self.take(copy, row, **{"name": own.pop("name", "") or self.name_for(row, owner), **own})
        return copy

    def copy_once(self, row, owner):
        """:meth:`copy`, or None when ``owner`` has a copy of the library row ``row`` already."""
        if self.rows(owner).filter(source=row).exists():
            return None
        return self.copy(row, owner)

    def duplicate(self, row, **own):
        """A new row "Copy of <name>" beside ``row``, with its content (``own`` in place of its
        columns) and no source."""
        owner = getattr(row, self.owner)
        name = free_name_in(self.beside(row, owner), f"Copy of {row.name}")
        return self.copy(row, owner, name=name, source=None, **own)

    @transaction.atomic
    def update(self, copy, **own):
        """Replace the content of ``copy`` with its library row's current one, with ``own`` in place of
        its columns; nothing is merged."""
        if copy.source is None:
            raise ValueError(f"{copy.name} was not copied from the library.")
        self.take(copy, copy.source, **own)

    @transaction.atomic
    def delete(self, row) -> int:
        """Delete a library row; returns how many copies lose their source. Each is saved, not left
        to the delete: that would not move ``updated_at``, which an open editor's conflict check
        compares."""
        copies = list(row.copies.all())
        columns = {field.name for field in self.model._meta.fields} & {"source", "updated_at"}
        for copy in copies:
            copy.source = None
            copy.save(update_fields=columns)
        row.delete()
        return len(copies)

    def bundled(self) -> list[dict]:
        """The rows that ship with the app: each the columns ``bundled_key`` and ``fields``."""
        return []

    def check(self, entry: dict) -> None:
        """Raise ``ValueError`` when the bundled ``entry`` cannot be used."""

    @transaction.atomic
    def load_bundled(self, only="") -> int:
        """Add the bundled rows the library lacks and restore those that differ (``only``: just the
        one of that name). Returns how many rows were written. Copies are never touched."""
        written = 0
        for entry in self.bundled():
            if only and entry["name"] != only:
                continue
            self.check(entry)
            key = {field: entry[field] for field in self.bundled_key}
            row = self.rows().filter(**key).first() or self.model(**key)
            if row.pk and all(getattr(row, field) == entry[field] for field in self.fields):
                continue
            for field in self.fields:
                setattr(row, field, entry[field])
            row.save()
            written += 1
        return written
