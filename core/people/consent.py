"""The privacy notice a volunteer confirms, and their two opt-in answers (issue #692).

The notice is text the staff write: the site has one, and a tournament may replace it with its
own. Every saved text is a new row and is never changed afterwards, so the row a volunteer
confirmed is the wording they read. A tournament whose own text is blank shows the site's.
Until a site admin saves a text, the site's notice is the built-in one below; it becomes a row
the first time someone confirms it. That row is marked ``built_in`` and never outranks a text an
admin saved, even one saved while a volunteer was confirming the built-in text. It is in the code
and not seeded by a migration, because every volunteer form depends on it and seeded rows do not
survive a database flush.

The answers live on the volunteer's ``Person`` of one tournament: the notice they confirmed and
when, and since when each of the two boxes is ticked (empty: not ticked). Archiving the
tournament blanks the personal details of those without "Retain my data"
(``core.people.retention``); a new application elsewhere starts from their latest answers
(:func:`earlier_answers`). Nothing is mailed because of them. Withdrawing a box empties its
time; the activity log keeps the earlier one. ``answered_at`` says when the answers last
changed, a withdrawal too.

Lives beside ``core.models`` (which imports it, so Django registers the model under the
``core`` app label); FKs are declared as strings so this module never imports it back.
"""

import datetime
import hashlib

from django.conf import settings
from django.db import models
from django.utils import timezone

#: The words of the two boxes, as the owner set them. The same on every page that shows them.
RETAIN_LABEL = "Retain my data and my volunteering record for easier sign up in the future"
OTHER_EVENTS_LABEL = "Notify me of other RoboCup and related events that are looking for volunteers"
#: Said next to the boxes: what ticking one does today.
BOXES_HELP = (
    "Both are your choice, and you can change them until the tournament is archived; after that "
    'you can only withdraw them. Without "Retain my data", your personal details are blanked when '
    "the tournament is archived; your name and the roles you had stay in its records."
)
#: The longest notice text.
NOTICE_MAX = 10000
NOTICE_TOO_LONG = f"The notice can have {NOTICE_MAX} characters at most."
#: The site's notice until a site admin saves one in the Django admin.
BUILT_IN_NOTICE = """\
This tournament stores what you enter on this form to organise its volunteers: your name and \
e-mail address, your answers, the roles you ask for and are given, and what is decided about \
your application.

Who sees it: the organizers of this tournament and the people who help them decide applications \
and plan the volunteers, such as the committee of a league you want to help in. If the \
tournament asks for dietary requirements, only its organizers and the people managing all its \
volunteers see what you state; the caterer gets counts without names.

How long it is kept: until an organizer deletes it, or until the tournament is archived if you \
do not tick "Retain my data" below; then your personal details are blanked, and your name and \
the roles you had stay in the tournament's records. You can ask to retract your application on \
its page, and you can ask the organizers to correct or delete your data.

The two boxes below this notice are your choice. You can change them on the page "Your data" \
of this tournament until it is archived; after that you can only withdraw them."""


class PrivacyNotice(models.Model):
    """One saved text of a privacy notice: the site's (no tournament) or a tournament's own."""

    tournament = models.ForeignKey(
        "core.Tournament",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="privacy_notices",
        help_text="Empty: the site's notice, shown by every tournament without its own text.",
    )
    body = models.TextField(
        blank=True,
        max_length=NOTICE_MAX,
        help_text="Plain text. A tournament's blank text means it shows the site's notice.",
    )
    built_in = models.BooleanField(
        default=False,
        editable=False,
        help_text="The built-in text, kept when a volunteer confirmed it; any text an admin saved "
        "is the site's notice before it.",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )

    class Meta:
        ordering = ["id"]

    def __str__(self) -> str:
        whose = self.tournament.name if self.tournament_id else "Site"
        kind = "built-in privacy notice" if self.built_in else "privacy notice"
        if not self.created_at:
            return f"{whose}: {kind}"
        saved = self.created_at.astimezone(datetime.UTC)
        return f"{whose}: {kind} #{self.pk} of {saved.day} {saved:%b %Y, %H:%M %Z}"


def _latest(tournament) -> PrivacyNotice | None:
    # A saved text comes before the kept built-in one, which may have the higher id when a
    # volunteer confirmed it while an admin was saving a text (see the module docstring).
    rows = PrivacyNotice.objects.filter(tournament=tournament)
    return rows.order_by("built_in", "-pk").first()


def own_text(tournament) -> str:
    """The text ``tournament`` saved last for itself; "" while it shows the site's notice."""
    latest = _latest(tournament)
    return latest.body if latest is not None else ""


def site_notice() -> PrivacyNotice:
    """The site's notice: the text an admin saved last, or else the built-in one (a row once
    someone confirmed it)."""
    return _latest(None) or PrivacyNotice(body=BUILT_IN_NOTICE, built_in=True)


def current_notice(tournament) -> PrivacyNotice | None:
    """The notice ``tournament`` shows now: its own latest text, or the site's while that is
    blank. None when the site's is blank too: then nothing is shown and nothing is confirmed."""
    own = _latest(tournament)
    notice = own if own is not None and own.body else site_notice()
    return notice if notice.body else None


def clean_text(body: str) -> str:
    """A notice text as it is stored: no surrounding blank space, plain line breaks."""
    return "\n".join(body.replace("\x00", "").strip().splitlines())


def save_notice(tournament, body: str, *, by) -> PrivacyNotice | None:
    """Keep ``body`` as the newest text of ``tournament``'s own notice (None: the site's). The
    text it already has changes nothing; returns the new row, or None when nothing was saved."""
    body = clean_text(body)
    if body == (own_text(tournament) if tournament is not None else site_notice().body):
        return None
    return PrivacyNotice.objects.create(tournament=tournament, body=body, created_by=by)


def notice_token(notice) -> str:
    """A short token of a notice's words. The page that asks for the tick posts it back, so a
    tick confirms the words the page showed (a notice that changed meanwhile is refused)."""
    return hashlib.sha256(notice.body.encode()).hexdigest()[:16]


def confirmed_current(person, notice) -> bool:
    """Whether ``person`` confirmed ``notice``, the one their tournament shows now: that row,
    or another with the same words (a text saved again, or the site's shown again)."""
    if notice is None or person.privacy_notice_id is None:
        return False
    return person.privacy_notice_id == notice.pk or person.privacy_notice.body == notice.body


def earlier_answers(user, tournament) -> dict:
    """The two boxes as ``user`` answered them last at another tournament, as form initial
    values; empty when they never answered. A new application starts from them, and is still
    stored for ``tournament`` alone. "Last" is the record whose answers changed last
    (``answered_at``), so a withdrawal there counts as the latest answer."""
    last = (
        user.person_records.exclude(tournament=tournament)
        .filter(answered_at__isnull=False)
        .only("retain_data_at", "other_events_at")
        .order_by("-answered_at")
        .first()
    )
    if last is None:
        return {}
    return {
        "retain_data": last.retain_data_at is not None,
        "other_events": last.other_events_at is not None,
    }


def consent_record(person) -> dict:
    """What is recorded of ``person``'s answers, for the pages that show it: their own and the
    staff's page of them. ``asked`` is false while nothing is recorded at all (an application
    from before the notice, or a person the staff entered). ``newer`` says their tournament
    shows another text now than the one they confirmed."""
    confirmed = person.privacy_notice if person.privacy_notice_id else None
    boxes = [(RETAIN_LABEL, person.retain_data_at), (OTHER_EVENTS_LABEL, person.other_events_at)]
    current = current_notice(person.tournament) if confirmed else None
    return {
        "asked": person.answered_at is not None
        or confirmed is not None
        or any(since for _label, since in boxes),
        "notice": confirmed,
        "notice_at": person.privacy_notice_at,
        "newer": current is not None and not confirmed_current(person, current),
        "boxes": boxes,
    }


def record_answers(person, *, notice=None, retain=None, other_events=None) -> list[str]:
    """Save what ``person`` answered: ``notice`` is the text they confirmed (None: they
    confirmed none now), ``retain`` and ``other_events`` are the two boxes (None: not asked now).

    A box keeps its time while it stays ticked, gets one when it is ticked and loses it when it
    is withdrawn. The first answer counts even when both boxes are clear and there is no
    notice. Only changes move ``answered_at`` after that. Returns the changed field names
    (already saved).
    """
    now = timezone.now()
    changed = []
    if notice is not None and not confirmed_current(person, notice):
        if notice.pk is None:
            # The built-in text: kept now, so that the answer names the words that were read.
            notice.save()
        person.privacy_notice = notice
        person.privacy_notice_at = now
        changed += ["privacy_notice", "privacy_notice_at"]
    for name, ticked in (("retain_data_at", retain), ("other_events_at", other_events)):
        if ticked is None or ticked == (getattr(person, name) is not None):
            continue
        setattr(person, name, now if ticked else None)
        changed.append(name)
    first_answer = person.answered_at is None and (retain is not None or other_events is not None)
    if changed or first_answer:
        person.answered_at = now
        changed.append("answered_at")
        person.save(update_fields=changed)
    return changed


DATA_PAGE = "tournament:volunteer_data"


def _notice_mail_key(person, notice) -> str:
    return f"notice-changed:{person.pk}:{notice_token(notice)}"


def notice_mail_recipients(tournament) -> list:
    """Volunteers who confirmed an older privacy notice and have not been mailed about the current one."""
    from core.mail.models import OutboundEmail
    from core.mail.volunteer_texts import address
    from core.people.models import Person

    notice = current_notice(tournament)
    if notice is None:
        return []
    people = [
        person
        for person in Person.objects.filter(tournament=tournament, privacy_notice__isnull=False)
        .select_related("privacy_notice", "user")
        .order_by("pk")
        if address(person) and not confirmed_current(person, notice)
    ]
    sent = set(
        OutboundEmail.objects.filter(
            dedupe_key__in=[_notice_mail_key(person, notice) for person in people]
        ).values_list("dedupe_key", flat=True)
    )
    return [person for person in people if _notice_mail_key(person, notice) not in sent]


def mail_notice_change(tournament, by) -> int:
    """Queue ``notice_changed`` mail for each recipient of :func:`notice_mail_recipients`."""
    import logging

    from core.mail.volunteer_texts import Purpose, address, queue, volunteer_mail

    notice = current_notice(tournament)
    queued = sum(
        queue(
            volunteer_mail(
                tournament,
                Purpose.NOTICE_CHANGED,
                to=address(person),
                applicant=person,
                page=DATA_PAGE,
                dedupe_key=_notice_mail_key(person, notice),
            )
        )
        for person in notice_mail_recipients(tournament)
    )
    logging.getLogger(__name__).info(
        "notice_change_mail_requested",
        extra={"tournament": tournament.slug, "by": by.pk, "queued": queued},
    )
    return queued
