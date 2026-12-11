"""The "Copy" row action of the site template libraries (documents Templates, inspection
Checklists, interview Templates, Rescue rule sets): a POST that makes a new library row from
an existing one and opens the copy's editor. Each library says which rows it has and how one is
copied (its own ``copy_in_library``); the name, the permission and the redirect are the same."""

from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect
from django.views import View

from core.shorturl import SiteAdminRequiredMixin


def library_copy_name(taken, name: str, max_length: int) -> str:
    """``Copy of <name>``, or ``Copy of <name> (2)``, ``(3)`` and so on: the first that is not in
    ``taken`` (any case), cut to fit ``max_length``."""
    taken = {t.lower() for t in taken}
    n = 1
    while True:
        suffix = "" if n == 1 else f" ({n})"
        candidate = f"Copy of {name}"[: max_length - len(suffix)].rstrip() + suffix
        if candidate.lower() not in taken:
            return candidate
        n += 1


class LibraryCopyView(SiteAdminRequiredMixin, View):
    """Copy one row of a site library. A subclass sets ``edit_route`` (the library's editor, taking
    ``pk``) and implements ``rows`` (the library's live rows) and ``copy`` (one row -> its copy)."""

    http_method_names = ["post", "options"]
    edit_route = ""

    def rows(self):
        raise NotImplementedError

    def copy(self, row):
        raise NotImplementedError

    def post(self, request, *args, **kwargs):
        row = get_object_or_404(self.rows(), pk=kwargs["pk"])
        copy = self.copy(row)
        messages.success(request, f"Copied {row.name} as {copy.name}.")
        return redirect(self.edit_route, pk=copy.pk)
