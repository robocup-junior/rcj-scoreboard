"""Soccer matches as schedule entries (``core.calendar.entries``): what teams and the public see of
them, the Swiss rounds planned ahead, and a referee's own matches in their calendar feed."""

from __future__ import annotations

from django.db.models import Q
from django.utils import timezone

from core.calendar.entries import ScheduleEntry
from core.ical.export import ExportItem
from core.models import StageEntry, StageRound, tournament_tz
from core.teams.schedule import TeamAppointment
from core.visibility import Visibility
from soccer.models import Match
from soccer.publish.snapshot import published_view
from soccer.schedule.timing import effective_match_duration


def entry(match) -> ScheduleEntry:
    """``match`` with the values it holds: lay the published ones over it first
    (``soccer.publish.snapshot.published_view``) for anyone but staff."""
    stage = match.stage
    abbrev = stage.league.abbrev
    group_key, group = f"s{stage.pk}", f"{abbrev} {stage.name}"  # a knockout, a round robin
    if match.stage_round_id is not None:
        group_key += f"-r{match.stage_round_id}"
        group += f" R{match.stage_round.index}"
    home, away = match.public_home_label, match.public_away_label
    # published_view shows no result a published pairing did not play.
    reported = match.status in Match.REPORTED_STATUSES and match.home_goals is not None
    return ScheduleEntry(
        kind="match",
        pk=match.pk,
        code=match.code,
        title="Soccer",
        summary=f"Soccer: {home} v {away} ({abbrev})",
        stage=stage,
        group_key=group_key,
        group=group,
        round=f"Match {match.sequence}",
        home=home,
        away=away,
        home_team_id=match.home_team_id,
        away_team_id=match.away_team_id,
        start=match.scheduled_start,
        length=effective_match_duration(match),
        field=match.field,
        done=match.status in Match.TERMINAL_STATUSES,
        cancelled=match.status == Match.Status.CANCELLED,
        result=f"{match.home_goals} : {match.away_goals}" if reported else "",
    )


def published(leagues, team) -> list[ScheduleEntry]:
    """The published matches as published: teams, the public pages, the calendar feeds and the team
    calendar read the published snapshot, not the working values, which staff may be rearranging.
    Internal matches are for staff."""
    rows = Match.objects.published().filter(is_bye=False)
    if team is None:
        rows = rows.filter(stage__league__in=leagues)
    else:
        # The JSON lookups pre-select the matches whose snapshot names the team.
        rows = rows.filter(
            Q(published_snapshot__home_team=team.pk)
            | Q(published_snapshot__away_team=team.pk)
            | Q(published_snapshot__isnull=True, home_team=team)
            | Q(published_snapshot__isnull=True, away_team=team),
            stage__league=team.league,
        )
    rows = rows.with_timing().select_related("stage_round", "field", "home_team", "away_team")
    return [
        entry(match)
        for match in published_view(rows)
        if team is None or team.pk in (match.home_team_id, match.away_team_id)
    ]


def seats(referee) -> list[ExportItem]:
    """A referee's own assignments: role, field and the two sides. No co-referee names.

    The feed is a link, so like the notifications it carries published matches only, as last
    published: the snapshot's referees and roles and "hide placeholders" included, so it
    changes only when a schedule is published (PB-045). The pages also show a referee their
    internal matches; see ``docs/visibility-matrix.md``."""
    from soccer.referees.schedule import published_assignments

    items = []
    # One batch for the snapshot's teams and fields, not two queries per assignment.
    for assignment in published_assignments(
        [referee.pk],
        "stage_round",
        "stage__league__schedule_overrides",
        "stage__league__tournament__schedule_template",
    ):
        match = assignment.match
        if match.scheduled_start is None or match.is_bye or not match.is_published:
            continue
        row = entry(match)
        if row.cancelled:
            continue
        summary = (
            f"Referee ({assignment.get_role_display()}): {row.home} v {row.away} "
            f"({row.stage.league.abbrev})"
        )
        items.append(ExportItem.of(row, summary, "Referee"))
    return items


def planned_rounds(team, public) -> list[TeamAppointment]:
    """Swiss rounds planned ahead that the team will play in: a window, not an opponent.

    "Round 3 · between 10:00 and 11:30, opponent and field to be decided". Without times
    the round is listed as not yet scheduled.
    """
    rounds = StageRound.objects.filter(
        stage__league=team.league,
        paired_at__isnull=True,
        stage__entries__team=team,
        stage__entries__status=StageEntry.Status.ACTIVE,
    ).select_related("stage")
    # A planned round shows once it has published matches; an internal round shows nothing.
    rounds = rounds.filter(matches__visibility=Visibility.PUBLISHED, matches__is_bye=False)
    appointments = []
    for round_ in rounds.distinct():
        matches = [
            m
            for m in published_view(
                Match.objects.published()
                .filter(stage_round=round_, is_bye=False)
                .select_related("stage__league__tournament__schedule_template")
            )
            if m.status != Match.Status.CANCELLED and m.scheduled_start is not None
        ]
        label = f"Round {round_.index}"
        title = f"Soccer {label.lower()}: opponent and field to be decided"
        if not matches:
            appointments.append(
                TeamAppointment(
                    when=None,
                    title=title,
                    venue="To be decided",
                    stage=round_.stage.name,
                    round=f"{label} (not yet scheduled)",
                    finished=False,
                )
            )
            continue
        tz = tournament_tz(round_.stage.league.tournament)
        first = min(m.scheduled_start for m in matches)
        last = max(m.scheduled_start + effective_match_duration(m) for m in matches)
        appointments.append(
            TeamAppointment(
                when=first,
                title=title,
                venue="To be decided",
                stage=round_.stage.name,
                round=(
                    f"{label} · between {first.astimezone(tz):%H:%M} and {last.astimezone(tz):%H:%M %Z}"
                ),
                finished=public and last < timezone.now(),
                ends=last,
                key=f"round-{round_.pk}",
            )
        )
    return appointments
