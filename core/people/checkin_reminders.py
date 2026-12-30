"""The check-in reminders to accepted volunteers, while check-in is on: one the day before their
first tournament day (``Tournament.checkin_reminder_before``), and one on each tournament day they
said they help while they are not checked in at the registration desk, nor anywhere that day
(``checkin_reminder_at``). Each goes out once per person and day. Someone who stated no days gets
none: nobody knows when they come. Nobody checks in on a set-up or tear-down day, so no reminder is
about one: who helps to set up gets the first the day before their first tournament day.
"""

import datetime
from functools import partial

from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext

from core.calendar.hours import tournament_days
from core.mail.models import OutboundEmail
from core.mail.volunteer_texts import Purpose, queue, volunteer_mail
from core.models.hours import tournament_tz
from core.people.availability import day_picks, whole_day_hours
from core.people.models import Person
from core.people.onsite import registration_desk
from core.people.onsite_models import Checkin
from core.people.registration import day_words

#: No reminder of tomorrow goes out before this time.
MORNING = datetime.time(9)
#: How long after their own start a volunteer has to check in before the reminder of the day.
GRACE = datetime.timedelta(minutes=30)


def _when(tournament, times) -> str:
    """The time to check in: the volunteer's own start, else the start of the day."""
    if times is None:
        return gettext("at the start of the day")
    return gettext("from %(time)s (%(zone)s)") % {
        "time": f"{times[0]:%H:%M}",
        "zone": tournament.timezone,
    }


def _missing_due(tournament, times, whole, local) -> bool:
    """Whether the reminder of the day is due at ``local``, for a volunteer who helps from
    ``times[0]`` to ``times[1]`` (None: the whole day, ``whole``)."""
    at, clock = tournament.checkin_reminder_at, local.time()
    if times is not None:
        late = datetime.datetime.combine(local.date(), times[0]) + GRACE
        if late.date() > local.date():
            return False
        at = max(at, late.time())
    until = times or whole
    return at <= clock and (until is None or clock <= until[1])


def remind_due(tournament, now) -> int:
    """Queue the reminders due at ``now``; returns how many were queued."""
    desk = registration_desk(tournament)
    before, at = tournament.checkin_reminder_before, tournament.checkin_reminder_at
    if desk is None or not (before or at):
        return 0
    local = timezone.localtime(now, tournament_tz(tournament))
    today, tomorrow = local.date(), local.date() + datetime.timedelta(days=1)
    days = set(tournament_days(tournament))
    opens = {desk.day} if desk.day else days  # a desk with its own day checks in on that one
    before = before and tomorrow in days & opens and local.time() >= MORNING
    missing = at is not None and today in days & opens
    if not (before or missing):
        return 0
    seen = Checkin.objects.filter(point=desk)
    if desk.daily:
        seen = seen.filter(day=today)
    people = (
        Person.objects.filter(tournament=tournament, status=Person.Status.APPROVED)
        .exclude(pk__in=seen.values("person"))
        .select_related("user")
        .prefetch_related("availability")
    )
    midnight = datetime.datetime.combine(today, datetime.time(), tzinfo=local.tzinfo)
    here = set(  # today, also where the check-in counts for another day
        Checkin.objects.filter(person__tournament=tournament)
        .filter(Q(day=today) | Q(at__gte=midnight, at__lte=now))
        .values_list("person", flat=True)
    )
    whole = whole_day_hours(tournament)
    due = {}  # dedupe key -> (person, purpose, day, their hours that day)
    for person in people:
        person.tournament = tournament
        picks = {d: t for d, t in day_picks(person, whole=whole).items() if d in days}
        if before and picks and min(picks) == tomorrow:
            key = f"checkin-tomorrow:{person.pk}:{tomorrow}"
            due[key] = (person, Purpose.CHECKIN_TOMORROW, tomorrow, picks[tomorrow])
        asks = missing and today in picks and person.pk not in here
        if asks and _missing_due(tournament, picks[today], whole, local):
            key = f"checkin-missing:{person.pk}:{today}"
            due[key] = (person, Purpose.CHECKIN_MISSING, today, picks[today])
    sent = OutboundEmail.objects.filter(dedupe_key__in=due).values_list("dedupe_key", flat=True)
    for key in list(sent):
        del due[key]
    return sum(
        queue(
            volunteer_mail(
                tournament,
                purpose,
                reader=person,
                applicant=person,
                dedupe_key=key,
                place=desk.name,
                dates=partial(day_words, day),
                check_in=partial(_when, tournament, times),
            )
        )
        for key, (person, purpose, day, times) in due.items()
    )
