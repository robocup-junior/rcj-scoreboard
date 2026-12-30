"""Saved texts (glossary, CONCEPT-6 c): a tournament's mail text for one purpose.

A purpose today is the hand-in reminder; later ones (welcome, newsletters)
join the same table. ``ensure_mail_texts`` creates the tournament's rows on first use, so every
tournament has an editable text per purpose and every send of that purpose opens the compose
editor prefilled with it. The text is a plain ``MailTemplate`` with ``purpose`` set, so the
template list and the compose picker show it like any other."""

from core.mail.models import MailTemplate
from core.mail.volunteer_defaults import VOLUNTEER_DEFAULTS  # noqa: F401

#: ``purpose -> (name, subject, html body)``. ``${deadline}`` is the earliest deadline (a
#: team's own extension counts) of the documents the team still has to hand in, in the zone it
#: was set in.
DEFAULTS = {
    MailTemplate.Purpose.HANDIN_REMINDER: (
        "Document reminder",
        "Reminder: hand in your documents - ${tournament_name}",
        "<p>Hi ${team_name},</p>"
        "<p>A reminder that your documents for <strong>${tournament_name}</strong> "
        "(${league_name}) are due by ${deadline}.</p>"
        '<p><a href="${portal_url}">Hand in your documents</a></p>',
    ),
}

#: The reviewer reminder (not a saved text: it is the editor's starting point, written by
#: "Remind reviewers"). ``${open_reviews}`` is that reviewer's own unfinished reviews.
REVIEWER_REMINDER = (
    "Reminder: your reviews - ${tournament_name}",
    "<p>Hi,</p>"
    "<p>You still have reviews to finish for <strong>${tournament_name}</strong>: "
    "${open_reviews}.</p>"
    "<p>Thank you!</p>",
)


def ensure_mail_texts(tournament) -> dict[str, MailTemplate]:
    """``{purpose: saved text}``, creating the rows the tournament does not have yet."""
    existing = {
        t.purpose: t for t in MailTemplate.objects.filter(tournament=tournament).exclude(purpose="")
    }
    for purpose, (name, subject, html) in DEFAULTS.items():
        if purpose not in existing:
            existing[purpose] = MailTemplate.objects.create(
                tournament=tournament, name=name, subject=subject, html_body=html, purpose=purpose
            )
    return {purpose: existing[purpose] for purpose in DEFAULTS}


def sample_team(tournament):
    """The team a preview is rendered for: the tournament's first soccer team, else any team."""
    from core.models import League, Team

    teams = Team.objects.filter(league__tournament=tournament).select_related("league")
    return (
        teams.filter(league__league_type=League.Type.SOCCER)
        .order_by("league__order", "name")
        .first()
        or teams.order_by("league__order", "name").first()
    )


def render_preview(tournament, subject, html_body, plain_body="", team=None) -> dict:
    """The subject, HTML and plain text as one team would receive them (``team``: the
    tournament's sample team; fixed example values when it has no teams yet). The portal link
    and the reviewer's open reviews are shown as placeholders."""
    from core.mail.views import _build_variables, html_to_text, render_template
    from core.richtext import sanitize_host_html

    team = team or sample_team(tournament)
    if team is not None:
        variables = _build_variables(team, tournament, texts=(subject, html_body, plain_body))
    else:
        variables = {
            "team_name": "Example team",
            "team_id": "0",
            "tournament_name": tournament.name,
            "league_name": "Example league",
            "deadline": "the date the organizers gave you",
        }
    variables["portal_url"] = "https://example.invalid/the-team's-portal"
    variables["open_reviews"] = "Poster (Alpha), Poster (Beta)"
    html = render_template(sanitize_host_html(html_body), variables, html=True)
    return {
        "team": team,
        "subject": render_template(subject, variables),
        "html": html,
        "plain": render_template(plain_body, variables) if plain_body else html_to_text(html),
    }
