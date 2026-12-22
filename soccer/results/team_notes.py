"""Review a result's comment before either team plays again."""

from django.db.models import Exists, F, OuterRef, Q
from django.db.models.functions import Trim

from soccer.inspection_gate import KIND
from soccer.models import Match, MatchNoteReview


def pending_reviews(tournament) -> list[Match]:
    """Reported comments with a new fixture for at least one of the teams.

    A fixture can exist before a field or kickoff is assigned. Read the current draw,
    including later stages, so a change of opponents also moves the deadline.
    """
    matches = Match.objects.filter(stage__league__tournament=tournament, is_bye=False)
    # A review that carried a condition a re-save has since replaced is asked again, as when
    # the condition is deleted (and the review with it).
    reviewed = MatchNoteReview.objects.filter(
        match=OuterRef("pk"),
        reviewed_comment=OuterRef("comment"),
        condition__replaced_at__isnull=True,
    )
    pending = list(
        matches.filter(
            status__in=Match.REOPENABLE_STATUSES,
            home_team__isnull=False,
            away_team__isnull=False,
        )
        .alias(text=Trim("comment"))
        .exclude(text="")
        .exclude(
            Exists(reviewed.filter(team=OuterRef("home_team_id"))),
            Exists(reviewed.filter(team=OuterRef("away_team_id"))),
        )
        .select_related("stage__league", "home_team", "away_team")
    )
    if not pending:
        return []
    starts = {}
    teams = {pk for match in pending for pk in (match.home_team_id, match.away_team_id)}
    fixtures = matches.filter(
        Q(home_team_id__in=teams) | Q(away_team_id__in=teams), status=Match.Status.SCHEDULED
    ).order_by(F("scheduled_start").asc(nulls_last=True))
    for home, away, start in fixtures.values_list(
        "home_team_id", "away_team_id", "scheduled_start"
    ):
        starts.setdefault(home, start)
        starts.setdefault(away, start)
    out = []
    for match in pending:
        sides = (match.home_team_id, match.away_team_id)
        if any(team in starts for team in sides) and match.comment.strip():
            match.next_kickoff = min((starts[t] for t in sides if starts.get(t)), default=None)
            out.append(match)
    return sorted(out, key=lambda m: (m.next_kickoff is None, m.next_kickoff, m.number))


def referee_notes(match):
    """Only confirmed notes about this match's participants. A changed comment needs a
    fresh review. Reopening its result also takes the note out of circulation."""
    if match.status != Match.Status.SCHEDULED:
        return MatchNoteReview.objects.none()
    return (
        MatchNoteReview.objects.filter(
            team_id__in=[match.home_team_id, match.away_team_id],
            match__status__in=Match.REOPENABLE_STATUSES,
            reviewed_comment=F("match__comment"),
        )
        .filter(Q(team_id=F("match__home_team_id")) | Q(team_id=F("match__away_team_id")))
        .exclude(note="")
        .select_related("team", "match")
        .order_by("team__name", "-reviewed_at")
    )


def next_conditions(teams):
    """Offer exactly the open checks the next match's referee can confirm."""
    upcoming = KIND.next_occasions(teams)
    next_ids = {team_id: KIND.pk(occasion.key) for team_id, occasion in upcoming.items()}
    matches = Match.objects.filter(pk__in=next_ids.values()).select_related(
        "stage__league__tournament", "home_team", "away_team"
    )
    choices = {}
    for match_id, blocks in KIND.blocks(matches).items():
        for block in blocks:
            team_id = block.team.pk
            if next_ids.get(team_id) != match_id:
                continue
            choices[team_id] = [
                (str(c.pk), f"Robot {robot.number} · {c.text}")
                for robot in block.cant_play
                for c in robot.open_conditions
                if not c.is_met
            ]
    return choices
