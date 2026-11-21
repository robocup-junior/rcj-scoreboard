"""Auto-assignment of document reviewers: every team of a document's league gets at least
``TARGET`` different reviewers, shared evenly, and nobody gets more teams of a document than
they said they can review (``ReviewOffer``, Ruling AX); nobody gets a document they gave no
number for.

``plan`` is the pure algorithm. ``build_proposal`` gathers who is eligible (see
``eligible_reviewers``) and what is assigned already, and ``apply_proposal`` saves the result.
"""

from collections import Counter
from dataclasses import dataclass, field

from auditlog.models import LogEntry
from django.db import transaction

from core.audit import audit_context, created_changes, log_bulk, not_yet_logged
from core.models import User
from core.models_people import Person, share_leagues
from documents.conflicts import conflict_reasons
from documents.models import Review, ReviewAssignment, ReviewBlock, Reviewer, ReviewOffer
from documents.review_offers import reviewer_role_sports, wished_league_ids

#: Different reviewers every team should have per document.
TARGET = 3


@dataclass(frozen=True)
class Candidate:
    """A reviewer the algorithm may use: ``key`` identifies them, ``cap`` is the most teams
    they review (the assignments they have already count toward it)."""

    key: object
    name: str
    cap: int


@dataclass
class Plan:
    """``assignments``: new ``(team, reviewer key)`` pairs. ``short``: ``{team: slots still
    missing}`` for the teams that cannot reach the target."""

    assignments: list = field(default_factory=list)
    short: dict = field(default_factory=dict)


def plan(teams, candidates, eligible, existing, target=TARGET) -> Plan:
    """Give each of ``teams`` ``target`` different reviewers, counting ``existing``.

    ``eligible`` maps a team to the keys of the candidates who may review it, ``existing`` a
    team to the keys of everyone already assigned (candidates or not). Each slot goes to the
    eligible candidate with the fewest teams so far who is still below their ``cap`` (ties:
    the most room left, then name); nobody reviews a team twice. The teams with the fewest
    options go first, so a scarce reviewer is not used up elsewhere."""
    by_key = {c.key: c for c in candidates}
    have = {team: set(existing.get(team, ())) for team in teams}
    need = {team: max(0, target - len(have[team])) for team in teams}
    options = {
        team: [by_key[k] for k in eligible.get(team, ()) if k in by_key and k not in have[team]]
        for team in teams
    }
    pool = {c.key: c for team in teams if need[team] for c in options[team]}
    result = Plan()
    if not pool:
        result.short = {team: n for team, n in need.items() if n}
        return result

    load = Counter({key: sum(key in have[team] for team in teams) for key in pool})

    def rank(c):
        return (load[c.key], load[c.key] - c.cap, c.name.casefold(), str(c.key))

    for team in sorted(teams, key=lambda t: len(options[t])):
        for _ in range(need[team]):
            options[team] = [c for c in options[team] if load[c.key] < c.cap]
            if not options[team]:
                break
            chosen = min(options[team], key=rank)
            options[team].remove(chosen)
            load[chosen.key] += 1
            result.assignments.append((team, chosen.key))
            need[team] -= 1
    result.short = {team: n for team, n in need.items() if n}
    return result


# ---------------------------------------------------------------------------
# Who is eligible, and what the plan means for one document
# ---------------------------------------------------------------------------


def _wishes(volunteer) -> list[dict]:
    """The volunteer's preferred roles, best ranked first."""
    return sorted(volunteer.preferred_roles or [], key=lambda wish: wish["rank"])


def wishes_label(volunteer) -> list[str]:
    """The preferred roles as short lines: ``1. Rescue Line document reviewer (Rescue Line)``."""
    return [
        f"{w['rank']}. {w['role_name']}" + (f" ({w['league']})" if w["league"] else "")
        for w in _wishes(volunteer)
    ]


def _holds_league_role(volunteer, league) -> bool:
    return any(a.role.league_id == league.pk for a in volunteer.assignments.all())


def eligible_reviewers(league) -> list[tuple]:
    """``(Reviewer, Person)`` pairs who may be auto-assigned to a document of ``league``
    before any conflict is looked at.

    The volunteer is approved and has a login account with a ``Reviewer`` row for the league
    (the sport's Document reviewer role). They also said how many of a document of the league
    they can review, or (Rescue) wished to review the league's documents (``wished_league_ids``:
    a league wish naming "document reviewer", or a wish for the sport's Document reviewer role)
    or (Soccer, OnStage) hold a volunteer role of the league. Whether they get teams of one
    document is up to their number for it (``build_proposal``). No league, no
    auto-assignment."""
    sport = league.league_type
    if sport == "rescue":
        reviewer_sports = reviewer_role_sports(league.tournament)

        def wanted(volunteer):
            return league.pk in wished_league_ids(volunteer, reviewer_sports)
    elif sport in ("soccer", "onstage"):

        def wanted(volunteer):
            return _holds_league_role(volunteer, league)
    else:
        return []
    reviewers = {
        r.user_id: r for r in Reviewer.objects.filter(league=league).select_related("user")
    }
    volunteers = share_leagues(
        Person.objects.filter(
            tournament_id=league.tournament_id,
            status=Person.Status.APPROVED,
            user_id__in=list(reviewers),
        )
        .select_related("user")
        .prefetch_related("assignments__role"),
        league.tournament,
    )
    offered = set(
        ReviewOffer.objects.filter(document__league=league).values_list("person_id", flat=True)
    )
    return [(reviewers[v.user_id], v) for v in volunteers if v.pk in offered or wanted(v)]


@dataclass
class ProposedReviewer:
    reviewer: Reviewer
    volunteer: Person
    existing: int  # teams of the document they review already
    teams: list  # teams added by the proposal
    offered: int | None = None  # how many of the document they can review; None: no amount

    @property
    def wishes(self) -> list[str]:
        return wishes_label(self.volunteer)

    @property
    def total(self) -> int:
        return self.existing + len(self.teams)


@dataclass
class ShortTeam:
    team: object
    have: int  # reviewers after the proposal
    reason: str


@dataclass
class Proposal:
    config: object
    reviewers: list  # ProposedReviewer, every eligible reviewer
    short: list  # ShortTeam
    plan: Plan
    pairs: list  # (team, Reviewer) the proposal adds

    @property
    def count(self) -> int:
        return len(self.pairs)


def _declared_conflicts(config) -> dict:
    """``{user pk: {team pk}}``: the conflicts reviewers declared on ``config`` and an organizer
    has not cleared. Such a reviewer cannot open that team's review, confirmed or not."""
    declared: dict = {}
    for user_pk, team_pk in Review.objects.filter(
        submission__document=config, conflict_declared_at__isnull=False
    ).values_list("reviewer_id", "submission__team_id"):
        declared.setdefault(user_pk, set()).add(team_pk)
    return declared


def _existing(config, conflicted, declared) -> dict:
    """``{team pk: {reviewer pk}}`` already assigned on any section; an all-teams row covers
    every team. A reviewer with a conflict of interest the host did not confirm, or one they
    declared themselves, is left out of that team (they are skipped there), so they do not
    count toward the target. ``conflicted`` (``{reviewer pk: {team pk: reasons}}``) is what the
    caller already computed; the others are computed here. ``declared``: as
    ``_declared_conflicts``."""
    rows = list(
        ReviewAssignment.objects.filter(review_block__document=config).values_list(
            "reviewer_id", "team_id", "conflict_confirmed", "reviewer__user"
        )
    )
    teams = list(config.league.teams.all())
    league_teams = [t.pk for t in teams]
    user_of = {r[0]: r[3] for r in rows}  # reviewer pk -> user pk
    users = {}
    skipped = {}  # reviewer pk -> team pks they are conflicted with
    for reviewer_pk, user_pk in user_of.items():
        reasons = conflicted.get(reviewer_pk) if conflicted else None
        if reasons is None:
            if not users:
                users = User.objects.in_bulk(set(user_of.values()))
            reasons = conflict_reasons(users[user_pk], config.league, teams)
        skipped[reviewer_pk] = set(reasons)
    confirmed = {(r[0], r[1]) for r in rows if r[2] and r[1] is not None}
    covered: dict = {team: set() for team in league_teams}
    for reviewer_id, team_id, _confirmed, _user in rows:
        for team in league_teams if team_id is None else [team_id]:
            if (
                team in covered
                and team not in declared.get(user_of[reviewer_id], ())
                and (team not in skipped[reviewer_id] or (reviewer_id, team) in confirmed)
            ):
                covered[team].add(reviewer_id)
    return covered


def build_proposal(config) -> Proposal:
    """The auto-assignment of ``config``'s document, from the database as it is now."""
    league = config.league
    teams = list(league.teams.order_by("name", "pk"))
    pairs = eligible_reviewers(league)
    offered = dict(ReviewOffer.objects.filter(document=config).values_list("person_id", "count"))
    # A reviewer with no number for the document gets none of it (Ruling AX).
    candidates = [
        Candidate(key=reviewer.pk, name=volunteer.full_name, cap=offered[volunteer.pk])
        for reviewer, volunteer in pairs
        if offered.get(volunteer.pk)
    ]
    no_amount = sum(volunteer.pk not in offered for _reviewer, volunteer in pairs)
    conflicted: dict = {}  # reviewer pk -> {team pk: reasons}
    for reviewer, _volunteer in pairs:
        conflicted[reviewer.pk] = conflict_reasons(reviewer.user, league, teams)
    declared = _declared_conflicts(config)
    for reviewer, _volunteer in pairs:
        for team_pk in declared.get(reviewer.user_id, ()):
            conflicted[reviewer.pk].setdefault(team_pk, []).append("declared a conflict")
    eligible = {
        team.pk: {c.key for c in candidates if team.pk not in conflicted[c.key]} for team in teams
    }
    existing = _existing(config, conflicted, declared)
    result = plan([t.pk for t in teams], candidates, eligible, existing)

    team_by_pk = {t.pk: t for t in teams}
    reviewer_by_pk = {r.pk: r for r, _v in pairs}
    added: dict = {}
    for team_pk, reviewer_pk in result.assignments:
        added.setdefault(reviewer_pk, []).append(team_by_pk[team_pk])
    rows = [
        ProposedReviewer(
            reviewer=reviewer,
            volunteer=volunteer,
            existing=sum(reviewer.pk in existing[t.pk] for t in teams),
            teams=sorted(added.get(reviewer.pk, []), key=lambda t: t.name.casefold()),
            offered=offered.get(volunteer.pk),
        )
        for reviewer, volunteer in pairs
    ]
    full = sum(row.offered is not None and 0 < row.offered <= row.total for row in rows)
    rows.sort(key=lambda row: row.volunteer.full_name.casefold())
    short = []
    for team in teams:
        missing = result.short.get(team.pk)
        if not missing:
            continue
        have = TARGET - missing
        in_conflict = sum(team.pk in conflicted[c.key] for c in candidates)
        if not candidates:
            reason = (
                "No eligible reviewer: nobody has the reviewer role, the league and a number "
                "of this document they can review."
            )
        else:
            reason = f"{len(candidates)} eligible reviewer(s)"
            if in_conflict:
                reason += f", {in_conflict} with a conflict of interest with this team"
            if full:
                reason += f", {full} at the number they can review"
            reason += f"; {have} of {TARGET} reached."
        if no_amount:
            reason += f" {no_amount} reviewer(s) entered no amount for this document."
        short.append(ShortTeam(team=team, have=have, reason=reason))
    return Proposal(
        config=config,
        reviewers=rows,
        short=short,
        plan=result,
        pairs=[(team_by_pk[t], reviewer_by_pk[r]) for t, r in result.assignments],
    )


@transaction.atomic
def apply_proposal(proposal) -> int:
    """Save ``proposal``: one ``ReviewAssignment`` per rubric section for every proposed
    reviewer and team, in one bulk insert. Returns the number of new reviewer-team pairs."""
    blocks = list(ReviewBlock.objects.filter(document=proposal.config))
    wanted = {
        (block.pk, reviewer.pk, team.pk) for team, reviewer in proposal.pairs for block in blocks
    }
    reviewer_ids = {reviewer.pk for _team, reviewer in proposal.pairs}
    team_ids = {team.pk for team, _reviewer in proposal.pairs}
    existing = set(
        ReviewAssignment.objects.filter(
            review_block__in=blocks, reviewer_id__in=reviewer_ids, team_id__in=team_ids
        ).values_list("review_block_id", "reviewer_id", "team_id")
    )
    new = wanted - existing
    with audit_context(additional_data={"auto_assigned": True}):
        ReviewAssignment.objects.bulk_create(
            [ReviewAssignment(review_block_id=b, reviewer_id=r, team_id=t) for b, r, t in new],
            ignore_conflicts=True,
        )
        # ignore_conflicts leaves the pks unset: re-read, skipping rows a racing writer logged.
        log_bulk(
            [
                row
                for row in not_yet_logged(
                    ReviewAssignment.objects.filter(
                        review_block__in=blocks, reviewer_id__in=reviewer_ids, team_id__in=team_ids
                    )
                )
                if (row.review_block_id, row.reviewer_id, row.team_id) in new
            ],
            action=LogEntry.Action.CREATE,
            changes_for=created_changes,
        )
    return len({(r, t) for _b, r, t in new})
