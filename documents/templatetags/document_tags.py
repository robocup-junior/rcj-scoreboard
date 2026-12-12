"""Template helpers for the Documents pages and the team portal's document cards."""

import json

from django import template

from documents.deadlines import deadline_html, deadline_shortcuts
from documents.review import inline_type
from documents.review_todo import review_path
from documents.scoring import allowed_scores, level_ranges

register = template.Library()


@register.simple_tag(name="deadline_label")
def deadline_label_tag(deadline, config, tournament):
    """A deadline with its zone (``Fri 7 Nov 23:59 AoE``); the page script adds the viewer's
    own reading when their zone differs."""
    return deadline_html(deadline, getattr(config, "deadline_zone", ""), tournament)


_QUESTION_TYPES = [
    ("input", "Written answer"),
    ("select", "Multiple choice"),
    ("scale", "Scale (numeric rating)"),
    ("picture", "Picture upload"),
    ("movie", "Video upload"),
    ("pdf", "PDF upload"),
    ("zip", "Archive (zip) upload"),
    ("file", "File upload (formats and size from the settings)"),
    ("url", "Link (http or https)"),
]


@register.simple_tag
def question_type_choices(can_import_teams):
    """The Type pick list of a question in the block builder; "choice" only where teams can be
    imported."""
    choice = [("choice", "Choice: pick one or several (can import teams)")]
    return [
        *_QUESTION_TYPES,
        *(choice if can_import_teams else []),
        ("explanationOnly", "Instructional text only (no answer)"),
    ]


@register.simple_tag(name="deadline_shortcuts")
def deadline_shortcuts_tag(tournament):
    """The deadline buttons (first day, three weeks before) of ``tournament``."""
    return deadline_shortcuts(tournament)


@register.simple_tag(takes_context=True)
def review_url(context, page, league, **extra):
    """URL of a review page (``team``, ``file``) of the document the current request is
    about (or ``pk=``)."""
    match = getattr(context.get("request"), "resolver_match", None)
    pk = extra.pop("pk", None) or match.kwargs["pk"]
    return review_path(page, context["tournament"], league, pk=pk, **extra)


@register.filter(name="levels_json")
def levels_json(question):
    """The rubric ranges of ``question`` as JSON for the review page script
    (``[{"first", "last", "description"}]``; ``[]`` for a plain scale)."""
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
    content_type = inline_type(file_name) or ""
    return "video" if content_type.startswith("video/") else "pdf" if content_type else ""
