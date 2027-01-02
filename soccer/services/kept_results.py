"""Results of the referee app that the site refused: kept, shown to the Soccer committee, decided.

The refusal itself does not change (``soccer.api.views.MatchResultAPIView``). Of each link the
newest one counts (``State.WAITING``); an earlier one stays for the record. The committee uses
the kept result or sets it aside on the match page, which the to-do of ``waiting`` links to.
"""

from __future__ import annotations

import copy

from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType
from django.db import transaction
from django.utils import timezone

from core.archive import TournamentArchived, lock_tournament
from core.concurrency import Stale, check_token
from soccer.fixtures.resolve import closed_dependents
from soccer.models import (
    STAGE_TYPE_SINGLE_ELIM,
    KeptResult,
    Match,
    MatchCapabilityToken,
    ResultSubmission,
)
from soccer.services.match_reopen import tell_reporter
from soccer.services.match_writes import (
    comment_marks,
    commit_match_result_cas,
    completion_payload,
    resolve_downstream_placeholders_best_effort,
    shadow_validate_match_payload,
)
from soccer.services.swiss_auto_pair import auto_pair_next_round

State, Why = KeptResult.State, KeptResult.Why

#: A referee corrects a refused result a few times. Past this the oldest result of the link that
#: nobody decided on makes room, so the newest is always kept.
MAX_PER_LINK = 20
#: An expired link may only leave a few last results, each with a short comment.
MAX_AFTER_EXPIRY = 5
COMMENT_AFTER_EXPIRY = 500


class CannotUse(Exception):
    """The kept result cannot become the official one; the message says why."""


# --- What the referee app sends -----------------------------------------------------------


def keep(token, sub, why: Why) -> Match | None:
    """Keep ``sub`` (``soccer.api.views._Submission``), refused because of ``why``; its match as
    it is now, or None when nothing was kept.

    Runs in a transaction of its own after the refused write, so it outlives that one's rollback.
    A repeated key adds no row. Nothing is kept for a revoked link, one whose day is over, an
    archived tournament, or a repeat of a submission that did become the result.
    """
    league = token.match.stage.league
    with transaction.atomic():
        try:
            tournament = lock_tournament(league.tournament_id)
        except TournamentArchived:
            return None
        link = (
            MatchCapabilityToken.objects.select_for_update()
            .filter(MatchCapabilityToken.takes_events(tournament), pk=token.pk, revoked_at=None)
            .first()
        )
        if (
            link is None
            or ResultSubmission.objects.filter(token=link, idempotency_key=sub.idem).exists()
        ):
            return None
        match = Match.objects.get(pk=link.match_id)
        short = sub.comment
        if len(short) > COMMENT_AFTER_EXPIRY:
            short = f"{short[: COMMENT_AFTER_EXPIRY - 1]}…"
        sent = {
            "home_goals": sub.home,
            "away_goals": sub.away,
            "comment_team_ids": _league_teams(league, sub.comment_teams),
            "home_confirmed": sub.home_confirmed,
            "away_confirmed": sub.away_confirmed,
        }
        prior = KeptResult.objects.filter(token=link, idempotency_key=sub.idem).first()
        if prior is not None:
            # The comment may have been cut, or not yet: the link can expire between two tries.
            same = prior.comment in (sub.comment, short) and all(
                getattr(prior, name) == value for name, value in sent.items()
            )
            return match if same else None
        expired = why == Why.LINK_EXPIRED
        _make_room(link, expired=expired)
        settle_earlier(link)
        kept = KeptResult(
            match=match,
            token=link,
            idempotency_key=sub.idem,
            sent_by_id=link.created_by_id,
            home_team_id=match.home_team_id,
            away_team_id=match.away_team_id,
            teams_changed=_teams_changed_since(match, link.created_at),
            device_submitted_at=sub.device_submitted_at,
            why=why,
            comment=short if expired else sub.comment,
            **sent,
        )
        if is_saved(match, kept):
            kept.state = State.SAME
        kept.save()
        return match


def _make_room(link, *, expired: bool) -> None:
    """Drop the oldest undecided results of the link past its limit. What it sends once it has
    expired takes the place of such results only."""
    undecided = KeptResult.objects.filter(token=link, decided_at=None)
    limit = MAX_PER_LINK
    if expired:
        undecided, limit = undecided.filter(why=Why.LINK_EXPIRED), MAX_AFTER_EXPIRY
    for row in undecided.order_by("-pk")[limit - 1 :]:
        row.delete()


def settle_earlier(token, *, before=None) -> None:
    """The link sent something newer, kept or accepted: what waited of it is no longer asked.
    For an accepted result, ``before`` is when it was reported: its bookkeeping can finish late,
    and what came in since is newer than it. The caller holds the link's row lock."""
    waiting = KeptResult.objects.select_for_update().filter(token=token, state=State.WAITING)
    if before is not None:
        waiting = waiting.filter(received_at__lt=before)
    for row in waiting:
        row.state = State.EARLIER
        row.save(update_fields=["state"])


def _league_teams(league, ids) -> list[int]:
    if not ids:
        return []
    return sorted(set(ids) & set(league.teams.values_list("pk", flat=True)))


def _teams_changed_since(match, moment) -> bool:
    """Whether a team of the match was replaced. A side that only got its team does not count, nor
    one that has the same team again: an earlier match was reopened and entered as before."""
    entries = LogEntry.objects.filter(
        content_type=ContentType.objects.get_for_model(Match),
        object_pk=str(match.pk),
        action=LogEntry.Action.UPDATE,
        timestamp__gte=moment,
        changes__has_any_keys=["home_team", "away_team"],
    )
    return any(
        entry.changes[side][0] not in (None, "None", str(getattr(match, f"{side}_id")))
        for entry in entries
        for side in ("home_team", "away_team")
        if side in entry.changes
    )


def is_saved(match, kept: KeptResult) -> bool:
    """Whether the saved result of ``match`` is what ``kept`` says: the same goals for the same
    teams. Once the teams changed, the same digits can mean the opposite result."""
    return (
        match.status == Match.Status.COMPLETED
        and not kept.teams_changed
        and (match.home_team_id, match.away_team_id, match.home_goals, match.away_goals)
        == (kept.home_team_id, kept.away_team_id, kept.home_goals, kept.away_goals)
    )


# --- What the committee decides -----------------------------------------------------------


def waiting(tournament, *, stage=None) -> list[KeptResult]:
    """The kept results that ask for a decision, the oldest first: the match has no result, or
    another one than was sent. ``stage`` narrows them to its matches."""
    rows = KeptResult.objects.filter(
        match__stage__league__tournament=tournament, state=State.WAITING
    )
    if stage is not None:
        rows = rows.filter(match__stage=stage)
    return [
        kept
        for kept in rows.select_related("match__stage").order_by("pk")
        if not is_saved(kept.match, kept)
    ]


def refusal(kept: KeptResult, match) -> str:
    """Why ``kept`` cannot become the official result of ``match`` as it is now; empty if it can."""
    if match.status not in (Match.Status.SCHEDULED, *Match.REOPENABLE_STATUSES):
        return f"{match.code} is {match.get_status_display().lower()}, so it cannot take a result."
    if match.home_team_id is None or match.away_team_id is None:
        return f"{match.code} does not have both teams yet."
    played = [
        (kept.home_team_id, match.home_team_id),
        (kept.away_team_id, match.away_team_id),
    ]
    if (
        kept.teams_changed
        or any(was is not None and was != now for was, now in played)
        # A deleted team leaves ``kept`` without it, so only the log still tells.
        or _teams_changed_since(match, kept.received_at)
    ):
        return (
            f"The teams of {match.code} were changed after the referee opened it, so the site "
            "cannot tell which team has which goals. Ask the referee and enter the result by hand."
        )
    if match.stage.stage_type == STAGE_TYPE_SINGLE_ELIM and kept.home_goals == kept.away_goals:
        return (
            "A knockout match needs a winner. Ask the referee how it ended and enter the result "
            "by hand."
        )
    result = copy.copy(match)
    result.status = Match.Status.COMPLETED
    result.home_goals, result.away_goals = kept.home_goals, kept.away_goals
    if closed := closed_dependents(result):
        if stuck := [dep for dep in closed if not dep.is_reopenable]:
            states = " and ".join(
                f"{dep.code} is {dep.get_status_display().lower()}" for dep in stuck
            )
            codes = " and ".join(dep.code for dep in stuck)
            return (
                f"This result would send another team on to {codes}, but {states} and cannot be "
                "reopened. So you cannot use the sent result. You can still enter the score by "
                "hand. The site then saves it, but moves no team on. If other later matches need a "
                "team from this one, set it on their match pages."
            )
        codes = " and ".join(dep.code for dep in closed)
        one = len(closed) == 1
        return (
            f"This result sends another team on to {codes}, but {'that match is' if one else 'those matches are'} "
            f"already over or cancelled. Reopen {'it' if one else 'them'} first, or do not use this result."
        )
    return ""


def decide(match, kept_pk, *, use: bool, version, actor) -> tuple[KeptResult, bool]:
    """Save the kept result as the official one (``use``), or set it aside. ``version`` is the
    match's version on the page that asked. ``(kept, whether the matches after it were updated)``.

    Raises ``Stale`` when the match or the kept result changed since, ``CannotUse``,
    ``KeptResult.DoesNotExist`` and ``core.archive.TournamentArchived``.
    """
    with transaction.atomic():
        # Every writer of a result takes this lock, so the match stays as it is read here.
        lock_tournament(match.stage.league.tournament_id)
        match = Match.objects.select_related(
            "stage__league__tournament", "home_team", "away_team"
        ).get(pk=match.pk)
        kept = KeptResult.objects.select_for_update().get(match=match, pk=kept_pk)
        kept.match = match
        if kept.state != State.WAITING:
            raise Stale(kept)
        check_token(match, version)
        # Before the result is saved, which settles what still waits with the same score.
        kept.state = State.USED if use else State.SET_ASIDE
        kept.decided_by, kept.decided_at = actor, timezone.now()
        kept.save(update_fields=["state", "decided_by", "decided_at"])
        if use:
            _save_as_result(kept, match, actor)
    if not use:
        return kept, True
    propagated = resolve_downstream_placeholders_best_effort(
        match, actor=actor, expected_feeder_version=match.version
    )
    auto_pair_next_round(match, actor=actor)
    return kept, propagated


def _save_as_result(kept, match, actor) -> None:
    if why_not := refusal(kept, match):
        raise CannotUse(why_not)
    payload = completion_payload(
        match,
        kept.home_goals,
        kept.away_goals,
        kept.comment,
        kept.sent_by or actor,
        comment_teams=kept.comment_team_ids,
        home_confirmed=kept.home_confirmed,
        away_confirmed=kept.away_confirmed,
        device_submitted_at=kept.device_submitted_at,
    )
    errors = shadow_validate_match_payload(match, payload)
    if match.is_reopenable:
        # Reopened and reported in one write, so no page shows the match without a result.
        errors.pop("status", None)
    replaced, reporter_id = _result_text(match), match.reported_by_id
    if errors:
        raise CannotUse(" ".join(message for messages in errors.values() for message in messages))
    if not commit_match_result_cas(
        match=match,
        payload=payload,
        submitted_version=match.version,
        actor=actor,
        audit_extra={"kept_result": kept.pk},
    ):
        raise Stale(match)
    if replaced:
        tell_reporter(
            match,
            actor,
            reporter_id,
            f"{actor.email} replaced your result of match {match.code} ({replaced}) with "
            f"{kept.score}, which a referee had sent",
        )


def _result_text(match) -> str:
    """ "0:1", or "forfeited"; empty while the match has no result."""
    if match.status == Match.Status.COMPLETED:
        return f"{match.home_goals}:{match.away_goals}"
    return match.get_status_display().lower() if match.is_reopenable else ""


# --- What the match page shows ------------------------------------------------------------


def page_section(match) -> dict | None:
    """The match page's comparison of the saved result with what was sent: the ``waiting`` ones
    with why each cannot be used (or empty), and the ``past`` ones for the record. None if the
    match has none."""
    rows = list(
        match.kept_results.select_related("sent_by", "decided_by", "home_team", "away_team")
    )
    if not rows:
        return None
    saved = None
    if match.status != Match.Status.SCHEDULED:
        saved = {
            "about": _about(match, match.comment_about_home, match.comment_about_away),
            "agreed": _about(match, match.home_confirmed, match.away_confirmed),
        }
    waiting, past = [], []
    for kept in rows:
        kept.match = match
        marks = comment_marks(match, kept.comment, kept.comment_team_ids)
        shown = {
            "item": kept,
            "about": _about(match, marks["comment_about_home"], marks["comment_about_away"]),
            "agreed": _about(kept, kept.home_confirmed, kept.away_confirmed),
        }
        if kept.state == State.WAITING and is_saved(match, kept):
            kept.state = State.SAME  # saved past ``commit_match_result_cas``, as the admin does
        if kept.state == State.WAITING:
            waiting.append({**shown, "refusal": refusal(kept, match)})
        else:
            past.append(shown)
    return {"saved": saved, "waiting": waiting, "past": past}


def _about(teams, home: bool, away: bool) -> str:
    """The names of the sides that are true, of a match or a kept result."""
    names = [getattr(teams, f"{side}_team") for side, on in (("home", home), ("away", away)) if on]
    return " and ".join(team.name if team else "?" for team in names)
