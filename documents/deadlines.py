"""Hand-in deadlines and their zone.

A deadline is one instant. The host reads and writes it in a zone: ``"aoe"`` ("Anywhere on
Earth", UTC-12, so a deadline of "23:59 on the 7th" is met by every team while it is still the
7th somewhere), any IANA zone such as ``"Europe/Berlin"``, or blank for the tournament's own
zone. ``Document.deadline_zone`` remembers which one the host used, and every display
names it. A viewer whose own zone differs also gets their local reading, added in the browser
(``static/js/deadline_local.js``) from the ``data-deadline`` instant."""

from datetime import UTC, datetime, time, timedelta, timezone
from functools import cache
from zoneinfo import ZoneInfo, available_timezones

from django.utils import timezone as dj_timezone
from django.utils.formats import date_format
from django.utils.html import format_html
from django.utils.translation import gettext, gettext_lazy, pgettext

from core.models import tournament_tz

#: Anywhere on Earth: UTC-12.
AOE = timezone(timedelta(hours=-12), "AoE")  # not translated
AOE_LABEL = "AoE"  # not translated
AOE_VALUE = "aoe"
#: The AoE entry of every zone list: ``(value, label)``.
AOE_CHOICE = (AOE_VALUE, gettext_lazy("Anywhere on Earth (UTC-12)"))
#: The tooltip of an AoE deadline; the page script adds the viewer's own reading to it.
AOE_HELP = gettext_lazy(
    "AoE is Anywhere on Earth (UTC-12): the deadline passes once every place on Earth has "
    "reached that date and time."
)


@cache
def _all_zones() -> tuple[str, ...]:
    """Every IANA zone name, sorted; the tz database is scanned once."""
    return tuple(sorted(available_timezones()))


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


def tournament_zone_choice(tournament) -> tuple[str, str]:
    own = tournament_tz(tournament).key
    return (own, gettext("Tournament zone (%(zone)s)") % {"zone": own})


def zone_choices(tournament) -> list[tuple[str, str]]:
    """The zone list: Anywhere on Earth first, the tournament's zone second, then every zone
    (the pick list is searchable by typing)."""
    own = tournament_tz(tournament).key
    return [
        AOE_CHOICE,
        tournament_zone_choice(tournament),
        *((name, name) for name in _all_zones() if name != own),
    ]


def zone_regions(skip="") -> list[tuple[str, list[tuple[str, str]]]]:
    """Every IANA zone under its region (Europe, America, ...) as Django grouped choices, so the
    long list renders as ``<optgroup>``s."""
    regions: dict[str, list[tuple[str, str]]] = {}
    for name in _all_zones():
        if name != skip:
            region = name.split("/")[0] if "/" in name else gettext("Other")
            regions.setdefault(region, []).append((name, name))
    return list(regions.items())


def is_zone(zone) -> bool:
    """Whether ``zone`` is a value of the zone list: AoE or an IANA name."""
    return zone == AOE_VALUE or zone in _all_zones()


def stored_zone(zone, tournament) -> str:
    """The zone value to store: blank for the tournament's own zone."""
    return "" if zone == tournament_tz(tournament).key else zone


def deadline_date(config, tournament) -> str:
    """The item's deadline as a ``YYYY-MM-DD`` date in the zone it was set in ("" for none)."""
    if not config.default_deadline:
        return ""
    local = dj_timezone.localtime(
        config.default_deadline, zone_tz(config.deadline_zone, tournament)
    )
    return f"{local:%Y-%m-%d}"


def local_deadline(date_text, time_text, zone, tournament):
    """The aware datetime for a posted date and time read in ``zone``; ``None`` when unreadable."""
    try:
        naive = datetime.strptime(f"{date_text} {time_text or '23:59'}", "%Y-%m-%d %H:%M")
    except ValueError:
        return None
    return naive.replace(tzinfo=zone_tz(stored_zone(zone, tournament), tournament))


def zone_groups(tournament) -> list:
    """``zone_choices`` grouped by region: the two leading choices stay plain."""
    own = tournament_tz(tournament).key
    return [*zone_choices(tournament)[:2], *zone_regions(skip=own)]


def deadline_text(deadline, zone, tournament) -> str:
    """``Fri 7 Nov 23:59 AoE`` (or ``... Europe/Berlin``): the deadline in the zone it was set in."""
    local = dj_timezone.localtime(deadline, zone_tz(zone, tournament))
    # The zone follows the date and time.
    written = date_format(local, pgettext("date format", "D j M H:i"))
    return f"{written} {zone_label(zone, tournament)}"


def deadline_html(deadline, zone, tournament):
    """The deadline as a span the page script extends with the viewer's local reading; an AoE
    deadline explains AoE in its tooltip."""
    if not deadline:
        return ""
    offset = dj_timezone.localtime(deadline, zone_tz(zone, tournament)).utcoffset()
    return format_html(
        '<span class="deadline" data-deadline="{}" data-zone-offset="{}"{}>{}</span>',
        deadline.isoformat(),
        int(offset.total_seconds() // 60),
        format_html(' title="{}"', AOE_HELP) if zone == AOE_VALUE else "",
        deadline_text(deadline, zone, tournament),
    )


def deadline_shortcuts(tournament) -> list[dict]:
    """The deadline buttons of an item: ``[{"key", "label", "value", "zone", "past"}]``. Both give
    23:59 "Anywhere on Earth" (UTC-12) on the day: ``value`` is that wall time as a
    ``datetime-local`` string and ``zone`` is ``"aoe"``, so a hand-in made any time on the day is
    on time for every team. "First day of the tournament" is its first day, "Three weeks before"
    the day 21 days earlier. ``past``: that moment has already gone by."""
    first_day = tournament.start_date
    three_weeks_before = first_day - timedelta(weeks=3)
    now = datetime.now(UTC)

    def past(day):
        return datetime.combine(day, time(23, 59), tzinfo=AOE) < now

    return [
        {
            "key": "first_day",
            "label": gettext("First day of the tournament"),
            "value": f"{first_day:%Y-%m-%d}T23:59",
            "zone": "aoe",
            "past": past(first_day),
        },
        {
            "key": "three_weeks_before",
            "label": gettext("Three weeks before"),
            "value": f"{three_weeks_before:%Y-%m-%d}T23:59",
            "zone": "aoe",
            "past": past(three_weeks_before),
        },
    ]


def team_deadline_texts(teams, tournament) -> dict:
    """``{team pk: text}``, the ``${deadline}`` of a hand-in message for each of ``teams``: the
    earliest deadline (the team's own extension counts) among the documents the team still
    has to hand in (never submitted, or changed since), in the zone it was set in; a fallback
    when none has one. Four queries however many teams."""
    from django.db.models import OuterRef, Prefetch, Subquery

    from documents.models import Document, Submission, SubmissionVersion

    teams = list(teams)
    configs: dict = {}
    for config in Document.objects.filter(league_id__in={t.league_id for t in teams}).on():
        configs.setdefault(config.league_id, []).append(config)
    drafts = {
        (s.team_id, s.document_id): s
        for s in Submission.objects.filter(
            team__in=teams, document__in=[c for cs in configs.values() for c in cs]
        ).prefetch_related(
            "files",
            Prefetch(
                "versions",
                queryset=SubmissionVersion.objects.filter(
                    pk=Subquery(
                        SubmissionVersion.objects.filter(submission=OuterRef("submission"))
                        .order_by("-saved_at", "-pk")
                        .values("pk")[:1]
                    )
                ),
            ),
        )
    }
    result = {}
    for team in teams:
        open_deadlines = []
        for config in configs.get(team.league_id, []):
            submission = drafts.get((team.pk, config.pk)) or Submission(team=team, document=config)
            if submission.submitted_at is not None and not submission.has_unsubmitted_changes():
                continue
            if deadline := submission.effective_deadline(config):
                open_deadlines.append((deadline, config))
        if not open_deadlines:
            result[team.pk] = gettext("the date the organizers gave you")
            continue
        deadline, config = min(open_deadlines, key=lambda pair: pair[0])
        result[team.pk] = deadline_text(deadline, config.deadline_zone, tournament)
    return result


def team_deadline_text(team, tournament) -> str:
    """``team_deadline_texts`` for one team."""
    return team_deadline_texts([team], tournament)[team.pk]
