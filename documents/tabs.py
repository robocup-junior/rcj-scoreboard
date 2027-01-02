"""The General / Blocks / Rubric tabs of the document and template editors."""

from django.db import transaction
from django.urls import reverse
from django.utils.translation import gettext as _

from core.web.nav import safe_next_url
from core.web.ui import tab_list
from documents.blocks import builder_seed
from documents.rubric import PostedRubric

#: The frame of the editor page: a tournament's, or (outside one) the site's.
TOURNAMENT_BASE = "tournament/_base_tournament.html"
SITE_BASE = "documents/_site_frame.html"


def editor_tab(requested, *, form=None, rubric_errors=()):
    """The tab an editor opens on: the first one with an error after a failed save, else the one
    asked for with ``?tab=``."""
    if form is not None and form.errors:
        return "blocks" if set(form.errors) == {"blocks_json"} else "general"
    if rubric_errors:
        return "rubric"
    return requested if requested in ("blocks", "rubric") else "general"


def settings_path(tournament, config):
    """The settings page of ``config``."""
    return reverse(
        "documents:settings",
        kwargs={"slug": tournament.slug, "abbrev": config.league.abbrev, "pk": config.pk},
    )


def editor_tabs(url, active):
    """General, Blocks and Rubric are panels of one page, switched in the browser
    (``editor_tabs.js``). ``url`` may carry a query (the unsaved Add document editor)."""
    sep = "&" if "?" in url else "?"
    return tab_list(
        active,
        [
            ("general", _("General"), url),
            ("blocks", _("Blocks"), f"{url}{sep}tab=blocks"),
            ("rubric", _("Rubric"), f"{url}{sep}tab=rubric"),
        ],
    )


def editor_context(
    request,
    *,
    form,
    rubric,
    saved_blocks,
    rubric_seed,
    points,
    name,
    heading,
    tabs_url,
    tabs_label,
    cancel_url,
    **extra,
):
    """What the editor page of a document or a template shows: the form, the block builder, the
    rubric tab and the tab bar. ``rubric``: the posted rubric after a failed save, else None;
    ``rubric_seed``: the saved rubric tree; ``points``: its "N points" line. ``extra`` is what
    only one editor adds."""
    rubric = rubric or PostedRubric({})
    builder_blocks, raw_blocks_json = builder_seed(saved_blocks, form)
    tab = editor_tab(request.GET.get("tab"), form=form, rubric_errors=rubric.errors)
    return {
        "editor_name": name,
        "heading": heading,
        "next_url": safe_next_url(request),
        "cancel_url": cancel_url,
        "tab": tab,
        "editor_tabs": editor_tabs(tabs_url, tab),
        "tabs_label": tabs_label,
        "form": form,
        "builder_blocks": builder_blocks,
        "raw_blocks_json": raw_blocks_json,
        **rubric.context(rubric_seed, points),
        **extra,
    }


def save_editor(form, rubric, store_rubric, *, after_form=None) -> bool:
    """One save for the whole editor: the settings form, the blocks and the rubric together, or
    nothing. ``store_rubric(saved, payload)`` writes the rubric when the page posted one;
    ``after_form(saved)`` runs between. False (nothing saved) while the form or the rubric has
    errors. The form is checked in the same transaction as the write, so its stale check holds
    the row lock (the site editors have no tournament lock around them)."""
    with transaction.atomic():
        if not form.is_valid() or rubric.errors:
            return False
        saved = form.save()
        if after_form is not None:
            after_form(saved)
        if rubric.present:
            store_rubric(saved, rubric.payload)
    return True
