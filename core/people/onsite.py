"""On site (Shape 6): the check-in points, checking volunteers in, food vouchers and the
caterer's counts.

Check-in points follow the site library pattern of the scoring graphs (#665): a point without a
tournament is one of the site's defaults, bundled in code (:data:`BUNDLED`) and loaded into an
empty list; a tournament gets a copy of each (``source`` names it) the first time its organizers
turn check-in on (``core.forms.application_rules``), then renames, adds and deletes its own.
Changing the site's list later changes no tournament's copy.

The desk (:func:`desk_rows`, Everyone's On site layout) lists the tournament's accepted
volunteers for one day: where they were checked in, whether they arrived at all, their voucher of
the day (only after the registration desk, :func:`registration_desk`), and whether they said
they would help that day (a volunteer checked in outside their stated times
is checked in all the same, with a warning). From the day after the first tournament day a
volunteer who never arrived is offered for "Did not show up" (``core.people.retract``); nobody
is ever marked by itself.

The callers hold the tournament lock (``core.archive.lock_tournament``) for every write.
"""

import datetime
from collections import Counter
from dataclasses import dataclass

from django.db import IntegrityError, transaction
from django.db.models import Max
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import ngettext

from core.calendar.hours import day_label, tournament_days
from core.models.hours import tournament_tz
from core.people.availability import day_picks, whole_day_hours
from core.people.models import Person
from core.people.onsite_models import Checkin, CheckinPoint, VoucherIssue
from core.people.retract import ONSITE_WORK, deletable_application_ids, helped

#: The site's default points while its list is empty: (name, checked in each day). Stored names.
BUNDLED = (("Arrival", False), ("Each day", True), ("Referee training", False))  # not translated

#: Why a check-in is outside the volunteer's stated times (:func:`outside_stated`): keys, which
#: :func:`check_in` says in the reader's language.
DAY_NOT_STATED = "is not one of their stated days"  # not translated
HOURS_OUTSIDE = "is outside the hours they stated"  # not translated


class OnsiteRefused(Exception):
    """A check-in or voucher that cannot be recorded; the message says why."""


def site_points():
    return CheckinPoint.objects.filter(tournament=None)


def next_position(points) -> int:
    top = points.aggregate(top=Max("position"))["top"]
    return 0 if top is None else top + 1


def load_bundled() -> int:
    """Add each bundled point the site's list lacks (by name); returns how many were added. A
    default another request added meanwhile is skipped (the site's names are unique)."""
    have = set(site_points().values_list("name", flat=True))
    position = next_position(site_points())
    added = 0
    for name, daily in BUNDLED:
        if name in have:
            continue
        try:
            with transaction.atomic():
                CheckinPoint.objects.create(name=name, daily=daily, position=position + added)
        except IntegrityError:
            continue
        added += 1
    return added


def copy_site_points(tournament) -> int:
    """Give ``tournament`` a copy of each of the site's points (the bundled ones while the site
    has none), unless it has points of its own already. Returns how many were copied."""
    if tournament.checkin_points.exists():
        return 0
    if not site_points().exists():
        load_bundled()
    rows = list(site_points())
    for row in rows:
        CheckinPoint.objects.create(
            tournament=tournament,
            source=row,
            name=row.name,
            daily=row.daily,
            position=row.position,
        )
    return len(rows)


def local_today(tournament, now=None) -> datetime.date:
    return timezone.localdate(now, timezone=tournament_tz(tournament))


def pick_day(tournament, value: str | None) -> datetime.date:
    """The tournament day ``value`` names (``YYYY-MM-DD``); else today while the tournament runs,
    its first day before it and its last day after it."""
    days = tournament_days(tournament)
    try:
        day = datetime.date.fromisoformat(value or "")
    except ValueError:
        day = None
    if day in days:
        return day
    return min(max(local_today(tournament), days[0]), days[-1])


def no_show_offered(tournament, now=None) -> bool:
    """Whether the desk offers "Did not show up" for those who never arrived: from the day after
    the first tournament day, while check-in is on."""
    return tournament.checkin_enabled and local_today(tournament, now) > tournament.start_date


def stated_hours(picks, day) -> tuple[bool | None, str]:
    """Whether the volunteer said they help on ``day`` (``None``: they stated no days) and, for
    part of the day, the hours (``"10:00-14:00"``)."""
    if not picks:
        return None, ""
    if day not in picks:
        return False, ""
    times = picks[day]
    return True, "" if times is None else f"{times[0]:%H:%M}-{times[1]:%H:%M}"


def outside_stated(person, day, now=None) -> str:
    """Why checking ``person`` in on ``day`` (at ``now``, for today) falls outside the days and
    hours they stated: :data:`DAY_NOT_STATED` or :data:`HOURS_OUTSIDE`; ``""`` when it does not.
    Someone who stated no days is never outside."""
    picks = day_picks(person)
    expected, _hours = stated_hours(picks, day)
    if expected is None:
        return ""
    if not expected:
        return DAY_NOT_STATED
    times = picks[day]
    tournament = person.tournament
    if times is None or day != local_today(tournament, now):
        return ""
    clock = timezone.localtime(now, tournament_tz(tournament)).time()
    return "" if times[0] <= clock <= times[1] else HOURS_OUTSIDE


def registration_desk(tournament):
    """The registration desk: the tournament's first check-in point while check-in is on. The
    food voucher requires check-in there (on the day, for a daily point). Only turning
    check-in off waives this requirement; an empty list of points does not."""
    if not tournament.checkin_enabled:
        return None
    return tournament.checkin_points.first()


def points_of_day(tournament, day) -> list:
    """The check-in points the desk shows on ``day``: all while check-in is on, but a point with
    its own day only on that day."""
    if not tournament.checkin_enabled:
        return []
    return [p for p in tournament.checkin_points.all() if p.day in (None, day)]


def _checkins_at(point, person, day):
    """``person``'s check-in at ``point`` that counts on ``day``: that day's at a daily point,
    else the one ever recorded."""
    found = point.checkins.filter(person=person)
    return found.filter(day=day) if point.daily else found


@dataclass
class DeskRow:
    person: Person
    cells: list  # (point, its Checkin or None) per point of the day, in the points' order
    arrived: bool  # checked in at any point
    voucher: VoucherIssue | None  # of the day
    voucher_offered: bool  # checked in at the registration desk, or check-in is off
    expected: bool | None  # stated they help that day; None: stated no days
    hours: str  # their hours that day when they help part of it


def no_show_ids(tournament, rows, now=None) -> set[int]:
    """The volunteers of ``rows`` the desk offers "Did not show up" for (:func:`no_show_offered`):
    who never arrived and whose application may be deleted. Only they are checked."""
    if not no_show_offered(tournament, now):
        return set()
    return deletable_application_ids(row.person for row in rows if not row.arrived)


def desk_rows(tournament, points, day, *, desk) -> list[DeskRow]:
    """Every accepted volunteer of ``tournament`` on ``day``, by last name, with a cell per point
    of ``points`` (:func:`points_of_day`)."""
    people = list(
        Person.objects.filter(tournament=tournament, status=Person.Status.APPROVED)
        .prefetch_related("availability")
        .order_by("last_name", "first_name", "pk")
    )
    checkins = list(
        Checkin.objects.filter(person__tournament=tournament).select_related("by").order_by("at")
    )
    arrived = {c.person_id for c in checkins}
    # The registration desk may have a day of its own and not be in points.
    daily = {point.pk for point in (*points, desk) if point is not None and point.daily}
    here = {}  # (point pk, person pk) -> Checkin
    for checkin in checkins:
        if checkin.point_id not in daily or checkin.day == day:
            here.setdefault((checkin.point_id, checkin.person_id), checkin)
    vouchers = {
        v.person_id: v
        for v in VoucherIssue.objects.filter(person__tournament=tournament, day=day).select_related(
            "by"
        )
    }
    whole = whole_day_hours(tournament)
    rows = []
    for person in people:
        person.tournament = tournament
        expected, hours = stated_hours(day_picks(person, whole=whole), day)
        rows.append(
            DeskRow(
                person=person,
                cells=[(point, here.get((point.pk, person.pk))) for point in points],
                arrived=person.pk in arrived,
                voucher=vouchers.get(person.pk),
                voucher_offered=not tournament.checkin_enabled
                or (desk is not None and (desk.pk, person.pk) in here),
                expected=expected,
                hours=hours,
            )
        )
    return rows


def _usable(point) -> None:
    """A point of the tournament while check-in is on; else there is none to pick."""
    if point is None or not point.tournament.checkin_enabled:
        raise OnsiteRefused(_("Pick a check-in point first."))


def check_in(point, person, day, by) -> str:
    """Check ``person`` in at ``point`` (on its own day, if it has one); returns a warning when
    that is outside their stated times, else ``""``."""
    _usable(point)
    day = point.day or day
    if found := _checkins_at(point, person, day).first():
        raise OnsiteRefused(
            _("%(name)s was checked in at %(point)s on %(day)s already.")
            % {"name": person.full_name, "point": point.name, "day": day_label(found.day)}
        )
    Checkin.objects.create(point=point, person=person, day=day, by=by)
    if reason := outside_stated(person, day):
        if reason == HOURS_OUTSIDE:
            text = _("%(name)s is checked in, but now is outside the hours they stated.")
        else:
            text = _("%(name)s is checked in, but %(day)s is not one of their stated days.")
        return text % {"name": person.full_name, "day": day_label(day)}
    return ""


def undo_check_in(point, person, day) -> bool:
    _usable(point)
    return _checkins_at(point, person, day).delete()[0] > 0


def _vouchers_on(person) -> None:
    if not person.tournament.vouchers_enabled:
        raise OnsiteRefused(_("Food vouchers are off for this tournament."))


def give_voucher(person, day, by) -> None:
    """Give ``person`` the voucher of ``day``, after registration if check-in is enabled."""
    _vouchers_on(person)
    if VoucherIssue.objects.filter(person=person, day=day).exists():
        raise OnsiteRefused(
            _("%(name)s has the voucher of %(day)s already.")
            % {"name": person.full_name, "day": day_label(day)}
        )
    desk = registration_desk(person.tournament)
    if person.tournament.checkin_enabled and desk is None:
        raise OnsiteRefused(
            _("Add a check-in point and check the volunteer in before giving a voucher.")
        )
    if desk is not None and not _checkins_at(desk, person, day).exists():
        raise OnsiteRefused(
            _("%(name)s is not checked in at %(point)s yet: the voucher comes after.")
            % {"name": person.full_name, "point": desk.name}
        )
    VoucherIssue.objects.create(person=person, day=day, by=by)


def take_voucher_back(person, day) -> bool:
    _vouchers_on(person)
    return VoucherIssue.objects.filter(person=person, day=day).delete()[0] > 0


def delete_point(point) -> None:
    """Delete ``point``, unless volunteers were checked in at it: those records stay."""
    if used := point.checkins.count():
        raise OnsiteRefused(
            ngettext(
                "%(point)s has %(count)s check-in, so it stays.",
                "%(point)s has %(count)s check-ins, so it stays.",
                used,
            )
            % {"point": point.name, "count": used}
        )
    point.delete()


def onsite_delete_refusal(person) -> str | None:
    """Why deleting ``person`` from People is refused: a check-in or a food voucher recorded
    under their name (a record of the tournament); None when there is none."""
    work = [what for what in helped(person) if what in ONSITE_WORK]
    if not work:
        return None
    if len(work) > 1:
        text = _(
            "%(name)s was checked in on site and collected a food voucher, so they cannot be "
            "deleted. Take those back on the On site desk first."
        )
    elif work == [ONSITE_WORK[0]]:
        text = _(
            "%(name)s was checked in on site, so they cannot be deleted. Take those back on the "
            "On site desk first."
        )
    else:
        text = _(
            "%(name)s collected a food voucher, so they cannot be deleted. Take those back on "
            "the On site desk first."
        )
    return text % {"name": person.full_name}


def dietary_entries(text) -> list[str]:
    """The entries of a dietary text, separated by commas or lines, each once in any case."""
    entries = (" ".join(part.split()) for part in (text or "").replace("\n", ",").split(","))
    found = {}
    for entry in entries:
        if entry:
            found.setdefault(entry.casefold(), entry)
    return list(found.values())


def catering_counts(tournament) -> tuple[list[tuple[str, int]], list[tuple[str, int]], int, int]:
    """For the caterer, without names: each dietary requirement the accepted volunteers stated
    with its count (most first), their own entries the same way (one row for all of a volunteer's
    entries, so "nut allergy, not even traces" stays together; alike in any case count together),
    how many stated any and how many are accepted."""
    rows = Person.objects.filter(tournament=tournament, status=Person.Status.APPROVED).values_list(
        "dietary", "dietary_note"
    )
    labels = dict(Person.Diet.choices)
    counts, own, spelled, stated, total = Counter(), Counter(), {}, 0, 0
    for picked, note in rows:
        total += 1
        known = [value for value in picked or [] if value in labels]
        counts.update(known)
        entry = " ".join(note.split())
        if entry:
            own[entry.casefold()] += 1
            spelled.setdefault(entry.casefold(), entry)
        stated += bool(known or entry)
    ordered = sorted(counts.items(), key=lambda item: (-item[1], labels[item[0]]))
    entered = sorted(own.items(), key=lambda item: (-item[1], item[0]))
    return (
        [(labels[key], n) for key, n in ordered],
        [(spelled[key], n) for key, n in entered],
        stated,
        total,
    )
