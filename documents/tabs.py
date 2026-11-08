"""The General / Blocks / Rubric tabs of the document and template editors."""

from django.urls import reverse


def _tabs(active, entries):
    return [
        {"key": key, "label": label, "url": url, "active": key == active}
        for key, label, url in entries
        if url
    ]


def document_tabs(config, tournament, active):
    """General and Blocks are one page (``?tab=blocks``); Rubric is the league's review config
    page, which a document for several leagues does not have."""
    kwargs = {"slug": tournament.slug, "pk": config.pk}
    if config.league_id:
        kwargs["abbrev"] = config.league.abbrev
    general = reverse(
        "documents:settings" if config.league_id else "documents:settings_wide", kwargs=kwargs
    )
    rubric = None
    if config.league_id:
        from documents.review import review_path

        rubric = review_path("config", tournament, config.league, item=config.pk)
    return _tabs(
        active,
        [
            ("general", "General", general),
            ("blocks", "Blocks", general + "?tab=blocks"),
            ("rubric", "Rubric", rubric),
        ],
    )


def type_tabs(edit_url, rubric_url, active):
    return _tabs(
        active,
        [
            ("general", "General", edit_url),
            ("blocks", "Blocks", edit_url + "?tab=blocks"),
            ("rubric", "Rubric", rubric_url),
        ],
    )
