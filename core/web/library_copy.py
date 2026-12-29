"""The "Copy" row action of the site template libraries (documents Templates, inspection
Checklists, interview Templates, Rescue rule sets): a POST that makes a new library row from
an existing one and opens the copy's editor. Each library says which rows it has and how one is
copied (its own ``copy_in_library``); the name, the permission and the redirect are the same.

It also words what a stage's "Update from the site library" will do (:func:`update_plan_text`),
for the stage's tiles and its element types."""

from copy import deepcopy

from django.contrib import messages
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, ngettext, ngettext_lazy
from django.views import View

from core.ids import parse_pk
from core.mixins import SiteAdminRequiredMixin
from core.web.saved_filters import (
    FilterSpec,
    clean_text,
    filter_bar_context,
    multi_cleaner,
    resolve_filters,
)


def free_name(taken, name: str, max_length: int, *, copy_suffix: bool = False) -> str:
    """First unused name (case-insensitive) within ``max_length``.

    With ``copy_suffix=False``: ``<name>``, ``<name> (2)``, ``<name> (3)``, ...
    With ``copy_suffix=True``: ``<name> (copy)``, ``<name> (copy 2)``, ...
    """
    used = {t.lower() for t in taken}
    base = name[:max_length]
    if not copy_suffix and base.lower() not in used:
        return base
    n = 1 if copy_suffix else 2
    while True:
        suffix = (
            " (copy)"
            if (copy_suffix and n == 1)
            else (f" (copy {n})" if copy_suffix else f" ({n})")
        )
        candidate = name[: max_length - len(suffix)].rstrip() + suffix
        if candidate.lower() not in used:
            return candidate
        n += 1


def unlink_and_delete(row) -> int:
    """Clear ``source`` links on tournament copies of a site library row (individually for audit), then delete it."""
    with transaction.atomic():
        copies = list(row.copies.all())
        for copy in copies:
            copy.source = None
            copy.save(update_fields=["source", "updated_at"])
        row.delete()
    return len(copies)


class TemplateLibrary:
    """Shared copy/sync operations for uid-tracked site/tournament template models."""

    def __init__(self, model, fields: tuple[str, ...]):
        self.model = model
        self.fields = fields

    def _take_from(self, target, source) -> None:
        for field in self.fields:
            setattr(target, field, deepcopy(getattr(source, field)))

    @transaction.atomic
    def copy_to_tournament(self, tournament, site_rows) -> list:
        done = set(
            self.model.objects.filter(tournament=tournament, source__isnull=False).values_list(
                "source_id", flat=True
            )
        )
        copies = []
        for site in site_rows:
            if site.pk in done:
                continue
            copy = self.model(tournament=tournament, source=site, uid=site.uid)
            self._take_from(copy, site)
            copy.save()
            copies.append(copy)
        return copies

    @transaction.atomic
    def copy_in_library(self, site):
        taken = self.model.objects.filter(tournament__isnull=True).values_list("name", flat=True)
        copy = self.model()
        self._take_from(copy, site)
        copy.name = library_copy_name(
            taken, site.name, self.model._meta.get_field("name").max_length
        )
        copy.save()
        return copy

    @transaction.atomic
    def update_from_library(self, copy) -> None:
        self._take_from(copy, copy.source)
        copy.save()


#: The words of ``update_plan_text`` by its noun: the new rows, and when nothing differs.
_PLAN_WORDS = {
    "tile": (
        ngettext_lazy("%(count)s new tile", "%(count)s new tiles", "count"),
        gettext_lazy("The tiles here match the site library for %(filter)s."),
    ),
    "type": (
        ngettext_lazy("%(count)s new type", "%(count)s new types", "count"),
        gettext_lazy("The types here match the site library for %(filter)s."),
    ),
}


def update_plan_text(add, refresh, kept, noun: str, filter_text: str) -> str:
    """What "Update from the site library" will do, said before it does it: ``add`` library rows the
    stage lacks, ``refresh`` copies that take a newer version, ``kept`` copies changed here that
    keep their edits (each a list; ``kept`` of rows with a ``name``); ``noun`` is "tile" or "type"."""
    new, same = _PLAN_WORDS[noun]
    parts = []
    if add:
        parts.append(new % {"count": len(add)})
    if refresh:
        newer = ngettext("%(count)s newer version", "%(count)s newer versions", len(refresh))
        parts.append(newer % {"count": len(refresh)})
    if len(parts) == 2:
        parts = [_("%(words)s and %(last)s") % {"words": parts[0], "last": parts[1]}]
    texts = [
        _("The site library has %(what)s for %(filter)s.") % {"what": what, "filter": filter_text}
        for what in parts
    ]
    if kept:
        edited = ngettext(
            "%(names)s was changed here and keeps the edits.",
            "%(names)s were changed here and keep the edits.",
            len(kept),
        )
        texts.append(edited % {"names": ", ".join(r.name for r in kept)})
    return " ".join(texts) or same % {"filter": filter_text}


def library_copy_name(taken, name: str, max_length: int) -> str:
    """``Copy of <name>``, or ``Copy of <name> (2)``, ``(3)`` and so on: the first that is not in
    ``taken`` (any case), cut to fit ``max_length``."""
    taken = {t.lower() for t in taken}
    n = 1
    while True:
        suffix = "" if n == 1 else f" ({n})"
        copy = f"Copy of {name}"  # not translated: a stored name
        candidate = copy[: max_length - len(suffix)].rstrip() + suffix
        if candidate.lower() not in taken:
            return candidate
        n += 1


class LibraryCopyView(SiteAdminRequiredMixin, View):
    """Copy one row of a site library. A subclass or ``as_view(...)`` sets ``edit_route`` (the
    library's editor, taking ``pk``) and either overrides ``rows``/``copy`` or sets
    ``rows_fn``/``copy_fn``."""

    http_method_names = ["post", "options"]
    edit_route = ""
    rows_fn = None
    copy_fn = None

    def rows(self):
        return self.rows_fn()

    def copy(self, row):
        return self.copy_fn(row)

    def post(self, request, *args, **kwargs):
        row = get_object_or_404(self.rows(), pk=kwargs["pk"])
        copy = self.copy(row)
        copied = _("Copied %(name)s as %(copy)s.") % {"name": row.name, "copy": copy.name}
        messages.success(request, copied)
        return redirect(self.edit_route, pk=copy.pk)


class LibraryDeleteView(SiteAdminRequiredMixin, View):
    """Delete one row of a site library and return to ``list_route``."""

    http_method_names = ["post", "options"]
    rows_fn = None
    list_route = ""

    def rows(self):
        return self.rows_fn()

    def post(self, request, *args, **kwargs):
        row = get_object_or_404(self.rows(), pk=kwargs["pk"])
        row.delete()
        messages.success(request, _("Deleted %(name)s.") % {"name": row.name})
        return redirect(self.list_route)


class SiteLibraryListMixin(SiteAdminRequiredMixin):
    """Shared saved-filter bar (name search + one category filter) for site library lists."""

    list_key = ""
    noun = "template"
    category_param = ""
    category_label = ""
    category_field = ""
    category_multi = False

    def category_choices(self) -> dict[str, str]:
        raise NotImplementedError

    def site_rows(self):
        raise NotImplementedError

    def filter_category(self, qs, value):
        if self.category_multi:
            return qs.filter(**{f"{self.category_field}__in": value})
        return qs.filter(**{self.category_field: value})

    def resolve_site_list(self):
        choices = self.category_choices()
        cleaner = (
            multi_cleaner(choices)
            if self.category_multi
            else (lambda raw: raw if raw in choices else None)
        )
        spec = FilterSpec(
            key=self.list_key,
            fields={"q": clean_text, self.category_param: cleaner},
            multi=frozenset({self.category_param}) if self.category_multi else frozenset(),
        )
        state = resolve_filters(self.request, None, spec)
        everything = self.site_rows()
        shown = everything
        if "q" in state.values:
            shown = shown.filter(name__icontains=state.values["q"])
        if self.category_param in state.values:
            shown = self.filter_category(shown, state.values[self.category_param])
        return everything, shown, spec, state

    def site_bar_context(self, spec, state, *, shown: int, total: int) -> dict:
        return filter_bar_context(
            spec,
            state,
            shown=shown,
            total=total,
            noun=self.noun,
            choices=((self.category_param, self.category_label, self.category_choices()),),
        )


def library_entries(
    library_qs,
    tournament_copies,
    *,
    item_key: str,
    original_url_fn,
    copy_url_fn=None,
) -> list[dict]:
    """Match site library rows against a tournament's copies for a "Library" card."""
    copies = {row.source_id: row for row in tournament_copies if row.source_id}
    out = []
    for row in library_qs:
        copy = copies.get(row.pk)
        entry = {
            item_key: row,
            "copy": copy,
            "original_url": original_url_fn(row),
        }
        if copy_url_fn is not None:
            entry["copy_url"] = copy_url_fn(copy) if copy else ""
        out.append(entry)
    return out


#: What ``copy_library_item`` says of a row that is gone, by its noun.
_NOT_IN_LIBRARY = {
    "checklist": gettext_lazy("That checklist is not in the library."),
    "template": gettext_lazy("That template is not in the library."),
}


def copy_library_item(
    request, *, library_qs, pk_param: str, noun: str, copy_fn, already_copied=None
) -> None:
    """Handle a tournament "Copy from site library" POST and flash the outcome.

    ``copy_fn(row)`` performs the copy and may return a falsy value (or ``already_copied(row)``
    may return True) to indicate the item was already copied to this tournament.
    """
    pk = parse_pk(request.POST.get(pk_param))
    row = library_qs.filter(pk=pk).first() if pk is not None else None
    if row is None:
        messages.error(request, _NOT_IN_LIBRARY[noun])
        return
    name = {"name": row.name}
    if already_copied is not None and already_copied(row):
        messages.info(request, _("%(name)s is already copied to this tournament.") % name)
        return
    copied = copy_fn(row)
    if already_copied is None and copied is not None and not copied:
        messages.info(request, _("%(name)s is already copied to this tournament.") % name)
        return
    messages.success(request, _("Copied %(name)s to this tournament.") % name)


def choose_audience(posted: str, offered: list[tuple[str, str]]) -> str:
    """Pick a valid audience from ``offered`` choices, defaulting to the first choice."""
    valid = {value for value, _label in offered}
    return posted if posted in valid else (offered[0][0] if offered else "")
