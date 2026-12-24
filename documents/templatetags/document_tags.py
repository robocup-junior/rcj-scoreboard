"""Template helpers for the Documents pages and the team portal's document cards."""

import json
from importlib import import_module

from django import template
from django.template.defaultfilters import filesizeformat
from django.utils.translation import get_language, to_locale

from documents.deadlines import deadline_html, deadline_shortcuts
from documents.file_serving import file_kind as _file_kind
from documents.review_todo import review_path
from documents.scoring import allowed_scores, level_ranges

register = template.Library()


@register.filter
def file_size(size):
    """``filesizeformat`` with the decimal separator of the page's language ("1,5 MB"). Our own
    ``formats`` keep the English one, because numbers in forms and scripts rely on it."""
    language = to_locale((get_language() or "en").split("-")[0])
    separator = import_module(f"django.conf.locale.{language}.formats").DECIMAL_SEPARATOR
    return filesizeformat(size).replace(".", separator)


@register.simple_tag(name="deadline_label")
def deadline_label_tag(deadline, config, tournament):
    """A deadline with its zone (``Fri 7 Nov 23:59 AoE``); the page script adds the viewer's
    own reading when their zone differs."""
    return deadline_html(deadline, getattr(config, "deadline_zone", ""), tournament)


_QUESTION_TYPES = [
    ("input", "Written answer"),
    ("choice", "Choice (pick one or several)"),
    ("scale", "Scale (numeric rating)"),
    ("file", "File upload"),
    ("url", "Link (http or https)"),
    ("explanationOnly", "Instructional text only (no answer)"),
]


@register.simple_tag
def question_type_choices():
    """The Type pick list of a question in the block builder: every question type."""
    return _QUESTION_TYPES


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


register.filter("file_kind", _file_kind)
