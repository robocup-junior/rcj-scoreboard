"""Message templates and saved texts (glossary): a tournament's mail text for one purpose.

``ensure_texts`` creates a tournament's saved texts on first use, so every one has an editable text
per purpose. A saved text is a ``MailTemplate`` with ``purpose`` set, so the template list and the
compose picker show it like any other."""

from django.db.models import Q

from core.concurrency import snapshot_token
from core.mail.models import MailTemplate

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

#: The volunteer application texts: ``purpose -> (name, subject, html body)``. The placeholders
#: name the applicant (``first_name``, ``last_name``); ``league_name`` is the league of the role
#: they were given, empty when none; ``role_names`` lists the roles the mail is about;
#: ``my_page_url`` is the address of the reader's own page in the tournament (the volunteer page,
#: the tournament dashboard in a mail about a role and in the approval digest, or "Your data" in
#: a mail about the privacy notice); ``waiting`` (the approval digest) says how many applications
#: wait for the reader and how long the oldest has; ``nights`` (accommodation confirmed) counts
#: and names the nights of the bed, such as ``3 nights: Thu 8 - Sat 10 Apr and Sun 11 - Mon 12
#: Apr``. Mail to approvers greets nobody by name, and the digest names no applicant.
VOLUNTEER_DEFAULTS = {
    MailTemplate.Purpose.APPLICATION_RECEIVED: (
        "Application received",
        "We received your volunteer application - ${tournament_name}",
        "<p>Hi ${first_name},</p>"
        "<p>Thank you for applying to volunteer at <strong>${tournament_name}</strong>. "
        "We will let you know when it is decided.</p>",
    ),
    MailTemplate.Purpose.APPROVAL_WAITING: (
        "Waiting for the other side",
        "A volunteer application waits for your confirmation - ${tournament_name}",
        "<p>Hi,</p>"
        "<p>${first_name} ${last_name} was approved to volunteer at "
        "<strong>${tournament_name}</strong>. A volunteer of the other side has to confirm it "
        "before it stands.</p>",
    ),
    MailTemplate.Purpose.ACCEPTED: (
        "Accepted",
        "You are a volunteer at ${tournament_name}",
        "<p>Hi ${first_name},</p>"
        "<p>Your application to volunteer at <strong>${tournament_name}</strong> was approved.</p>"
        "<p>Your volunteer page, where you see and change what you sent: ${my_page_url}</p>",
    ),
    MailTemplate.Purpose.ROLE_ASSIGNED: (
        "Role assigned",
        "You have a role at ${tournament_name}",
        "<p>Hi ${first_name},</p>"
        "<p>You were given a role at <strong>${tournament_name}</strong>: ${role_names}.</p>"
        "<p>Sign in with this e-mail address and open ${my_page_url}</p>",
    ),
    MailTemplate.Purpose.REJECTED: (
        "Declined",
        "Your volunteer application - ${tournament_name}",
        "<p>Hi ${first_name},</p>"
        "<p>Thank you for applying to volunteer at <strong>${tournament_name}</strong>. "
        "We cannot take you on this time.</p>",
    ),
    MailTemplate.Purpose.PENDING_APPROVALS: (
        "Pending approvals",
        "Applications waiting for your decision - ${tournament_name}",
        "<p>Hi,</p>"
        "<p>${waiting}</p>"
        "<p>You decide on the dashboard of <strong>${tournament_name}</strong>: "
        '<a href="${my_page_url}">${my_page_url}</a></p>',
    ),
    MailTemplate.Purpose.NEW_COMMENT: (
        "New comment",
        "New comment on an application - ${tournament_name}",
        "<p>Hi,</p>"
        "<p>A new comment was added to the application from ${first_name} ${last_name} in "
        "<strong>${tournament_name}</strong>.</p>",
    ),
    MailTemplate.Purpose.DRAFT_REMINDER: (
        "Draft reminder",
        "Finish your volunteer application - ${tournament_name}",
        "<p>Hi ${first_name},</p>"
        "<p>You started an application to volunteer at <strong>${tournament_name}</strong> "
        "but have not sent it yet.</p>",
    ),
    MailTemplate.Purpose.NOTICE_CHANGED: (
        "Privacy notice changed",
        "The privacy notice of ${tournament_name} changed",
        "<p>Hi ${first_name},</p>"
        "<p>The privacy notice of <strong>${tournament_name}</strong> changed since you "
        'confirmed it. Read the new text and confirm it on your page "Your data": '
        "${my_page_url}</p>",
    ),
    MailTemplate.Purpose.CVENT_REGISTERED: (
        "Registered in Cvent",
        "You are registered for RoboCup - ${tournament_name}",
        "<p>Hi ${first_name},</p>"
        "<p>You are registered in Cvent, the RoboCup registration system, as a volunteer of "
        "<strong>${tournament_name}</strong>.</p>"
        "<p>Your volunteer page: ${my_page_url}</p>",
    ),
    MailTemplate.Purpose.ACCOMMODATION_CONFIRMED: (
        "Accommodation confirmed",
        "Your bed is confirmed - ${tournament_name}",
        "<p>Hi ${first_name},</p>"
        "<p>Your bed at <strong>${tournament_name}</strong> is confirmed for ${nights}.</p>"
        "<p>Any note from the organizers is on your accommodation page: ${my_page_url}</p>",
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


def ensure_texts(tournament, defaults) -> dict[str, MailTemplate]:
    """``{purpose: saved text}`` for the purposes of ``defaults`` (``DEFAULTS`` or
    ``VOLUNTEER_DEFAULTS``), creating the rows the tournament does not have yet. An archived
    tournament is read-only: there a missing text is the default, unsaved."""
    texts = {
        t.purpose: t
        for t in MailTemplate.objects.filter(tournament=tournament, purpose__in=defaults)
    }
    for purpose, (name, subject, html) in defaults.items():
        if purpose in texts:
            continue
        values = {"name": name, "subject": subject, "html_body": html}
        if tournament.is_archived:
            texts[purpose] = MailTemplate(tournament=tournament, purpose=purpose, **values)
        else:
            texts[purpose], _ = MailTemplate.objects.get_or_create(
                tournament=tournament, purpose=purpose, defaults=values
            )
    return texts


def template_pool(tournament):
    """Every template usable by ``tournament``: its own and the built-in ones."""
    return MailTemplate.objects.filter(Q(tournament=tournament) | Q(tournament__isnull=True))


def template_groups(tournament, *, purposes=None) -> list[dict]:
    """The two groups of the compose picker and the template list: the message
    templates the app uses (one per purpose), and the other message templates (the
    tournament's own, then the built-in ones). Each group is
    ``{"key", "label", "templates"}``; empty groups are left out, so a picker never shows a
    heading with nothing under it. ``purposes`` keeps only the saved texts of those purposes."""
    pool = template_pool(tournament)
    order = {purpose: i for i, purpose in enumerate(MailTemplate.Purpose.values)}
    saved = pool.filter(tournament=tournament).exclude(purpose="")
    if purposes is not None:
        saved = saved.filter(purpose__in=purposes)
    saved = sorted(saved, key=lambda t: order.get(t.purpose, len(order)))
    groups = [
        {"key": "app", "label": "Message templates the app uses", "templates": saved},
        {
            "key": "other",
            "label": "Other message templates",
            "templates": [
                *pool.filter(tournament=tournament, purpose="").select_related("created_by"),
                *pool.filter(tournament__isnull=True),
            ],
        },
    ]
    return [g for g in groups if g["templates"]]


def saved_text_token(text) -> str:
    """The token of a saved text's subject and body, for "Save to" on the compose screen."""
    return snapshot_token(text, [text.subject, text.html_body])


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
    from core.mail.html_text import html_to_text
    from core.mail.sending import render_template, team_variables
    from core.richtext import sanitize_host_html

    team = team or sample_team(tournament)
    if team is not None:
        texts = (subject, html_body, plain_body)
        variables = team_variables([team], tournament, texts)[team.pk]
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
