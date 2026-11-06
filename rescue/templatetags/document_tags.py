"""Template helper for the team portal's document card (#402).

``League.rescue_document_config`` was a OneToOne reverse accessor; a league now has one
config per hand-in item, so templates ask for the Rescue ``document`` one explicitly."""

from django import template

from rescue.documents import document_config_for

register = template.Library()


@register.filter(name="document_config")
def document_config(league):
    """The league's Rescue ``document`` config, or None."""
    return document_config_for(league)


@register.filter(name="team_materials")
def team_materials(team, portal_token):
    """The soccer materials of the team's league that are on (required or optional), each
    with the team's hand-in state, for the portal home."""
    from django.urls import reverse
    from django.utils import timezone

    from rescue.documents import DocumentConfig, TeamDocument

    configs = list(
        DocumentConfig.objects.filter(league=team.league, enabled=True)
        .exclude(kind=DocumentConfig.Kind.DOCUMENT)
        .exclude(requirement=DocumentConfig.Requirement.OFF)
    )
    if not configs:
        return []
    documents = {
        d.config_id: d
        for d in TeamDocument.objects.filter(profile__team=team, config__in=configs).exclude(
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
                and config.late_policy == DocumentConfig.LatePolicy.CLOSED,
                "url": reverse(
                    "materials:team_material",
                    kwargs={
                        "slug": team.league.tournament.slug,
                        "team_pk": team.pk,
                        "token": portal_token,
                        "item": config.pk,
                    },
                ),
            }
        )
    return rows


@register.simple_tag(takes_context=True)
def review_url(context, page, league, **extra):
    """URL of a review page of the material the current request is about (Rescue's own names
    for its document, ``materials:review_*`` for a soccer material)."""
    from rescue.review import review_path

    match = getattr(context.get("request"), "resolver_match", None)
    item = extra.pop("item", None) or (match.kwargs.get("item") if match else None) or "document"
    return review_path(page, context["tournament"], league, item=item, **extra)


@register.simple_tag(name="deadline_label")
def deadline_label_tag(deadline, config, tournament):
    """A deadline with its zone (``Fri 7 Nov 23:59 AoE``); the page script adds the viewer's
    own reading when their zone differs."""
    from rescue.deadlines import deadline_html

    return deadline_html(deadline, bool(getattr(config, "deadline_aoe", False)), tournament)


@register.simple_tag(name="deadline_shortcuts")
def deadline_shortcuts_tag(tournament):
    """The deadline buttons (first day, two weeks before) of ``tournament``."""
    from soccer.materials import deadline_shortcuts

    return deadline_shortcuts(tournament)
