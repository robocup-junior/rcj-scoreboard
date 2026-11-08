"""The General / Blocks / Rubric tabs of the document and template editors."""

from django.urls import reverse


def _tabs(active, entries):
    return [
        {"key": key, "label": label, "url": url, "active": key == active}
        for key, label, url in entries
        if url
    ]


def editor_tab(requested, *, has_rubric, form=None, blocks_field="", rubric_errors=()):
    """The tab an editor opens on: the first one with an error after a failed save, else the one
    asked for with ``?tab=``."""
    if form is not None and form.errors:
        return "blocks" if set(form.errors) == {blocks_field} else "general"
    if rubric_errors:
        return "rubric"
    return (
        requested
        if requested in ("blocks", "rubric") and (has_rubric or requested != "rubric")
        else "general"
    )


def document_tabs(config, tournament, active):
    """General, Blocks and Rubric are panels of one page, switched in the browser
    (``editor_tabs.js``); a document for several leagues has no Rubric."""
    kwargs = {"slug": tournament.slug, "pk": config.pk}
    if config.league_id:
        kwargs["abbrev"] = config.league.abbrev
    url = reverse(
        "documents:settings" if config.league_id else "documents:settings_wide", kwargs=kwargs
    )
    return editor_tabs(url, active, has_rubric=bool(config.league_id))


def editor_tabs(url, active, *, has_rubric=True):
    return _tabs(
        active,
        [
            ("general", "General", url),
            ("blocks", "Blocks", url + "?tab=blocks"),
            ("rubric", "Rubric", url + "?tab=rubric" if has_rubric else None),
        ],
    )
