"""What the pages of the site libraries (``core.library``) share: the "Copy" and "Delete" row
actions, and the rows a tournament copies from one."""

from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect
from django.views import View

from core.ids import parse_pk
from core.library import Library
from core.mixins import SiteAdminRequiredMixin


def posted_row(request, param: str, rows):
    """The one of ``rows`` whose id was posted as ``param``, or None."""
    pk = parse_pk(request.POST.get(param))
    return rows.filter(pk=pk).first() if pk else None


def library_card(site_rows, own_rows, columns: dict, *, copy_url, original_url) -> dict:
    """The "Library" card of a tournament's list (``library/_source_card.html``): ``site_rows`` to
    copy, with the copy ``own_rows`` holds of each. ``columns``: a heading and what it shows of a
    row; ``copy_url`` gives a copy's editor ("" for no link), ``original_url`` the original's."""
    copies = {row.source_id: row for row in own_rows if row.source_id}
    return {
        "columns": list(columns),
        "rows": [
            {
                "row": site,
                "cells": [show(site) for show in columns.values()],
                "copied": site.pk in copies,
                "copy_url": copy_url(copies[site.pk]) if site.pk in copies else "",
                "original_url": original_url(site),
            }
            for site in site_rows
        ],
    }


def copy_to_tournament(request, library: Library, site, tournament, noun: str) -> None:
    """The "Copy to tournament" action: copy the library row ``site`` (None: the posted one is not
    offered here) once, and say what happened."""
    if site is None:
        messages.error(request, f"That {noun} is not in the library.")
    elif library.copy_once(site, tournament) is None:
        messages.info(request, f"{site.name} is already copied to this tournament.")
    else:
        messages.success(request, f"Copied {site.name} to this tournament.")


class LibraryCopyView(SiteAdminRequiredMixin, View):
    """Copy one library row and open the copy's editor (``edit_route``, taking ``pk``)."""

    http_method_names = ["post", "options"]
    library: Library
    edit_route = ""

    def post(self, request, *args, **kwargs):
        row = get_object_or_404(self.library.rows(), pk=kwargs["pk"])
        copy = self.library.duplicate(row)
        messages.success(request, f"Copied {row.name} as {copy.name}.")
        return redirect(self.edit_route, pk=copy.pk)


class LibraryRowDeleteView(SiteAdminRequiredMixin, View):
    """Delete one library row and show the list (``list_route``) again. Copies made of it stay."""

    http_method_names = ["post", "options"]
    library: Library
    list_route = ""

    def post(self, request, *args, **kwargs):
        row = get_object_or_404(self.library.rows(), pk=kwargs["pk"])
        self.library.delete(row)
        messages.success(request, f"Deleted {row.name}.")
        return redirect(self.list_route)
