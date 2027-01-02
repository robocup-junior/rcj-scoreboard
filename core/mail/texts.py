"""Saved texts (glossary, CONCEPT-6 c): a tournament's mail text for one purpose.

A purpose today is the hand-in reminder; later ones (welcome, newsletters)
join the same table. ``ensure_mail_texts`` creates the tournament's rows on first use, so every
tournament has an editable text per purpose and every send of that purpose opens the compose
editor prefilled with it. The text is a plain ``MailTemplate`` with ``purpose`` set, so the
template list and the compose picker show it like any other."""

from django.utils.translation import gettext, gettext_noop

from core.mail.models import MailTemplate

#: ``purpose -> (name, subject, html body)``. ``${deadline}`` is the earliest deadline (a
#: team's own extension counts) of the documents the team still has to hand in, in the zone it
#: was set in.
DEFAULTS = {
    MailTemplate.Purpose.HANDIN_REMINDER: (
        "Document reminder",  # not translated
        "Reminder: hand in your documents - ${tournament_name}",  # not translated: a mail's text
        "<p>Hi ${team_name},</p>"
        "<p>A reminder that your documents for <strong>${tournament_name}</strong> "
        "(${league_name}) are due by ${deadline}.</p>"
        '<p><a href="${portal_url}">Hand in your documents</a></p>',  # not translated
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
        "Application received",  # not translated
        gettext_noop("We received your volunteer application - ${tournament_name}"),
        gettext_noop(
            "<p>Hi ${first_name},</p>"
            "<p>Thank you for applying to volunteer at <strong>${tournament_name}</strong>. "
            "We will let you know when it is decided.</p>"
        ),
    ),
    MailTemplate.Purpose.APPROVAL_WAITING: (
        "Waiting for the other side",  # not translated
        gettext_noop("A volunteer application waits for your confirmation - ${tournament_name}"),
        gettext_noop(
            "<p>Hi,</p>"
            "<p>${first_name} ${last_name} was approved to volunteer at "
            "<strong>${tournament_name}</strong>. A volunteer of the other side has to confirm it "
            "before it stands.</p>"
        ),
    ),
    MailTemplate.Purpose.ACCEPTED: (
        "Accepted",  # not translated
        gettext_noop("You are a volunteer at ${tournament_name}"),
        gettext_noop(
            "<p>Hi ${first_name},</p>"
            "<p>Your application to volunteer at <strong>${tournament_name}</strong> was approved.</p>"
            "<p>Your volunteer page, where you see and change what you sent: ${my_page_url}</p>"
        ),
    ),
    MailTemplate.Purpose.ROLE_ASSIGNED: (
        "Role assigned",  # not translated
        gettext_noop("You have a role at ${tournament_name}"),
        gettext_noop(
            "<p>Hi ${first_name},</p>"
            "<p>You were given a role at <strong>${tournament_name}</strong>: ${role_names}.</p>"
            "<p>Sign in with this e-mail address and open ${my_page_url}</p>"
        ),
    ),
    MailTemplate.Purpose.REJECTED: (
        "Declined",  # not translated
        gettext_noop("Your volunteer application - ${tournament_name}"),
        gettext_noop(
            "<p>Hi ${first_name},</p>"
            "<p>Thank you for applying to volunteer at <strong>${tournament_name}</strong>. "
            "We cannot take you on this time.</p>"
        ),
    ),
    MailTemplate.Purpose.WAITLISTED: (
        "Waiting list",  # not translated
        gettext_noop("You are on the waiting list - ${tournament_name}"),
        gettext_noop(
            "<p>Hi ${first_name},</p>"
            "<p>Thank you for applying to volunteer at <strong>${tournament_name}</strong>. "
            "We cannot offer you a place at the moment, so your application is on the waiting "
            "list.</p>"
            "<p>You do not have to do anything. We keep your application and write to you if a "
            "place opens. Please do not book travel yet.</p>"
            "<p>Your volunteer page, where you see and change what you sent: ${my_page_url}</p>"
        ),
    ),
    MailTemplate.Purpose.PENDING_APPROVALS: (
        "Pending approvals",  # not translated
        gettext_noop("Applications waiting for your decision - ${tournament_name}"),
        gettext_noop(
            "<p>Hi,</p>"
            "<p>${waiting}</p>"
            "<p>You decide on the dashboard of <strong>${tournament_name}</strong>: "
            '<a href="${my_page_url}">${my_page_url}</a></p>'
        ),
    ),
    MailTemplate.Purpose.NEW_COMMENT: (
        "New comment",  # not translated
        gettext_noop("New comment on an application - ${tournament_name}"),
        gettext_noop(
            "<p>Hi,</p>"
            "<p>A new comment was added to the application from ${first_name} ${last_name} in "
            "<strong>${tournament_name}</strong>.</p>"
        ),
    ),
    MailTemplate.Purpose.DRAFT_REMINDER: (
        "Draft reminder",  # not translated
        gettext_noop("Finish your volunteer application - ${tournament_name}"),
        gettext_noop(
            "<p>Hi ${first_name},</p>"
            "<p>You started an application to volunteer at <strong>${tournament_name}</strong> "
            "but have not sent it yet.</p>"
        ),
    ),
    MailTemplate.Purpose.NOTICE_CHANGED: (
        "Privacy notice changed",  # not translated
        gettext_noop("The privacy notice of ${tournament_name} changed"),
        gettext_noop(
            "<p>Hi ${first_name},</p>"
            "<p>The privacy notice of <strong>${tournament_name}</strong> changed since you "
            'confirmed it. Read the new text and confirm it on your page "Your data": '
            "${my_page_url}</p>"
        ),
    ),
    MailTemplate.Purpose.CVENT_REGISTERED: (
        "Registered in Cvent",  # not translated
        gettext_noop("You are registered for RoboCup - ${tournament_name}"),
        gettext_noop(
            "<p>Hi ${first_name},</p>"
            "<p>You are registered in Cvent, the RoboCup registration system, as a volunteer of "
            "<strong>${tournament_name}</strong>.</p>"
            "<p>Your volunteer page: ${my_page_url}</p>"
        ),
    ),
    MailTemplate.Purpose.ACCOMMODATION_CONFIRMED: (
        "Accommodation confirmed",  # not translated
        gettext_noop("Your bed is confirmed - ${tournament_name}"),
        gettext_noop(
            "<p>Hi ${first_name},</p>"
            "<p>Your bed at <strong>${tournament_name}</strong> is confirmed for ${nights}.</p>"
            "<p>Any note from the organizers is on your accommodation page: ${my_page_url}</p>"
        ),
    ),
    MailTemplate.Purpose.BED_WAITLISTED: (
        "Waiting list for a bed",  # not translated
        gettext_noop("Your bed request is on the waiting list - ${tournament_name}"),
        gettext_noop(
            "<p>Hi ${first_name},</p>"
            "<p>You are still a volunteer at <strong>${tournament_name}</strong>. We cannot "
            "confirm a bed for you at the moment, so your bed request is on the waiting list.</p>"
            "<p>Please book a room with free cancellation, or keep the one you have. If a bed "
            "becomes free, we write to you, and you can cancel the room.</p>"
            "<p>See or change your bed request: ${my_page_url}</p>"
        ),
    ),
    MailTemplate.Purpose.VISA_LETTER: (
        "Visa letter",  # not translated
        gettext_noop("Your visa letter - ${tournament_name}"),
        gettext_noop(
            "<p>Hi ${first_name},</p>"
            "<p>Your visa invitation letter for <strong>${tournament_name}</strong> is ready. "
            "Download it from your volunteer page: ${my_page_url}</p>"
            "<p>If something in it is wrong, such as the spelling of your name, please tell us "
            "before you use it.</p>"
        ),
    ),
    MailTemplate.Purpose.BED_DECLINED: (
        "Bed declined",  # not translated
        gettext_noop("Your bed request - ${tournament_name}"),
        gettext_noop(
            "<p>Hi ${first_name},</p>"
            "<p>You are still a volunteer at <strong>${tournament_name}</strong>, but we cannot "
            "give you a bed in the volunteer accommodation.</p>"
            "<p>Please book a room yourself, or keep the one you have.</p>"
            "<p>Your bed request: ${my_page_url}</p>"
        ),
    ),
}

#: The reviewer reminder (not a saved text: it is the editor's starting point, written by
#: "Remind reviewers"). ``${open_reviews}`` is that reviewer's own unfinished reviews.
REVIEWER_REMINDER = (
    "Reminder: your reviews - ${tournament_name}",  # not translated: a mail's text
    "<p>Hi,</p>"
    "<p>You still have reviews to finish for <strong>${tournament_name}</strong>: "
    "${open_reviews}.</p>"
    "<p>Thank you!</p>",  # not translated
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
            "team_name": gettext("Example team"),
            "team_id": "0",
            "tournament_name": tournament.name,
            "league_name": gettext("Example league"),
            "deadline": gettext("the date the organizers gave you"),
        }
    variables["portal_url"] = "https://example.invalid/the-team's-portal"
    variables["open_reviews"] = "Poster (Alpha), Poster (Beta)"  # not translated: names
    html = render_template(sanitize_host_html(html_body), variables, html=True)
    return {
        "team": team,
        "subject": render_template(subject, variables),
        "html": html,
        "plain": render_template(plain_body, variables) if plain_body else html_to_text(html),
    }
