"""Recording and withdrawing consent, and the welcome mail that follows a host's record.

Writes go through the audited ``NotificationOptIn`` (Activity shows who recorded what).
A host may opt a contact in (a minor's guardian's consent is the host's responsibility and
is recorded as a note); each such address gets one welcome mail with a one-click opt-out.

The welcome mail goes out when the host **first publishes anything** in the tournament (a
match or a team event), not when the contact is added, and only while
notifications are enabled. A host can also send it by hand (``send_welcomes``), for one
contact or for everyone who has not had it.
"""

from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from core.models import (
    NotificationOptIn,
    NotificationRecipientState,
    NotificationSettings,
    NotifiedItemState,
    OutboundEmail,
    Team,
    TeamContact,
)
from core.notifications.archive import redact_action_addresses
from core.notifications.audience import referees_at

Source = NotificationOptIn.Source


def record_optin(
    tournament,
    email: str,
    *,
    source: str,
    recorded_by=None,
    note: str = "",
) -> tuple[NotificationOptIn, bool]:
    """Create or reactivate the email opt-in; ``(row, newly_active)``."""
    email = email.strip().lower()
    found = NotificationOptIn.objects.filter(tournament=tournament, email__iexact=email).first()
    if found is None:
        try:
            with transaction.atomic():
                row = NotificationOptIn.objects.create(
                    tournament=tournament,
                    email=email,
                    source=source,
                    recorded_by=recorded_by,
                    consent_note=note,
                )
            return row, True
        except IntegrityError:  # a concurrent request made it first
            found = NotificationOptIn.objects.get(tournament=tournament, email__iexact=email)
    if found.active:
        return found, False
    with transaction.atomic():
        forget_pending(found)
        found.opted_out_at = None
        found.opted_in_at = timezone.now()
        found.source, found.recorded_by, found.consent_note = source, recorded_by, note
        found.reminders = found.changes = True
        found.save()
    return found, True


def forget_pending(optin: NotificationOptIn) -> None:
    """On opting in again: drop what the planner was tracking for this address and the
    reminders and change notices not yet sent. The address is then baselined from the
    schedule as it is now, not told about everything that changed while it was opted out."""
    forget_pending_for_address(optin.tournament_id, optin.email, channel=optin.channel)


def forget_pending_for_address(tournament_id, email, *, channel="email") -> None:
    """Discard obsolete planner state and unsent notices when an address rejoins."""
    NotifiedItemState.objects.filter(
        tournament_id=tournament_id, email__iexact=email, channel=channel
    ).delete()
    NotificationRecipientState.objects.filter(
        tournament_id=tournament_id, email__iexact=email, channel=channel
    ).delete()
    queued = OutboundEmail.objects.filter(
        tournament_id=tournament_id,
        to_email__iexact=email,
        kind__in=[OutboundEmail.Kind.REMINDER, OutboundEmail.Kind.CHANGE],
        status=OutboundEmail.Status.QUEUED,
    )
    if not NotificationOptIn.objects.filter(
        tournament_id=tournament_id, email__iexact=email
    ).exists():
        # Their audit entries outlive these rows. Keep the same visitor/ordinary
        # retention boundary as archive, including withdrawn ordinary consent.
        redact_action_addresses(queued, email)
    queued.delete()


def opt_out(optin: NotificationOptIn) -> None:
    if optin.active:
        optin.opted_out_at = timezone.now()
        optin.save(update_fields=["opted_out_at"])


def save_own_choice(optin: NotificationOptIn, *, reminders: bool, changes: bool) -> bool:
    """What the person themself picked on their manage page; choosing nothing opts them out.
    False, and nothing saved, when it would switch something on in an archived tournament."""
    switching_on = (
        not optin.active or (reminders and not optin.reminders) or (changes and not optin.changes)
    )
    if optin.tournament.is_archived and switching_on:
        return False
    if not reminders and not changes:
        opt_out(optin)
        return True
    optin.reminders, optin.changes = reminders, changes
    if not optin.active:  # they chose to switch it back on themselves
        forget_pending(optin)
        optin.opted_out_at = None
        optin.opted_in_at = timezone.now()
        optin.source, optin.recorded_by = Source.SELF, None
    optin.save()
    return True


def has_active_optin(tournament, email: str) -> bool:
    return NotificationOptIn.objects.filter(
        tournament=tournament, email__iexact=(email or "").strip(), opted_out_at__isnull=True
    ).exists()


def has_opted_out(tournament, email: str) -> bool:
    """An opt-in row exists for this address and was withdrawn (by them or a host)."""
    return NotificationOptIn.objects.filter(
        tournament=tournament, email__iexact=(email or "").strip(), opted_out_at__isnull=False
    ).exists()


def apply_host_choice(tournament, email: str, *, notify: bool, recorded_by, note: str) -> None:
    """A host ticked or unticked "Schedule emails" for an address (team contact or referee).

    Ticking records a host consent (who, when, how) and queues the one welcome mail; an
    address that is already opted in is left as it is. Unticking withdraws it.
    """
    if notify:
        if has_active_optin(tournament, email):
            return
        row, _ = record_optin(
            tournament, email, source=Source.HOST, recorded_by=recorded_by, note=note
        )
        queue_welcome(row)
        return
    existing = NotificationOptIn.objects.filter(tournament=tournament, email__iexact=email).first()
    if existing is not None:
        opt_out(existing)


def unactivated_referee_emails(tournament) -> list[str]:
    """Emails of active referees whose person has no account yet, who may be emailed.

    Never a disabled referee, nor one whose person was declined (or whose address is the
    account of a declined person here).
    """
    from core.people.models import Person
    from soccer.models import Referee

    emails = (
        Referee.objects.filter(tournament=tournament, active=True, person__user__isnull=True)
        .exclude(person__email="")
        .exclude(person__status=Person.Status.DECLINED)
        .values_list("person__email", flat=True)
    )
    rejected = {
        e.lower()
        for e in Person.objects.filter(
            tournament=tournament, status=Person.Status.DECLINED, user__isnull=False
        ).values_list("user__email", flat=True)
    }
    return sorted({e.lower() for e in emails} - rejected)


def new_unactivated_referee_emails(tournament) -> list[str]:
    """The addresses :func:`enroll_unactivated_referees` would add now (for the confirm page)."""
    return [
        email
        for email in unactivated_referee_emails(tournament)
        if not (has_active_optin(tournament, email) or has_opted_out(tournament, email))
    ]


def enroll_unactivated_referees(tournament, *, recorded_by=None) -> int:
    """With the tournament's setting on, opt the not-yet-activated referees in as a host would.

    An address that opted out stays out (it is not re-activated here); one that is in already
    is left as it is. Each new one gets the one welcome mail. Returns how many were added.
    """
    if not NotificationSettings.for_tournament(tournament).email_unactivated_referees:
        return 0
    added = 0
    for email in unactivated_referee_emails(tournament):
        if has_active_optin(tournament, email) or has_opted_out(tournament, email):
            continue
        row, _ = record_optin(
            tournament,
            email,
            source=Source.HOST,
            recorded_by=recorded_by,
            note="Referee without an account yet: tournament setting 'Also email referees who "
            "haven't activated their account yet'",
        )
        queue_welcome(row)
        added += 1
    return added


def _is_team_contact(optin: NotificationOptIn) -> bool:
    return TeamContact.objects.filter(
        team__league__tournament_id=optin.tournament_id, email__iexact=optin.email
    ).exists()


def _contact_teams_and_referee(optin: NotificationOptIn):
    """The teams this address is a contact of, and whether it is an active referee here."""
    teams = list(
        Team.objects.filter(
            league__tournament_id=optin.tournament_id, contacts__email__iexact=optin.email
        )
        .select_related("league")
        .distinct()
    )
    return teams, referees_at(optin.tournament, optin.email).exists()


def welcome_payload(optin: NotificationOptIn, tournament) -> dict:
    who = (
        "an organizer recorded your agreement"
        if optin.source != Source.SELF
        else "you asked for them"
    )
    lines = [
        f"You will get reminders and change notices about your matches by email, because {who}.",
        "You can stop them at any time with the link below; it needs no sign-in.",
    ]
    link = {
        "manage_path": f"/notify/{optin.manage_token}/",
        "link_label": "Change or stop these emails",
    }
    if not _is_team_contact(optin):
        # A referee or staff member: the schedule they are told about is behind a login.
        lines.insert(
            1,
            "To see your own schedule, sign in with this email address: you get a sign-in link "
            "by email, there is no password.",
        )
        link["link_path"] = reverse("accounts:login")
        link["link_label"] = "Sign in to see your schedule"
    return {"heading": "Schedule emails for " + tournament.name, "lines": lines, **link}


def has_published_anything(tournament_id) -> bool:
    """A match or a team event of the tournament is published (the welcome-mail trigger)."""
    from core.models import TeamEvent
    from core.visibility import Visibility
    from soccer.models import Match

    return (
        Match.objects.filter(
            stage__league__tournament_id=tournament_id, visibility=Visibility.PUBLISHED
        ).exists()
        or TeamEvent.objects.filter(
            tournament_id=tournament_id, published_at__isnull=False
        ).exists()
    )


def _welcome_key(optin: NotificationOptIn) -> str:
    return f"welcome:{optin.pk}:{optin.opted_in_at:%s}"


def queue_welcome(optin: NotificationOptIn, *, force: bool = False) -> OutboundEmail | None:
    """Queue the one welcome mail of a host-recorded opt-in; ``None`` if not due or queued.

    Not due until something is published, unless ``force`` (the host's manual send)."""
    if optin.source == Source.SELF or not optin.active:
        return None
    conf = NotificationSettings.objects.filter(tournament_id=optin.tournament_id).first()
    if conf is None or not conf.enabled:
        return None  # sent when notifications are switched on (queue_pending_welcomes)
    if not force and not has_published_anything(optin.tournament_id):
        return None  # sent at the first publish (queue_pending_welcomes)
    return _create_welcome(optin)


def _create_welcome(optin: NotificationOptIn) -> OutboundEmail | None:
    """The row of a welcome mail that is due; ``None`` if there is one already."""
    # Team-scoped like every notification: committees see the welcome mail of their contacts.
    teams, is_referee = _contact_teams_and_referee(optin)
    sport, team_name = OutboundEmail.sport_and_name(teams, for_referee=is_referee)
    delivery, created = OutboundEmail.objects.get_or_create(
        dedupe_key=_welcome_key(optin),
        defaults={
            "tournament_id": optin.tournament_id,
            "to_email": optin.email,
            "kind": OutboundEmail.Kind.WELCOME,
            "team": teams[0] if len(teams) == 1 else None,
            "sport": sport,
            "team_name": team_name,
            "for_referee": is_referee,
            "send_after": timezone.now(),
            "subject": f"Schedule emails for {optin.tournament.name}",
            "payload": {
                **welcome_payload(optin, optin.tournament),
                "recipient_sports": {team.league.league_type: True for team in teams},
            },
        },
    )
    if created and teams:
        delivery.teams.set(teams)
    return delivery if created else None


def queue_pending_welcomes(tournament) -> None:
    """At enabling and at a publish: the welcome mails of every active host-recorded opt-in
    that has none yet (each is queued once, whatever the number of calls)."""
    if not (
        NotificationSettings.objects.filter(tournament=tournament, enabled=True).exists()
        and has_published_anything(tournament.pk)
    ):
        return
    waiting = {
        _welcome_key(optin): optin
        for optin in NotificationOptIn.objects.filter(
            tournament=tournament, opted_out_at__isnull=True
        )
        .exclude(source=Source.SELF)
        .select_related("tournament")
    }
    # A publish calls this every time, and nearly always every welcome is queued already.
    queued = OutboundEmail.objects.filter(dedupe_key__in=list(waiting)).values_list(
        "dedupe_key", flat=True
    )
    for key in queued:
        del waiting[key]
    for optin in waiting.values():
        _create_welcome(optin)


def welcome_candidates(tournament) -> list[tuple[NotificationOptIn, bool]]:
    """``(opt-in, welcome already queued or sent)`` for each active host-recorded address."""
    rows = list(
        NotificationOptIn.objects.filter(tournament=tournament, opted_out_at__isnull=True)
        .exclude(source=Source.SELF)
        .order_by("email")
    )
    # Any consent of the opt-in counts, so match its id and not the whole ``_welcome_key``.
    sent = {
        int(key.split(":")[1])
        for key in OutboundEmail.objects.filter(
            tournament=tournament,
            kind=OutboundEmail.Kind.WELCOME,
            dedupe_key__startswith="welcome:",
        ).values_list("dedupe_key", flat=True)
    }
    return [(row, row.pk in sent) for row in rows]


def send_welcomes(tournament, optin_ids) -> int:
    """The host's manual "Send welcome email": the chosen opt-ins (``None``: every one not yet
    sent). Needs notifications switched on. Returns how many mails were queued."""
    count = 0
    for optin, sent in welcome_candidates(tournament):
        if sent or (optin_ids is not None and optin.pk not in optin_ids):
            continue
        count += queue_welcome(optin, force=True) is not None
    return count


def own_toggle(user, tournament) -> dict | None:
    """The self-service switch shown to a contact or referee, or ``None`` when not offered
    (archived, or notifications are off for this tournament)."""
    if tournament.is_archived:
        return None
    conf = NotificationSettings.objects.filter(tournament=tournament, enabled=True).first()
    if conf is None:
        return None
    optin = NotificationOptIn.objects.filter(
        tournament=tournament, email__iexact=user.email, channel="email"
    ).first()
    return {
        "active": bool(optin and optin.active),
        "post_url": reverse("tournament:my_notifications", kwargs={"slug": tournament.slug}),
    }
