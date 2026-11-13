"""The General / Blocks / Rubric tabs of the document and template editors."""

from django.urls import reverse

from core.ui import tab_list

#: The frame of the editor page: a tournament's, or (outside one) the site's.
TOURNAMENT_BASE = "tournament/_base_tournament.html"
SITE_BASE = "documents/_site_frame.html"


def editor_tab(requested, *, form=None, blocks_field="", rubric_errors=()):
    """The tab an editor opens on: the first one with an error after a failed save, else the one
    asked for with ``?tab=``."""
    if form is not None and form.errors:
        return "blocks" if set(form.errors) == {blocks_field} else "general"
    if rubric_errors:
        return "rubric"
    return requested if requested in ("blocks", "rubric") else "general"


def settings_path(tournament, config):
    """The settings page of ``config``."""
    return reverse(
        "documents:settings",
        kwargs={"slug": tournament.slug, "abbrev": config.league.abbrev, "pk": config.pk},
    )


def document_tabs(config, tournament, active):
    """General, Blocks and Rubric are panels of one page, switched in the browser
    (``editor_tabs.js``)."""
    return editor_tabs(settings_path(tournament, config), active)


def editor_tabs(url, active):
    return tab_list(
        active,
        [
            ("general", "General", url),
            ("blocks", "Blocks", url + "?tab=blocks"),
            ("rubric", "Rubric", url + "?tab=rubric"),
        ],
    )
