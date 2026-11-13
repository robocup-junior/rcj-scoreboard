"""Template helpers for the Documents pages and the team portal's document cards."""

from django import template

register = template.Library()


@register.simple_tag(name="deadline_label")
def deadline_label_tag(deadline, config, tournament):
    """A deadline with its zone (``Fri 7 Nov 23:59 AoE``); the page script adds the viewer's
    own reading when their zone differs."""
    from documents.deadlines import deadline_html

    return deadline_html(deadline, getattr(config, "deadline_zone", ""), tournament)


@register.simple_tag(name="deadline_shortcuts")
def deadline_shortcuts_tag(tournament):
    """The deadline buttons (first day, two weeks before) of ``tournament``."""
    from documents.deadlines import deadline_shortcuts

    return deadline_shortcuts(tournament)


@register.simple_tag(takes_context=True)
def review_url(context, page, league, **extra):
    """URL of a review page (``team``, ``file``) of the document the current request is
    about (or ``pk=``)."""
    from documents.review import review_path

    match = getattr(context.get("request"), "resolver_match", None)
    pk = extra.pop("pk", None) or match.kwargs["pk"]
    return review_path(page, context["tournament"], league, pk=pk, **extra)


@register.simple_tag(takes_context=True)
def reviewers_url(context, pk=None):
    """URL of the Reviewers tab narrowed to the document the current request is about (or
    ``pk=``)."""
    from documents.reviewers import reviewers_path

    match = getattr(context.get("request"), "resolver_match", None)
    return reviewers_path(context["tournament"], document=pk or match.kwargs["pk"])


@register.filter(name="levels_json")
def levels_json(question):
    """The rubric ranges of ``question`` as JSON for the review page script
    (``[{"first", "last", "description"}]``; ``[]`` for a plain scale)."""
    import json

    from documents.scoring import level_ranges

    return json.dumps(
        [
            {"first": first, "last": last, "description": level.get("description", "")}
            for first, last, level in level_ranges(question.levels)
        ]
    )


@register.filter(name="score_groups")
def score_groups(question):
    """The numbers a reviewer can click for ``question``, low to high, grouped by the rubric
    level range they fall in (``documents.scoring.level_ranges``); a plain scale is one group
    with no label. ``[{"label", "description", "first", "last", "numbers"}]``."""
    from documents.scoring import allowed_scores, level_ranges

    ranges = level_ranges(question.levels)
    if not ranges:
        numbers = allowed_scores(question)
        return [
            {
                "label": "",
                "description": "",
                "first": numbers[0],
                "last": numbers[-1],
                "numbers": numbers,
            }
        ]
    return [
        {
            "label": level.get("label", ""),
            "description": level.get("description", ""),
            "first": first,
            "last": last,
            "numbers": list(range(first, last + 1)),
        }
        for first, last, level in ranges
    ]


@register.filter(name="comment_of")
def comment_of(comments, key):
    """The review's comment on rubric block ``key`` (or ``"overall"``), "" if none."""
    return (comments or {}).get(str(key), "")


@register.filter(name="inline_kind")
def inline_kind(file_name):
    """How the review page shows a file: ``"pdf"``, ``"video"`` or ``""`` (download only)."""
    from documents.review import inline_type

    content_type = inline_type(file_name) or ""
    return "video" if content_type.startswith("video/") else "pdf" if content_type else ""
