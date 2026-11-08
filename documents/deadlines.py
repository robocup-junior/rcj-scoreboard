"""Hand-in deadlines and their zone (P-M13', FA-2 a, U-ZONE-LABEL).

A deadline is one instant. The host reads and writes it in a zone: ``"aoe"`` ("Anywhere on
Earth", UTC-12, so a deadline of "23:59 on the 7th" is met by every team while it is still the
7th somewhere), any IANA zone such as ``"Europe/Berlin"``, or blank for the tournament's own
zone. ``Document.deadline_zone`` remembers which one the host used, and every display
names it. A viewer whose own zone differs also gets their local reading, added in the browser
(``static/js/deadline_local.js``) from the ``data-deadline`` instant."""

from datetime import timedelta, timezone
from zoneinfo import ZoneInfo, available_timezones

from django.utils import timezone as dj_timezone
from django.utils.html import format_html

from core.models import tournament_tz

#: Anywhere on Earth: UTC-12.
AOE = timezone(timedelta(hours=-12), "AoE")
AOE_LABEL = "AoE"
AOE_VALUE = "aoe"


def zone_tz(zone, tournament):
    """The tzinfo of a stored zone value (``"aoe"``, an IANA name, or blank = the tournament's)."""
    if zone == AOE_VALUE:
        return AOE
    if zone:
        try:
            return ZoneInfo(zone)
        except KeyError, ValueError, OSError:
            pass
    return tournament_tz(tournament)


def zone_label(zone, tournament) -> str:
    if zone == AOE_VALUE:
        return AOE_LABEL
    return zone or tournament.timezone


def zone_choices(tournament) -> list[tuple[str, str]]:
    """The zone list: Anywhere on Earth first, the tournament's zone second, then every zone
    (the pick list is searchable by typing)."""
    own = tournament_tz(tournament).key
    return [
        (AOE_VALUE, "Anywhere on Earth (UTC-12)"),
        (own, f"Tournament zone ({own})"),
        *((name, name) for name in sorted(available_timezones()) if name != own),
    ]


def zone_regions(skip="") -> list[tuple[str, list[tuple[str, str]]]]:
    """Every IANA zone under its region (Europe, America, ...) as Django grouped choices, so the
    long list renders as ``<optgroup>``s."""
    regions: dict[str, list[tuple[str, str]]] = {}
    for name in sorted(available_timezones()):
        if name != skip:
            regions.setdefault(name.split("/")[0] if "/" in name else "Other", []).append(
                (name, name)
            )
    return list(regions.items())


def zone_groups(tournament) -> list:
    """``zone_choices`` grouped by region: the two leading choices stay plain."""
    own = tournament_tz(tournament).key
    return [*zone_choices(tournament)[:2], *zone_regions(skip=own)]


def deadline_text(deadline, zone, tournament) -> str:
    """``Fri 7 Nov 23:59 AoE`` (or ``... Europe/Berlin``): the deadline in the zone it was set in."""
    local = dj_timezone.localtime(deadline, zone_tz(zone, tournament))
    return f"{local:%a} {local.day} {local:%b %H:%M} {zone_label(zone, tournament)}"


def team_deadline_text(team, tournament) -> str:
    """``${deadline}`` of the hand-in mails: the earliest deadline of the team's documents that
    are on, in the zone it was set in; a plain sentence part when none has one."""
    from documents.models import items_for_team

    configs = [c for c in items_for_team(team, on=True) if c.default_deadline]
    if not configs:
        return "the date the organizers gave you"
    earliest = min(configs, key=lambda c: c.default_deadline)
    return deadline_text(earliest.default_deadline, earliest.deadline_zone, tournament)


def deadline_html(deadline, zone, tournament):
    """The deadline as a span the page script extends with the viewer's local reading."""
    if not deadline:
        return ""
    offset = dj_timezone.localtime(deadline, zone_tz(zone, tournament)).utcoffset()
    return format_html(
        '<span class="deadline" data-deadline="{}" data-zone-offset="{}">{}</span>',
        deadline.isoformat(),
        int(offset.total_seconds() // 60),
        deadline_text(deadline, zone, tournament),
    )


def deadline_shortcuts(tournament) -> list[dict]:
    """The deadline buttons of an item: ``[{"key", "label", "value", "zone", "past"}]``. Both give
    23:59 "Anywhere on Earth" (UTC-12) on the day: ``value`` is that wall time as a
    ``datetime-local`` string and ``zone`` is ``"aoe"``, so a hand-in made any time on the day is
    on time for every team. "First day of the tournament" is its first day, "Two weeks before"
    the day 14 days earlier. ``past``: that moment has already gone by."""
    from datetime import UTC, datetime, time, timedelta, timezone

    aoe = timezone(timedelta(hours=-12))
    first_day = tournament.start_date
    two_weeks_before = first_day - timedelta(days=14)
    now = datetime.now(UTC)

    def past(day):
        return datetime.combine(day, time(23, 59), tzinfo=aoe) < now

    return [
        {
            "key": "first_day",
            "label": "First day of the tournament",
            "value": f"{first_day:%Y-%m-%d}T23:59",
            "zone": "aoe",
            "past": past(first_day),
        },
        {
            "key": "two_weeks_before",
            "label": "Two weeks before",
            "value": f"{two_weeks_before:%Y-%m-%d}T23:59",
            "zone": "aoe",
            "past": past(two_weeks_before),
        },
    ]
