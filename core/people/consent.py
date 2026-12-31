"""The privacy notice a volunteer confirms, and their two opt-in answers (issue #692).

The notice is text the staff write: the site has one, and a tournament may replace it with its
own. Every saved text is a new row and is never changed afterwards, so the row a volunteer
confirmed is the wording they read. A tournament whose own text is blank shows the site's.
Until a site admin saves a text, the site's notice is the built-in one below; it becomes a row
the first time someone confirms it. That row is marked ``built_in`` and never outranks a text an
admin saved, even one saved while a volunteer was confirming the built-in text. It is in the code
and not seeded by a migration, because every volunteer form depends on it and seeded rows do not
survive a database flush.

A tournament's own text can have translations (``core.i18n.content``), kept on the same row. The
person's ``privacy_notice_language`` names the translation they read (empty: the main text), so
the row and the language together give their words. Correcting one language saves a new row, and
asks only those again whose words changed.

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
from django.utils.translation import pgettext, pgettext_lazy

from core.i18n import content
from core.i18n.marks import pgettext_noop

#: The words of the two boxes, as the owner set them. The same on every page that shows them.
RETAIN_LABEL = pgettext_lazy(
    "consent", "Retain my data and my volunteering record for easier sign up in the future"
)
OTHER_EVENTS_LABEL = pgettext_lazy(
    "consent", "Notify me of other RoboCup and related events that are looking for volunteers"
)
#: Said next to the boxes: what ticking one does today.
BOXES_HELP = pgettext_lazy(
    "consent",
    "Both are your choice, and you can change them until the tournament is archived; after that "
    'you can only withdraw them. Without "Retain my data", your personal details are blanked when '
    "the tournament is archived; your name and the roles you had stay in its records. If you have "
    "a profile, it stays until you delete it.",
)
#: The longest notice text.
NOTICE_MAX = 10000
NOTICE_TOO_LONG = f"The notice can have {NOTICE_MAX} characters at most."
#: The site's notice until a site admin saves one in the Django admin.
BUILT_IN_NOTICE = pgettext_noop(
    "consent",
    "This tournament stores what you enter on this form and on your volunteer page to organise "
    "its volunteers: your name and email address, your answers, your proof of travel if you ask "
    "for a bed, the roles you ask for and are given, and what is decided about your application "
    "and your bed.\n\n"
    "Who sees it: the organizers of this tournament and the people who help them decide "
    "applications and plan the volunteers, such as the committee of a league you want to "
    "help in. At an international tournament, people of RoboCupJunior who confirm applications "
    "see it too. Your proof of travel is seen only by the people who confirm beds: the organizers "
    "and, at an international tournament, its local organizing committee. If the tournament "
    "asks for dietary and special requirements, only its organizers, its local organizing "
    "committee and the people managing all its volunteers see what you state; the caterer gets "
    "counts of the dietary requirements without names.\n\n"
    "If you are accepted and do not show up, the organizers or the local organizing committee "
    "record the date, the reason and whether you told them in advance. The organizers of later "
    "tournaments you apply to can see this. The local organizing committees of those tournaments "
    "can see it only if the tournament you missed is public. Nobody at a later tournament sees it "
    "if you had no account when it was recorded. Deleting your profile also "
    "deletes these records, at every tournament. If you have no profile, ask the organizers of "
    "the tournament to delete them.\n\n"
    "If you are to be registered for RoboCup, your name, email address, country, league, the day "
    "you applied, the state of the registration, when it last changed and whether you need a visa "
    "letter are passed on to Cvent, the company whose system RoboCup uses for that. If the "
    "organizers upload a visa letter for you here, only you and the people managing all "
    "volunteers can open it. It stays in the tournament's records, also after your application "
    "is deleted; then only the people managing all volunteers can open it.\n\n"
    "Questions you ask on the contact page are read by the people who manage volunteers at the "
    "tournament you pick. If you pick none, the administrators of this site read them and may pass "
    "them on to a tournament. They are kept "
    "with the tournament, or without one until an administrator deletes them.\n\n"
    "How long it is kept: until an organizer deletes it, or until the tournament is "
    'archived if you do not tick "Retain my data" below; then your personal details are '
    "blanked. These stay in the tournament's records: your name and your roles, what was decided "
    "and commented about your application, the nights and the decision of a bed request, your "
    "registration for RoboCup, a visa letter the organizers uploaded for you, your matches as a "
    "referee, your check-ins, your food vouchers and, if you did not show up, the date and "
    "whether you told the organizers in advance, without the reason. "
    "Your proof of travel is "
    "deleted at the archive in any case. You can "
    "ask to retract your application on its page, and you can ask the organizers to correct "
    "or delete your data.\n\n"
    "If you send this form without signing in, it waits until you confirm it with the link we "
    "email you. If you do not, it is deleted after 3 days. "
    "Your address gets an account only once you need to sign in, for example for a role or a visa "
    "letter. "
    "Such an application never changes your profile.\n\n"
    'Your account can keep a profile: it is saved when you send a new application with "Retain my '
    'data" ticked, or save the page "Profile". Once you have one, every new application you '
    "send signed in updates it. It holds your answers about yourself and the "
    "past tournaments you name, to fill in your next application. Only you see the profile "
    "itself. While you have one, whoever reads your application, league committees included, also "
    "sees the earlier public tournaments on this site where you were a volunteer, with your roles. "
    "It stays until you delete it there or your account is deleted.\n\n"
    'The two boxes below this notice are your choice. You can change them under "Your data" on '
    'the page "Profile" until the tournament is archived; after that you can only withdraw them.',
)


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
    #: The texts in the tournament's other languages (core.i18n.content).
    translations = models.JSONField(default=dict, db_default={}, blank=True)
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


def read_language(notice: PrivacyNotice) -> str:
    """The language whose translation of ``notice`` the reader sees now, or "" for its main text."""
    return content.shown_language(notice, "body") if notice.tournament_id else ""


def words(notice: PrivacyNotice, language: str = "") -> str:
    """What ``notice`` says to someone who reads its translation into ``language``; the main text
    where that is missing or out of date."""
    if language and content.is_current(notice, language, "body"):
        return content.entry(notice, language, "body")["text"]
    return notice.body


def shown_text(notice: PrivacyNotice) -> str:
    """``notice`` in the reader's language: a text the staff wrote with their translation, the
    built-in one translated once a person approved its translation (docs/TRANSLATING.md); what is
    recorded and compared of the built-in one stays its English ``body``."""
    language = read_language(notice)
    if not language and notice.body == BUILT_IN_NOTICE:
        return pgettext("consent", BUILT_IN_NOTICE)
    return words(notice, language)


def _latest(tournament) -> PrivacyNotice | None:
    # A saved text comes before the kept built-in one, which may have the higher id when a
    # volunteer confirmed it while an admin was saving a text (see the module docstring).
    rows = PrivacyNotice.objects.filter(tournament=tournament)
    latest = rows.order_by("built_in", "-pk").first()
    if latest is not None:
        latest.tournament = tournament
    return latest


def own_notice(tournament) -> PrivacyNotice:
    """The text ``tournament`` saved last for itself; a new blank one when it never did."""
    return _latest(tournament) or PrivacyNotice(tournament=tournament)


def site_notice() -> PrivacyNotice:
    """The site's notice: the text an admin saved last, or else the built-in one (a row once
    someone confirmed it; an earlier wording of it stays only for those who confirmed that)."""
    latest = _latest(None)
    if latest is None or (latest.built_in and latest.body != BUILT_IN_NOTICE):
        return PrivacyNotice(body=BUILT_IN_NOTICE, built_in=True)
    return latest


def current_notice(tournament) -> PrivacyNotice | None:
    """The notice ``tournament`` shows now: its own latest text, or the site's while that is
    blank. None when the site's is blank too: then nothing is shown and nothing is confirmed."""
    own = _latest(tournament)
    notice = own if own is not None and own.body else site_notice()
    return notice if notice.body else None


def clean_text(body: str) -> str:
    """A notice text as it is stored: no surrounding blank space, plain line breaks."""
    return "\n".join(body.replace("\x00", "").strip().splitlines())


def save_notice(tournament, body: str, *, by, translations=None) -> PrivacyNotice | None:
    """Keep ``body`` as the newest text of ``tournament``'s own notice (None: the site's), with
    its ``translations``. The text it already has changes nothing; returns the new row, or None
    when nothing was saved."""
    body = clean_text(body)
    translations = translations if body and translations else {}
    now = own_notice(tournament) if tournament is not None else site_notice()
    if body == now.body and translations == now.translations:
        return None
    return PrivacyNotice.objects.create(
        tournament=tournament, body=body, translations=translations, created_by=by
    )


def text_token(text: str) -> str:
    """A short token of a notice's words. The page that asks for the tick posts it back, so a
    tick confirms the words the page showed (a notice that changed meanwhile is refused)."""
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def notice_token(notice, language: str = "") -> str:
    return text_token(words(notice, language))


def language_for(person, notice) -> str:
    """The language ``person`` gets ``notice`` in: the one they confirmed a notice in, or "" (the
    main text) where the tournament no longer writes in it."""
    read = person.privacy_notice_language
    offered = read and notice.tournament_id and read in content.other_languages(notice.tournament)
    return read if offered else ""


def confirmed_current(person, notice) -> bool:
    """Whether ``person`` confirmed ``notice``, the one their tournament shows now: its words are
    the ones they read, in the language they read them in."""
    if notice is None or person.privacy_notice_id is None:
        return False
    read = words(person.privacy_notice, person.privacy_notice_language)
    return read == words(notice, language_for(person, notice))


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
        "notice_text": words(confirmed, person.privacy_notice_language) if confirmed else "",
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
        person.privacy_notice_language = read_language(notice)
        person.privacy_notice_at = now
        changed += ["privacy_notice", "privacy_notice_language", "privacy_notice_at"]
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
    return f"notice-changed:{person.pk}:{notice_token(notice, language_for(person, notice))}"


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

    from core.mail.volunteer_texts import Purpose, queue, volunteer_mail

    notice = current_notice(tournament)
    queued = sum(
        queue(
            volunteer_mail(
                tournament,
                Purpose.NOTICE_CHANGED,
                reader=person,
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
