"""Host standings, the two match lists and the outages of live scores in the tournament ZIP."""

from django.utils import timezone

from core.roles import Cap
from core.setup.tournament_export import (
    ACCOUNT,
    BOOKKEEPING,
    IMPORT_REF,
    PLANNING,
    PRIVATE_NOTE,
    TOKEN,
)
from soccer.models import Match, MatchReferee
from soccer.results import place_overrides
from soccer.results.award_ranking import award_ranking
from soccer.services import live_outages as service
from soccer.stages.run_state import get_stage_run_state

FIELDS = {
    "soccer.SoccerStageConfig": "stage rr_legs swiss_rounds se_bracket_size third_place_match knockout_format seed_source_stage takes_from_place takes_to_place takes_left_out",
    "soccer.Match": "stage number code sequence group stage_round home_team away_team home_placeholder away_placeholder field scheduled_start duration status is_bye home_goals away_goals home_points away_points visibility",
    "soccer.Referee": "tournament active",
    "soccer.MatchReferee": "match referee role assigned_at",
    "soccer.AwardScore": "team criterion points",
}

# Left out of tournament.json on purpose; see core.setup.tournament_export._LEFT_OUT.
LEFT_OUT = {
    "soccer.MatchNoteReview": PRIVATE_NOTE,
    "soccer.SoccerStageConfig.auto_pair_next_round": PLANNING,
    "soccer.SoccerStageConfig.auto_seeded_at": BOOKKEEPING,
    "soccer.SoccerStageConfig.referees_per_match": PLANNING,
    "soccer.SoccerStageConfig.referees_per_match_max": PLANNING,
    "soccer.Match.tournament": "same as the stage's tournament",
    "soccer.Match.comment": PRIVATE_NOTE,
    "soccer.Match.comment_about_home": PRIVATE_NOTE,
    "soccer.Match.comment_about_away": PRIVATE_NOTE,
    "soccer.Match.home_confirmed": "referee app sign-off; the result itself is exported",
    "soccer.Match.away_confirmed": "referee app sign-off; the result itself is exported",
    "soccer.Match.reported_by": ACCOUNT,
    "soccer.Match.reported_at": BOOKKEEPING,
    "soccer.Match.device_submitted_at": BOOKKEEPING,
    "soccer.Match.importance_override": PLANNING,
    "soccer.Match.published_at": BOOKKEEPING,
    "soccer.Match.hide_placeholders": "how the public schedule shows an empty slot",
    "soccer.Match.publish_prompt_pending": "editor state",
    "soccer.Match.published_snapshot": "copy of the published fields, kept to show changes",
    "soccer.Match.version": BOOKKEEPING,
    "soccer.Match.external_ref": IMPORT_REF,
    "soccer.Match.created_at": BOOKKEEPING,
    "soccer.Match.updated_at": BOOKKEEPING,
    "soccer.Match.referees": "the exported MatchReferee records hold these assignments",
    "soccer.MatchReferee.pinned": PLANNING,
    "soccer.Referee.person": "link to the person record; referee-assignments.csv has the name, contact details stay out",
    "soccer.Referee.experience_level": "personal data the referee planner uses",
    "soccer.Referee.past_events": "personal data the referee planner uses",
    "soccer.Referee.organizations": "staff-only school or club of the referee: personal data",
    "soccer.Referee.regions": "staff-only home regions of the referee: personal data",
    "soccer.Referee.created_at": BOOKKEEPING,
    "soccer.FieldAvailability": PLANNING,
    "soccer.FieldHoursDay": PLANNING,
    "soccer.LeagueScheduleOverrides": PLANNING,
    "soccer.RefereeLeagueEligibility": PLANNING,
    "soccer.RefereePlanSettings": PLANNING,
    "soccer.ScheduleTemplate": PLANNING,
    "soccer.MatchCapabilityToken": TOKEN,
    "soccer.ResultSubmission": "referee app request log behind a secret match link",
    "soccer.LiveEvent": "what phones and controllers reported during a match; the result is exported",
    "soccer.ControllerUpdate": "raw controller updates; a confirmed final is exported as the result",
    "soccer.LiveFeedToken": "controller credentials (secret hashes); minted again for a tournament",
    "soccer.ControllerTeam": "what the controllers call the teams; they send it again",
    "soccer.LiveOutage": "live-outages.csv lists them",
    "soccer.LiveState": "the live clock and score while a match is played; the result is exported",
    "soccer.RefereePlanDraft": PLANNING,
    "soccer.Module": "MAC address of a robot's hardware module (device identifier)",
    "soccer.RefereeTeamConflict": "a referee's conflict of interest and its reason: personal data",
}


def csv_files(tournament, tz):
    yield (
        "matches.csv",
        "number code league stage start field home away status home_goals away_goals home_points away_points",
        matches(tournament, tz),
    )
    yield (
        "referee-assignments.csv",
        "number code role referee_id referee",
        assignments(tournament),
    )
    yield (
        "live-outages.csv",
        "number code league field from start end seconds",
        live_outages(tournament, tz),
    )


def matches(tournament, tz):
    rows = (
        Match.objects.filter(stage__league__tournament=tournament)
        .select_related("stage__league", "field", "home_team", "away_team")
        .order_by("number")
    )
    for match in rows.iterator():
        yield (
            match.number,
            match.code,
            match.stage.league.abbrev,
            match.stage.name,
            match.scheduled_start.astimezone(tz).isoformat() if match.scheduled_start else "",
            match.field.name if match.field else "",
            match.home_label,
            match.away_label,
            match.status,
            match.home_goals,
            match.away_goals,
            match.home_points,
            match.away_points,
        )


def assignments(tournament):
    rows = (
        MatchReferee.objects.filter(match__stage__league__tournament=tournament)
        .select_related("match", "referee__person")
        .order_by("match__number", "pk")
    )
    for row in rows.iterator():
        yield (
            row.match.number,
            row.match.code,
            row.role,
            row.referee_id,
            row.referee.person.full_name,
        )


def live_outages(tournament, tz):
    rows = service.outages(tournament, timezone.now())
    names = service.sender_names(tournament, [row.key for row in rows])
    for row in reversed(rows):
        yield (
            row.match.number,
            row.match.code,
            row.match.stage.league.abbrev,
            row.field.name if row.field else "",
            names[row.key],
            row.began_at.astimezone(tz).isoformat(),
            row.ended_at.astimezone(tz).isoformat(),
            round(row.length.total_seconds()),
        )


def _points(title, rows):
    return (
        title,
        ["Place", "Team", "Played", "Won", "Drawn", "Lost", "Goals for", "Goals against", "Points"],
        [
            (
                r.place,
                r.team.name,
                r.played,
                r.won,
                r.drawn,
                r.lost,
                r.goals_for,
                r.goals_against,
                r.points,
            )
            for r in rows
        ],
    )


def tables(league, evaluation=None):
    overall = award_ranking(league, evaluation)
    yield (
        None,
        [
            (
                "Award ranking",
                ["Rank", "Team", "Total", "Missing"],
                [(r.rank, r.team.name, r.total, ", ".join(r.incomplete)) for r in overall.rows],
            )
        ],
    )
    for stage in league.stages.filter(league_app="soccer").order_by("order"):
        state = get_stage_run_state(stage)
        shown = place_overrides.shown_for(stage, {Cap.SCHEDULE_EDIT})
        if state.final_ranking is not None:
            ranking = place_overrides.apply_to_ranking(state.final_ranking, shown)
            yield (
                stage,
                [
                    (
                        "Knockout",
                        ["Place", "Team", "Decided by"],
                        [
                            (r.place, r.team.name, "Organizer override" if r.overridden else r.how)
                            for r in ranking.rows
                        ],
                    )
                ],
            )
        else:
            sections = [_points(f"Group {g}", rows) for g, rows in state.standings_by_group.items()]
            rows = place_overrides.apply_to_standings(state.standings_overall, shown)
            yield stage, [*sections, _points("Standings", rows)]
