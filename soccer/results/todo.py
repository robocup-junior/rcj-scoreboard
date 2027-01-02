"""The to-dos about results: one that the referee sent and the site refused, one that the live
events disagree with, a goal that came late from a replaced phone, two goals within seconds, a
final score that waits for an organizer, a corrected one that changes who goes on, and a game
controller whose access ends too early.

``soccer.todo`` calls this where a league's stage items are built.
"""

from __future__ import annotations

import hashlib

from django.urls import reverse

from core.roles import Cap
from core.setup.todo import PHASE_STAGES
from core.setup.todo_rules import RESULTS, TodoKind
from soccer.models import ControllerUpdate, Match
from soccer.services.live_timeline import clock, goal_text

KINDS = (
    TodoKind(
        "kept_result",
        "A referee sent a result that the site did not save",
        RESULTS,
        urgent=True,
        since="it arrived",
    ),
    TodoKind(
        "live_mismatch",
        "The live score ends on another result",
        RESULTS,
        since="the last live score arrived",
    ),
    TodoKind(
        "late_goal",
        "A goal of a replaced phone arrived late",
        RESULTS,
        since="the goal arrived",
    ),
    TodoKind(
        "double_goal",
        "Two goals of one team within seconds",
        RESULTS,
        since="the second goal",
    ),
    TodoKind(
        "controller_final",
        "A final score of a controller waits for a decision",
        RESULTS,
        after_s=300,
        lowest=30,
        highest=3600,
        unit="it arrived",
    ),
    TodoKind(
        "controller_access",
        "The access of a controller ends before the tournament",
        RESULTS,
        due="it ends",
        whole=True,
    ),
    TodoKind(
        "changed_qualifiers",
        "A corrected result changes who goes on",
        RESULTS,
        since="the result was corrected",
    ),
)


def live_mismatch_items(league, ctx, matches) -> list:
    """ "Check the result of match 12": the phone's late events end on another score."""
    return [
        ctx.item(
            # With the score: a dismissed item comes back when later events change it.
            key=(
                f"league:{league.pk}:live_mismatch:{match.pk}:{match.live_home}-{match.live_away}"
            ),
            league=league,
            stage=match.stage,
            phase=PHASE_STAGES,
            step="live_mismatch",
            since=match.live_received,
            title=f"Check the result of match {match.code}",
            hint=(
                f"The saved result is {match.home_goals}:{match.away_goals}. What the "
                f"referee's phone sent later ends at {match.live_home}:{match.live_away}. "
                "Correct the result, or dismiss this if it is right."
            ),
            url=reverse(
                "soccer:match_edit",
                kwargs={"slug": ctx.tournament.slug, "number": match.number},
            ),
            cap=Cap.RESULTS_CORRECT,
            required=False,
            during_event=True,
            due=None,
            done=False,
        )
        for match in matches
        if match.stage.league_id == league.pk
    ]


def late_goal_items(league, ctx, matches) -> list:
    """ "A goal of match 12 arrived late": the match had gone on with another phone without it."""
    return [
        ctx.item(
            # With the newest arrival: a dismissed item comes back when another goal comes late.
            key=f"league:{league.pk}:late_goal:{match.pk}:{match.late_goals[-1].event_id}",
            league=league,
            stage=match.stage,
            phase=PHASE_STAGES,
            step="late_goal",
            since=match.late_goals[-1].received_at,
            title=f"A goal of match {match.code} arrived late",
            hint=(
                "Another phone had gone on with the match without it: "
                f"{', '.join(_late_goal(event, match) for event in match.late_goals)}. "
                "Compare with the timeline on the match page. "
                f"{_FIX[match.status]}, or dismiss this if the score already has it."
            ),
            url=reverse(
                "soccer:match_edit",
                kwargs={"slug": ctx.tournament.slug, "number": match.number},
            )
            + "#timeline",
            cap=Cap.RESULTS_CORRECT,
            required=False,
            during_event=True,
            due=None,
            done=False,
        )
        for match in matches
        if match.stage.league_id == league.pk
    ]


_FIX = {
    Match.Status.SCHEDULED: "Ask the referee to correct the score in the app",
    Match.Status.COMPLETED: "Correct the result",
}


def _late_goal(event, match):
    return f"{goal_text(event, match)} at {clock(event)} on the match clock"


def double_goal_items(league, ctx, pairs) -> list:
    """ "Check two goals in match 12": one team scored twice within seconds."""
    return [
        ctx.item(
            key=f"league:{league.pk}:double_goal:{later.match_id}:{later.event_id}",
            league=league,
            stage=later.match.stage,
            phase=PHASE_STAGES,
            step="double_goal",
            since=later.received_at,
            title=f"Check two goals in match {later.match.code}",
            hint=(
                f"The {later.data['side']} team scored twice within "
                f"{_seconds(abs(later.at - earlier.at))}: {_goal(earlier)}, then {_goal(later)}. "
                "Both goals count. The referee is asked in the app; "
                "dismiss this if both are right."
            ),
            url=reverse(
                "soccer:match_edit",
                kwargs={"slug": ctx.tournament.slug, "number": later.match.number},
            ),
            cap=Cap.RESULTS_CORRECT,
            required=False,
            during_event=True,
            due=None,
            done=False,
        )
        for earlier, later in pairs
        if later.match.stage.league_id == league.pk
    ]


def _goal(event):
    return f"{event.home}:{event.away} at {clock(event)} on the match clock"


def _seconds(gap):
    return f"{gap.total_seconds():.1f} seconds"


def kept_result_key(kept) -> str:
    """With the saved result: a dismissed one comes back when that changes. A newer result of the
    same link has a key of its own."""
    match = kept.match
    return (
        f"league:{match.stage.league_id}:kept_result:{kept.pk}:"
        f"{match.status}:{match.home_goals}-{match.away_goals}"
    )


def without_kept_results(kept_results, dismissed):
    """A filter for matches: while a refused result of one asks for its score, the live events do
    not ask again. ``dismissed`` are the keys of the dismissed to-dos."""
    asked = {kept.match_id for kept in kept_results if kept_result_key(kept) not in dismissed}
    return lambda matches: [match for match in matches if match.pk not in asked]


def kept_result_items(league, ctx, kept_results) -> list:
    """ "The referee's result of match 12 was not saved", one line for the league.
    ``kept_results`` are ``soccer.services.kept_results.waiting``."""
    mine = [kept for kept in kept_results if kept.match.stage.league_id == league.pk]
    if not mine:
        return []
    first = mine[0].match
    by_match: dict = {}
    for kept in mine:
        by_match.setdefault(kept.match.code, []).append(kept)
    if len(by_match) == 1:
        title = f"A result the referee sent for match {first.code} was not saved"
        other = " The teams or sides have changed since." if _same_digits(mine) else ""
        hint = f"The referee sent {_sent(mine)}. {_saved(first)}{other} Decide on the match page."
    else:
        title = f"{len(by_match)} results that referees of {league.abbrev} sent were not saved"
        named = [
            f"{code} (sent {_sent(rows)}, {_saved_score(rows[0].match)}"
            f"{', but the teams or sides have changed since' if _same_digits(rows) else ''})"
            for code, rows in list(by_match.items())[:3]
        ]
        more = len(by_match) - len(named)
        hint = (
            f"{', '.join(named)}{f' and {more} more' if more else ''}. "
            f"Decide on each match page, {first.code} first."
        )
    return [
        ctx.item(
            key=f"league:{league.pk}:kept_results",
            covers=tuple(kept_result_key(kept) for kept in mine),
            league=league,
            stage=first.stage if len(by_match) == 1 else None,
            phase=PHASE_STAGES,
            step="kept_result",
            since=min(kept.received_at for kept in mine),
            title=title,
            hint=hint,
            url=reverse(
                "soccer:match_edit",
                kwargs={"slug": ctx.tournament.slug, "number": first.number},
            )
            + "#kept-results",
            cap=Cap.RESULTS_CORRECT,
            required=True,
            during_event=True,
            due=ctx.now,
            done=False,
        )
    ]


def _same_digits(rows) -> bool:
    """A result that waits has the digits of the saved one: then the teams differ
    (``soccer.services.kept_results.is_saved``)."""
    return any(
        kept.match.status == Match.Status.COMPLETED
        and (kept.home_goals, kept.away_goals) == (kept.match.home_goals, kept.match.away_goals)
        for kept in rows
    )


def _sent(rows) -> str:
    """ "3:1", or "3:1 and 2:1" when two links of the match sent different ones."""
    return " and ".join(dict.fromkeys(kept.score for kept in rows))


def _saved(match) -> str:
    if match.status == Match.Status.COMPLETED:
        return f"The saved result is {match.home_goals}:{match.away_goals}."
    if match.status == Match.Status.SCHEDULED:
        return "The match has no result yet."
    return f"The match is {match.get_status_display().lower()}."


def _saved_score(match) -> str:
    if match.status == Match.Status.COMPLETED:
        return f"saved {match.home_goals}:{match.away_goals}"
    if match.status == Match.Status.SCHEDULED:
        return "no result yet"
    return str(match.get_status_display()).lower()


def controller_final_items(league, ctx, finals) -> list:
    """ "The controller's final score of match 12 waits for you", one line for the league.
    ``finals`` are ``soccer.services.live_feed.finals_to_decide``."""
    mine = [event for event in finals if event.match.stage.league_id == league.pk]
    if not mine:
        return []
    codes = list(dict.fromkeys(event.match.code for event in mine))
    if len(codes) == 1:
        title = f"A final score of match {codes[0]} from the controller waits for you"
        hint = _final_hint(mine[0])
    else:
        title = f"{len(codes)} final scores of {league.abbrev} from controllers wait for you"
        hint = f"{', '.join(codes[:3])}{f' and {len(codes) - 3} more' if len(codes) > 3 else ''}."
        if any(event.status == ControllerUpdate.Status.OTHER_TEAMS for event in mine):
            hint += " Other teams played than planned in at least one of them."
    return [
        ctx.item(
            key=f"league:{league.pk}:controller_finals",
            # With the saved result: a dismissed one comes back when that changes.
            covers=tuple(
                f"league:{league.pk}:controller_final:{event.pk}:"
                f"{event.match.home_goals}-{event.match.away_goals}"
                for event in mine
            ),
            league=league,
            stage=mine[0].match.stage if len(codes) == 1 else None,
            phase=PHASE_STAGES,
            step="controller_final",
            title=title,
            hint=f"{hint} Save or dismiss it on the Live feed page.",
            url=reverse("tournament:live_feed", kwargs={"slug": ctx.tournament.slug}) + "#finals",
            cap=Cap.TOURNAMENT_SETTINGS,
            required=True,
            during_event=True,
            due=ctx.now,
            done=False,
        )
    ]


def _final_hint(event) -> str:
    match = event.match
    if event.status == ControllerUpdate.Status.OTHER_TEAMS:
        home, away = (team.name if team else "?" for team in (event.home_team, event.away_team))
        return (
            f"The controller says that {home} and {away} played, not {match.home_label} and "
            f"{match.away_label}."
        )
    if event.home_score is None or event.away_score is None:
        return "The controller sent no score with it."
    sent = f"The controller sent {event.home_score}:{event.away_score}"
    if match.status == Match.Status.SCHEDULED:
        return f"{sent}. The match has no result yet."
    if match.status == Match.Status.COMPLETED:
        return f"{sent}, the saved result is {match.home_goals}:{match.away_goals}."
    return f"{sent}, but the match is {match.get_status_display().lower()}."


def changed_qualifier_items(league, ctx, changes) -> list:
    """ "Check the teams of Finals": a corrected result changed who goes on. ``changes`` are
    ``soccer.services.stage_source.changed_qualifiers``."""
    return [
        ctx.item(
            # With the teams: a dismissed item comes back when the ranking changes again.
            key=(
                f"league:{league.pk}:changed_qualifiers:{change.stage.pk}:"
                f"{_teams_digest(change.missing, change.extra)}"
            ),
            league=league,
            stage=change.stage,
            phase=PHASE_STAGES,
            step="changed_qualifiers",
            since=change.reported_at,
            title=f"Check the teams of {change.stage.name}: a result of {change.source.name} changed",
            hint=(
                f"{_names(change.missing)} now {'qualify' if len(change.missing) > 1 else 'qualifies'}"
                f" but {'are' if len(change.missing) > 1 else 'is'} not in it"
                + (
                    f"; {_names(change.extra)} {'are' if len(change.extra) > 1 else 'is'} in it but "
                    f"no longer {'qualify' if len(change.extra) > 1 else 'qualifies'}"
                    if change.extra
                    else ""
                )
                + ". Change the teams, or dismiss this if they stay as they are."
            ),
            url=reverse(
                "tournament:entry_list",
                kwargs={
                    "slug": ctx.tournament.slug,
                    "abbrev": league.abbrev,
                    "pk": change.stage.pk,
                },
            ),
            cap=Cap.SCHEDULE_EDIT,
            required=True,
            during_event=True,
            due=ctx.now,
            done=False,
        )
        for change in changes
        if change.stage.league_id == league.pk
    ]


def _names(teams) -> str:
    names = [team.name for team in teams]
    return " and ".join([", ".join(names[:-1]), names[-1]] if len(names) > 2 else names)


def _teams_digest(missing, extra) -> str:
    ids = [sorted(team.pk for team in teams) for teams in (missing, extra)]
    return hashlib.sha1(repr(ids).encode()).hexdigest()[:12]


def ending_access_items(ctx, tokens) -> list:
    """ "The access of controller Field A ends too early", one line for the tournament. ``tokens``
    are ``soccer.services.live_feed.ending_access``."""
    if not tokens:
        return []
    first = tokens[0]
    local = first.expires_at.astimezone(ctx.tz)
    ends = f"{local:%a} {local.day} {local:%b %H:%M %Z}"
    over = first.expires_at <= ctx.now
    if len(tokens) == 1:
        title = (
            f"The access of the controller {first.label} has ended"
            if over
            else f"The access of the controller {first.label} ends before the last day is over"
        )
        hint = f"It {'ended' if over else 'ends'} {ends}. "
    else:
        labels = ", ".join(token.label for token in tokens[:3])
        more = f" and {len(tokens) - 3} more" if len(tokens) > 3 else ""
        title = f"The access of {len(tokens)} controllers ends before the last day is over"
        hint = f"{labels}{more}. The first {'ended' if over else 'ends'} {ends}. "
    return [
        ctx.item(
            key="tournament:controller_access",
            covers=tuple(
                f"tournament:controller_access:{token.pk}:{token.expires_at.timestamp():.0f}"
                for token in tokens
            ),
            league=None,
            stage=None,
            phase=PHASE_STAGES,
            step="controller_access",
            title=title,
            hint=hint
            + "Create a new token with the same limits and enter it in the controller, or revoke "
            "the old one if it is not needed any more.",
            url=reverse("tournament:live_feed", kwargs={"slug": ctx.tournament.slug}),
            cap=Cap.TOURNAMENT_SETTINGS,
            cap_sport="soccer",
            required=True,
            during_event=True,
            due=first.expires_at,
            done=False,
        )
    ]
