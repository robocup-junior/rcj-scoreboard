"""Template helpers for the Documents pages and the team portal's document cards."""

from django import template

register = template.Library()


@register.filter(name="team_documents")
def team_documents(team):
    """The documents of the team's league that are on (required or optional), each with the
    team's hand-in state, for the portal home."""
    from django.urls import reverse
    from django.utils import timezone

    from documents.models import Document, Submission, items_for_team

    configs = list(items_for_team(team, on=True))
    if not configs:
        return []
    documents = {
        d.document_id: d
        for d in Submission.objects.filter(team=team, document__in=configs).exclude(
            submitted_at=None
        )
    }
    now = timezone.now()
    rows = []
    for config in configs:
        document = documents.get(config.pk)
        deadline = (document.deadline if document else None) or config.default_deadline
        state = ("late" if document.late else "submitted") if document else "missing"
        rows.append(
            {
                "config": config,
                "document": document,
                "state": state,
                "deadline": deadline,
                "overdue": bool(deadline) and deadline < now,
                "closed": bool(deadline)
                and deadline < now
                and config.late_policy == Document.LatePolicy.CLOSED,
                "url": reverse(
                    "portal:document",
                    kwargs={
                        "slug": team.league.tournament.slug,
                        "team_pk": team.pk,
                        "pk": config.pk,
                    },
                ),
            }
        )
    return rows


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
    """URL of a review page (``queue``, ``team``, ``file``) of the document the current request is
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
