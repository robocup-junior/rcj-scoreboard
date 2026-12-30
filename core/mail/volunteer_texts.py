"""The volunteer application mail (issue #686, shape 7).

Each purpose has one saved text per tournament, created from ``VOLUNTEER_DEFAULTS`` when it is
first needed and edited on the mail templates page. A mail is an ``OutboundEmail`` of kind
``VOLUNTEER`` tagged with its purpose. Subject and body are filled in when it is composed, so the
outbox keeps the text that went out, to whom and when (:func:`volunteer_mail_log`). The body is
cleaned like any staff-written HTML and every placeholder value is escaped, whoever typed it.

:func:`send_now` sends a mail at once, from the request that caused it (:func:`claim` and
:func:`send_claimed` are its two halves); :func:`queue` leaves it to the notifier
(``send_due_notifications``).

This module sits below the people code and imports none of it but the names of the roles.
"""

import logging
import re
from collections.abc import Callable
from functools import partial

from django.db.models import Q
from django.urls import reverse
from django.utils import timezone, translation
from django.utils.html import escape
from django.utils.text import get_text_list
from django.utils.translation import gettext as _

from core.i18n.content import main_language
from core.mail.language import reader_language, standard, text_for
from core.mail.models import MailTemplate, OutboundEmail
from core.mail.texts import VOLUNTEER_DEFAULTS
from core.mail.views import render_template, send_outbound_email
from core.notifications.render import BaseUrlMissing, absolute_url
from core.people.names import shown_role_label
from core.richtext import sanitize_host_html
from core.site_address import answering

logger = logging.getLogger(__name__)

Purpose = MailTemplate.Purpose
#: Writes a value in the language that is active, which is the one of the mail.
Words = Callable[[], str]

#: The purposes the volunteer flow sends.
PURPOSES = tuple(VOLUNTEER_DEFAULTS)
#: Those of them whose mail goes to a volunteer (an applicant, someone with a draft, someone given
#: a role), not to approvers: the ones :func:`volunteer_mail_log` lists.
VOLUNTEER_LOG_PURPOSES = (
    Purpose.APPLICATION_RECEIVED,
    Purpose.ACCEPTED,
    Purpose.ROLE_ASSIGNED,
    Purpose.REJECTED,
    Purpose.WAITLISTED,
    Purpose.INFO_NEEDED,
    Purpose.WITHDRAWN,
    Purpose.CVENT_INVITED,
    Purpose.REGISTRATION_REMINDER,
    Purpose.ACCOMMODATION_FORM,
    Purpose.ACCOMMODATION_REMINDER,
    Purpose.DRAFT_REMINDER,
    Purpose.NOTICE_CHANGED,
    Purpose.CVENT_REGISTERED,
    Purpose.ACCOMMODATION_CONFIRMED,
    Purpose.BED_WAITLISTED,
    Purpose.VISA_LETTER,
    Purpose.CHECKIN_TOMORROW,
    Purpose.CHECKIN_MISSING,
    Purpose.VOLUNTEER_MESSAGE,
)
#: ``${my_page_url}`` of a mail about an application, and of one about a role or the approval
#: digest.
VOLUNTEER_PAGE = "tournament:volunteer_form"
DASHBOARD_PAGE = "tournament:dashboard"
#: What a sender may fill in beside the names and the addresses (:func:`compose`): a text, or a
#: callable that writes it in the language of the mail. One nobody filled in is empty, and a
#: paragraph left without a word is not sent.
FILLS = (
    "league_name",
    "role_names",
    "role_details",
    "leagues",
    "question",
    "reason",
    "next_step",
    "chat_note",
    "letter_note",
    "registered_note",
    "registration_note",
    "news",
    "due_date",
    "dates",
    "nights",
    "place",
    "check_in",
    "check_out",
    "bed_details",
    "waiting",
    "count",
)
_EMPTY_PARAGRAPH = re.compile(r"<p>\s*</p>")


def ensure_volunteer_texts(tournament) -> dict[str, MailTemplate]:
    """``{purpose: saved text}`` for the volunteer purposes, creating the rows the tournament
    does not have yet. An archived tournament is read-only: there a missing text is the default,
    unsaved. A new text is written in the tournament's main language."""
    existing = {
        t.purpose: t
        for t in MailTemplate.objects.filter(tournament=tournament, purpose__in=PURPOSES)
    }
    for purpose, (name, _subject, _html) in VOLUNTEER_DEFAULTS.items():
        if purpose in existing:
            continue
        defaults = {"name": name, **standard(purpose, main_language(tournament))}
        if tournament.is_archived:
            existing[purpose] = MailTemplate(tournament=tournament, purpose=purpose, **defaults)
        else:
            existing[purpose], _made = MailTemplate.objects.get_or_create(
                tournament=tournament, purpose=purpose, defaults=defaults
            )
    return {purpose: existing[purpose] for purpose in PURPOSES}


def address(who) -> str:
    """Where a mail to ``who`` goes: a volunteer's account address, else the person's own."""
    return (getattr(who, "user", None) or who).email or ""


def page_url(tournament, page: str) -> str:
    """The full address of ``page`` (a route name) of ``tournament``."""
    return full_url(reverse(page, kwargs={"slug": tournament.slug}))


def full_url(path: str) -> str:
    """``path`` on the public address, else on the one the request that sends the mail came in
    on."""
    try:
        return absolute_url(path)
    except BaseUrlMissing:
        return f"{answering()}{path}"


def compose(
    tournament,
    purpose,
    *,
    reader,
    subject: str,
    html: str,
    language: str,
    applicant=None,
    page: str = VOLUNTEER_PAGE,
    dedupe_key: str | None = None,
    tags: tuple = (),
    **fill,
) -> OutboundEmail:
    """An unsaved mail to ``reader`` (a volunteer or an account) with its text filled in;
    ``language`` is the one ``subject`` and ``html`` are written in. ``${first_name}`` and ``${last_name}``
    are ``applicant``'s, empty for no applicant; ``${my_page_url}`` is the address of ``page``,
    the reader's own page in the tournament; ``fill`` holds values for :data:`FILLS`. ``tags``
    are added to the row's types, to find it again. ``html`` is cleaned here, so a caller may pass what a staff
    member typed."""
    with translation.override(language):
        words = {name: value() if callable(value) else str(value) for name, value in fill.items()}
    variables = {
        "first_name": getattr(applicant, "first_name", ""),
        "last_name": getattr(applicant, "last_name", ""),
        "tournament_name": tournament.name,
        "my_page_url": page_url(tournament, page),
        **dict.fromkeys(FILLS, ""),
        **words,
    }
    if unknown := set(fill) - set(FILLS):
        raise TypeError(f"No such value in a volunteer message: {', '.join(sorted(unknown))}")
    body = render_template(sanitize_host_html(html), variables, html=True)
    to_volunteer = purpose in VOLUNTEER_LOG_PURPOSES and (
        getattr(getattr(applicant, "_meta", None), "label", "") == "core.Person"
    )
    return OutboundEmail(
        tournament=tournament,
        to_email=address(reader),
        # The log's mail goes to the volunteer it is about; the approvers' mail does not.
        person=applicant if to_volunteer else None,
        types=[OutboundEmail.Kind.VOLUNTEER, purpose, *tags],
        dedupe_key=dedupe_key,
        send_after=timezone.now(),
        subject=" ".join(render_template(subject, variables).split())[:255],
        html_body=_EMPTY_PARAGRAPH.sub("", body),
        status=OutboundEmail.Status.QUEUED,
    )


def _about_the_letter(subject: str, html: str) -> tuple[str, str]:
    """The text "Registered, and visa letter" for the mail about a letter. An organizer's own text
    may lack the places that name the letter, so they are put in: it is why the mail goes out."""
    if "${news}" not in subject:
        subject = "${news} ${tournament_name}"
    if "${letter_note}" not in html:
        greeting, end, rest = html.partition("</p>")
        html = f"{greeting}{end}<p>${{letter_note}}</p>{rest}"
    return subject, html


def volunteer_mail(
    tournament,
    purpose,
    *,
    reader,
    applicant=None,
    page: str = VOLUNTEER_PAGE,
    dedupe_key: str | None = None,
    tags: tuple = (),
    **fill,
):
    """An unsaved mail of the tournament's saved text for ``purpose``, greeting ``applicant``,
    in the language of ``reader`` (``core.mail.language``);
    ``${my_page_url}`` links ``page`` (``fill``: the other values :func:`compose` fills in)."""
    text = ensure_volunteer_texts(tournament)[purpose]
    language, subject, html = text_for(text, tournament, reader_language(tournament, reader))
    if Purpose.VISA_LETTER in tags:
        subject, html = _about_the_letter(subject, html)
    return compose(
        tournament,
        purpose,
        reader=reader,
        subject=subject,
        html=html,
        language=language,
        applicant=applicant,
        page=page,
        dedupe_key=dedupe_key,
        tags=tags,
        **fill,
    )


def send_now(row: OutboundEmail) -> bool:
    """Save ``row`` and send it at once, from the request that caused it. False when it has
    nobody to go to or the send failed; a failed send leaves its error on the saved row."""
    return claim(row) and send_claimed(row)


def claim(row: OutboundEmail) -> bool:
    """Save ``row`` claimed, as the notifier claims what it sends, for :func:`send_claimed`: a
    notifier pass leaves it alone, and should this process die before the send ends, the
    notifier sends it once the claim is stale. False, and nothing saved, when it has nobody to
    go to. A caller may claim inside a transaction and send once it commits, so the row is
    saved with what caused it and the send holds no lock."""
    if not row.to_email:
        return False
    row.status, row.claimed_at, row.attempts = OutboundEmail.Status.SENDING, timezone.now(), 1
    row.save()
    row.record_event("queued")
    return True


def send_claimed(row: OutboundEmail) -> bool:
    """Send ``row``, saved by :func:`claim`. False when the send failed; its error stays on the
    row."""
    send_outbound_email(row)
    if row.status != OutboundEmail.Status.SENT:
        return False
    row.sent_at = timezone.now()
    # An update, not a save: archiving may have deleted the row during the send.
    OutboundEmail.objects.filter(pk=row.pk).update(sent_at=row.sent_at)
    return True


def queue(row: OutboundEmail) -> bool:
    """Save ``row`` for the notifier to send. False when it has nobody to go to or a mail with
    its ``dedupe_key`` exists already."""
    if not row.to_email:
        return False
    if row.dedupe_key and OutboundEmail.objects.filter(dedupe_key=row.dedupe_key).exists():
        return False
    row.save()
    row.record_event("queued")
    return True


def _league_name(roles) -> str:
    """The one league ``roles`` are for, empty when they name none or several."""
    names = {role.league.name for role in roles if role.league_id}
    return names.pop() if len(names) == 1 else ""


def grant_mails(recipient, tournament, roles) -> list[OutboundEmail]:
    """The unsaved mails that tell ``recipient`` they were given ``roles``: one per text, each
    naming its roles. A role with its own text sends that one; all the others share the
    ``role_assigned`` text, which is also what an empty ``roles`` sends: the grant of the
    organizer's seat, which is no role."""
    own: dict[int, list] = {}
    plain = []
    for role in roles:
        if role.acceptance_template_id is None:
            plain.append(role)
        else:
            own.setdefault(role.acceptance_template_id, []).append(role)
    texts = [(group[0].acceptance_template, group) for group in own.values()]
    if plain or not roles:
        texts.append((ensure_volunteer_texts(tournament)[Purpose.ROLE_ASSIGNED], plain))
    wanted = reader_language(tournament, recipient)
    mails = []
    for text, group in texts:
        language, subject, html = text_for(text, tournament, wanted)
        mails.append(
            compose(
                tournament,
                Purpose.ROLE_ASSIGNED,
                reader=recipient,
                subject=subject,
                html=html,
                language=language,
                applicant=recipient,
                league_name=_league_name(group),
                role_names=partial(_role_names, tournament, group),
                role_details="\n".join(role.description for role in group if role.description),
                page=DASHBOARD_PAGE,
            )
        )
    return mails


def _role_names(tournament, roles) -> str:
    names = [shown_role_label(role, tournament) for role in roles]
    return get_text_list(names, _("and")) or _("Organizer")


def notify_grant(recipient, tournament, roles) -> None:
    """Tell ``recipient`` they were given ``roles`` (see :func:`grant_mails`). A failed send
    leaves the error on the mail row; the grant stands."""
    for row in grant_mails(recipient, tournament, roles):
        send_now(row)


def chat_note(tournament) -> str:
    """The line about the tournament's Discord, empty without one."""
    if not tournament.volunteer_chat_url:
        return ""
    return _("Join us on Discord: %(url)s") % {"url": tournament.volunteer_chat_url}


def _waiting_list_chat(tournament) -> str:
    if not tournament.volunteer_chat_url:
        return ""
    return _(
        "We also invite you to join our Discord here: %(url)s\n"
        "Once you join, please give yourself the @Volunteer role to receive updates about future "
        "opportunities to volunteer at regional, SuperRegional and international RoboCup tournaments."
    ) % {"url": tournament.volunteer_chat_url}


def received_mail(person) -> OutboundEmail:
    """The unsaved mail about a new application: "Application received", which names the leagues
    ``person`` chose, or "Waiting list" for one that came after the closing date."""
    from core.people.models import Person
    from core.people.wish_groups import preferred_leagues  # imports the models of this module

    if person.status == Person.Status.WAITLISTED:
        return volunteer_mail(
            person.tournament,
            Purpose.WAITLISTED,
            reader=person,
            applicant=person,
            chat_note=partial(_waiting_list_chat, person.tournament),
        )

    def leagues() -> str:
        names = [str(name) for name in preferred_leagues(person)]
        if not names:
            return ""
        return _("You asked to help with: %(leagues)s.") % {
            "leagues": get_text_list(names, _("and"))
        }

    return volunteer_mail(
        person.tournament,
        Purpose.APPLICATION_RECEIVED,
        reader=person,
        applicant=person,
        leagues=leagues,
    )


def acceptance_mails(
    person, roles, *, group: str, next_step: Words = str, message: str = ""
) -> list[OutboundEmail]:
    """The "Accepted" mail, which names ``person``'s ``group`` and any ``roles`` given with it
    and says what comes next, then one mail for each role with a text of its own. ``message``: an
    organizer's own words, before what comes next (at the end of a text without that place)."""
    tournament = person.tournament
    message = "\n".join(message.splitlines())  # a textarea posts CRLF

    def what_next() -> str:
        return "\n\n".join(part for part in (message, next_step()) if part)

    accepted = volunteer_mail(
        tournament,
        Purpose.ACCEPTED,
        reader=person,
        applicant=person,
        league_name=group,
        role_names=partial(_role_names, tournament, roles)
        if roles
        else lambda: _("we will write to you once it is decided"),
        next_step=what_next,
        chat_note=partial(chat_note, tournament),
    )
    if message:
        words, body = escape(message), accepted.html_body
        if words not in body:
            body += f"<p>{words}</p>"
        lines = f"{words}\n\n" if f"{words}\n\n" in body else words
        accepted.html_body = body.replace(lines, lines.replace("\n", "<br>"), 1)
    own = [role for role in roles if role.acceptance_template_id]
    return [accepted, *(grant_mails(person, tournament, own) if own else ())]


def editable_text(person, purpose) -> tuple[str, str, str]:
    """``(language, subject, html)`` of the saved text of ``purpose`` for ``person``, which the
    organizer edits before it is sent."""
    tournament = person.tournament
    text = ensure_volunteer_texts(tournament)[purpose]
    return text_for(text, tournament, reader_language(tournament, person))


def link_draft_reminders(person) -> None:
    """Name ``person`` on the draft reminders their account got before they sent the application
    (those went to the account, which no volunteer had yet), so archiving finds them by the link."""
    volunteer_mail_log(person.tournament).filter(
        types__has_tag=Purpose.DRAFT_REMINDER,
        person__isnull=True,
        to_email__iexact=address(person.user),
    ).update(person=person)


def volunteer_mail_log(tournament):
    """The mail ``tournament`` sent to volunteers, newest first, whether it went out or failed:
    the application e-mails and the role e-mails, :data:`VOLUNTEER_LOG_PURPOSES`. Those who
    manage volunteers read it; the mail to the approvers is not in it (shape 8, must-have 2), only
    in the organizers' outbox."""
    to_volunteers = Q()
    for purpose in VOLUNTEER_LOG_PURPOSES:
        to_volunteers |= Q(types__has_tag=purpose)
    return OutboundEmail.objects.filter(
        to_volunteers, tournament=tournament, kind=OutboundEmail.Kind.VOLUNTEER
    ).order_by("-created_at", "-id")
