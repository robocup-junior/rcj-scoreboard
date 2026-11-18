"""Auto-assign for one document: who is eligible per sport, the proposal and its two-step view."""

import pytest
from auditlog.models import LogEntry
from django.contrib.messages import get_messages
from django.urls import reverse

from core.models import TeamContact
from core.roles import REVIEWER_ROLES
from core.tests.factories import (
    LeagueFactory,
    TeamFactory,
    TournamentFactory,
    VolunteerAssignmentFactory,
    VolunteerFactory,
    VolunteerRoleFactory,
    add_staff,
)
from documents.auto_assign import apply_proposal, build_proposal, eligible_reviewers
from documents.models import ReviewAssignment, sync_reviewer_rows
from documents.tests.factories import (
    DocumentFactory,
    ReviewAssignmentFactory,
    ReviewBlockFactory,
    login_host,
)

pytestmark = pytest.mark.django_db


def _league(tournament, sport, name=None, abbrev=None):
    return LeagueFactory(
        tournament=tournament,
        league_type=sport,
        **({"name": name} if name else {}),
        **({"abbrev": abbrev} if abbrev else {}),
    )


def _wish(role_name, league, rank=1):
    return {"rank": rank, "role_name": role_name, "league": league}


def _volunteer(tournament, sport, *, time=3, wishes=(), role_league=None, grant=True, **extra):
    """A volunteer with a login, the sport's Document reviewer role (a ``Reviewer`` row in each
    of its leagues), a review time, wishes and optionally a volunteer role of ``role_league``."""
    volunteer = VolunteerFactory(
        tournament=tournament,
        review_time=time,
        preferred_roles=list(wishes),
        staff_roles=[REVIEWER_ROLES[sport]] if grant else [],
        **extra,
    )
    if role_league is not None:
        VolunteerAssignmentFactory(
            volunteer=volunteer,
            role=VolunteerRoleFactory(tournament=tournament, league=role_league),
        )
    sync_reviewer_rows(tournament)
    return volunteer


def _names(league):
    return {volunteer.pk for _reviewer, volunteer in eligible_reviewers(league)}


# ---------------------------------------------------------------------------
# Eligibility
# ---------------------------------------------------------------------------


def test_rescue_reviewers_need_a_document_reviewer_wish_for_the_league():
    tournament = TournamentFactory()
    line = _league(tournament, "rescue", "Rescue Line", "RL")
    maze = _league(tournament, "rescue", "Rescue Maze", "RM")
    wished = _volunteer(
        tournament, "rescue", wishes=[_wish("Rescue Line document reviewer", "Rescue Line")]
    )
    shouty = _volunteer(
        tournament, "rescue", wishes=[_wish("RESCUE LINE DOCUMENT REVIEWER", "rescue line")]
    )
    other_league = _volunteer(
        tournament, "rescue", wishes=[_wish("Rescue Maze document reviewer", "Rescue Maze")]
    )
    not_a_reviewer_wish = _volunteer(
        tournament, "rescue", wishes=[_wish("Rescue Line referee", "Rescue Line")]
    )
    general = _volunteer(tournament, "rescue", wishes=[_wish("Document reviewer", None)])
    nothing = _volunteer(tournament, "rescue")

    assert _names(line) == {wished.pk, shouty.pk}
    assert _names(maze) == {other_league.pk}
    assert not {not_a_reviewer_wish.pk, general.pk, nothing.pk} & (_names(line) | _names(maze))


def test_rescue_ignores_a_league_volunteer_role():
    tournament = TournamentFactory()
    line = _league(tournament, "rescue", "Rescue Line", "RL")
    _volunteer(tournament, "rescue", role_league=line)

    assert _names(line) == set()


@pytest.mark.parametrize("sport", ["soccer", "onstage"])
def test_soccer_and_onstage_reviewers_need_a_role_of_the_league_not_a_wish(sport):
    tournament = TournamentFactory()
    league = _league(tournament, sport)
    other = _league(tournament, sport)
    holder = _volunteer(tournament, sport, role_league=league)
    elsewhere = _volunteer(tournament, sport, role_league=other)
    wish_only = _volunteer(tournament, sport, wishes=[_wish("Document reviewer", league.name)])
    general_role = _volunteer(tournament, sport)
    VolunteerAssignmentFactory(
        volunteer=general_role, role=VolunteerRoleFactory(tournament=tournament, league=None)
    )

    assert _names(league) == {holder.pk}
    assert _names(other) == {elsewhere.pk}
    assert wish_only.pk not in _names(league) | _names(other)
    assert general_role.pk not in _names(league) | _names(other)


def test_a_volunteer_needs_a_login_the_reviewer_role_and_a_review_time():
    tournament = TournamentFactory()
    league = _league(tournament, "soccer")
    ok = _volunteer(tournament, "soccer", role_league=league)
    no_time = _volunteer(tournament, "soccer", role_league=league)
    no_time.review_time = None
    no_time.save()
    _volunteer(tournament, "soccer", role_league=league, grant=False)  # no reviewer role
    no_login = VolunteerFactory(tournament=tournament, review_time=4)
    VolunteerAssignmentFactory(
        volunteer=no_login, role=VolunteerRoleFactory(tournament=tournament, league=league)
    )
    _volunteer(tournament, "onstage", role_league=league)  # the onstage grant has no soccer row
    other_tournament = _volunteer(TournamentFactory(), "soccer")

    assert _names(league) == {ok.pk}
    assert other_tournament.pk not in _names(league)


# ---------------------------------------------------------------------------
# The proposal
# ---------------------------------------------------------------------------


def _soccer_world(reviewers=4, teams=3, sections=2):
    tournament = TournamentFactory(is_public=False)
    league = _league(tournament, "soccer")
    document = DocumentFactory(league=league, name="TDP")
    blocks = [ReviewBlockFactory(document=document) for _ in range(sections)]
    volunteers = [
        _volunteer(tournament, "soccer", time=3, role_league=league) for _ in range(reviewers)
    ]
    team_rows = [TeamFactory(league=league, name=f"Team {i}") for i in range(teams)]
    return tournament, league, document, blocks, volunteers, team_rows


def test_the_proposal_gives_every_team_three_distinct_reviewers():
    _t, _unused, document, _blocks, _volunteers, teams = _soccer_world()

    proposal = build_proposal(document)

    assert proposal.short == []
    per_team = {team: [r for t, r in proposal.pairs if t == team] for team in teams}
    assert all(len(set(reviewers)) == 3 for reviewers in per_team.values())
    assert sum(row.total for row in proposal.reviewers) == 9


def test_a_conflicted_reviewer_is_left_out_and_a_short_team_says_why():
    _t, _unused, document, _blocks, volunteers, teams = _soccer_world(reviewers=3)
    TeamContact.objects.create(team=teams[0], email=volunteers[0].user.email)

    proposal = build_proposal(document)

    assert not any(t == teams[0] and r.user == volunteers[0].user for t, r in proposal.pairs)
    (short,) = proposal.short
    assert short.team == teams[0] and short.have == 2
    assert "conflict of interest" in short.reason


def test_without_eligible_reviewers_every_team_is_short():
    tournament = TournamentFactory(is_public=False)
    league = _league(tournament, "soccer")
    document = DocumentFactory(league=league, name="TDP")
    ReviewBlockFactory(document=document)
    TeamFactory(league=league)

    proposal = build_proposal(document)

    assert proposal.pairs == [] and len(proposal.short) == 1
    assert "No eligible reviewer" in proposal.short[0].reason


def test_existing_assignments_count_including_all_team_ones():
    _t, _unused, document, blocks, volunteers, teams = _soccer_world(reviewers=4, teams=2)
    from documents.models import Reviewer

    first, second = (
        Reviewer.objects.get(user=v.user, league=document.league) for v in volunteers[:2]
    )
    ReviewAssignmentFactory(review_block=blocks[0], reviewer=first)  # all teams
    ReviewAssignmentFactory(review_block=blocks[0], reviewer=second, team=teams[0])

    proposal = build_proposal(document)

    new = {(t.pk, r.pk) for t, r in proposal.pairs}
    assert (teams[0].pk, first.pk) not in new and (teams[1].pk, first.pk) not in new
    assert (teams[0].pk, second.pk) not in new
    assert len(proposal.pairs) == (3 - 2) + (3 - 1)


# ---------------------------------------------------------------------------
# The view: preview, then apply
# ---------------------------------------------------------------------------


def _url(tournament):
    return reverse("documents:reviewers", kwargs={"slug": tournament.slug})


def test_the_preview_shows_the_proposal_and_saves_nothing(client):
    tournament, _unused, document, _blocks, volunteers, teams = _soccer_world(reviewers=2)
    volunteers[0].review_time = 5
    volunteers[0].preferred_roles = [_wish("Document reviewer", None)]
    volunteers[0].save()
    login_host(client, tournament)

    page = client.post(_url(tournament), {"action": "auto_preview", "document": document.pk})

    assert page.status_code == 200
    html = page.content.decode()
    assert volunteers[0].full_name in html and "1. Document reviewer" in html
    assert "stay below 3 reviewers" in html and teams[0].name in html
    assert len(page.context["proposal"].pairs) == 6
    assert not ReviewAssignment.objects.exists()


def test_applying_writes_every_section_audited_and_a_rerun_adds_nothing(client):
    tournament, _unused, document, blocks, _volunteers, _teams = _soccer_world()
    login_host(client, tournament)
    post = {"action": "auto_apply", "document": document.pk}

    resp = client.post(_url(tournament), post)

    assert resp.status_code == 302
    assert ReviewAssignment.objects.count() == 9 * len(blocks)
    entry = LogEntry.objects.filter(content_type__model="reviewassignment").first()
    assert entry.additional_data["auto_assigned"] is True
    assert any("Auto-assigned 9" in str(m) for m in get_messages(resp.wsgi_request))

    again = client.post(_url(tournament), post)

    assert ReviewAssignment.objects.count() == 9 * len(blocks)
    assert any("Nothing to assign" in str(m) for m in get_messages(again.wsgi_request))


def test_applying_recomputes_and_ignores_posted_proposals(client):
    tournament, _unused, document, _blocks, volunteers, teams = _soccer_world(
        reviewers=3, teams=1, sections=1
    )
    login_host(client, tournament)
    from documents.models import Reviewer

    stranger = Reviewer.objects.get(user=volunteers[0].user)

    client.post(
        _url(tournament),
        {
            "action": "auto_apply",
            "document": document.pk,
            "reviewer": [stranger.pk],
            "team": [999999],
        },
    )

    assert set(ReviewAssignment.objects.values_list("team_id", flat=True)) == {teams[0].pk}
    assert ReviewAssignment.objects.count() == 3


def test_another_sports_committee_cannot_auto_assign(client):
    tournament, _unused, document, _blocks, _volunteers, _teams = _soccer_world()
    client.force_login(add_staff(tournament, "rescue.committee"))

    for action in ("auto_preview", "auto_apply"):
        resp = client.post(_url(tournament), {"action": action, "document": document.pk})
        assert resp.status_code == 403
    assert not ReviewAssignment.objects.exists()


def test_with_every_rule_off_a_contact_is_not_a_conflict():
    from documents.conflicts import save_rules

    _t, league, document, _blocks, volunteers, teams = _soccer_world(reviewers=3)
    TeamContact.objects.create(team=teams[0], email=volunteers[0].user.email)
    save_rules(league.tournament, set())

    proposal = build_proposal(document)

    assert proposal.short == []
    assert sum(1 for t, _r in proposal.pairs if t == teams[0]) == 3


def test_an_unconfirmed_conflicted_assignment_does_not_count_toward_the_target():
    _t, _league, document, blocks, volunteers, teams = _soccer_world(reviewers=4)
    TeamContact.objects.create(team=teams[0], email=volunteers[0].user.email)
    from documents.models import Reviewer

    conflicted = Reviewer.objects.get(user=volunteers[0].user, league=document.league)
    for block in blocks:  # an all-teams assignment: skipped for teams[0]
        ReviewAssignmentFactory(review_block=block, reviewer=conflicted)

    proposal = build_proposal(document)

    assert sum(1 for t, _r in proposal.pairs if t == teams[0]) == 3


def test_apply_proposal_counts_new_pairs_only_and_logs_every_row():
    _t, _league, document, blocks, _volunteers, _teams = _soccer_world()
    proposal = build_proposal(document)

    assert apply_proposal(proposal) == 9
    assert ReviewAssignment.objects.count() == 9 * len(blocks)
    logged = LogEntry.objects.filter(
        content_type__model="reviewassignment", action=LogEntry.Action.CREATE
    )
    assert logged.count() == 9 * len(blocks)
    assert apply_proposal(proposal) == 0
    assert ReviewAssignment.objects.count() == 9 * len(blocks)
    assert logged.count() == 9 * len(blocks)


def test_apply_proposal_writes_the_rows_in_one_insert_however_many_teams():
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    for teams in (2, 8):
        _t, _league, document, _blocks, _volunteers, _teams = _soccer_world(
            reviewers=4, teams=teams
        )
        proposal = build_proposal(document)
        with CaptureQueriesContext(connection) as queries:
            apply_proposal(proposal)
        inserts = [
            q["sql"]
            for q in queries
            if q["sql"].startswith('INSERT INTO "documents_reviewassignment"')
        ]
        assert len(inserts) == 1


def test_a_declared_conflict_does_not_count_and_the_reviewer_is_not_proposed_again():
    from django.utils import timezone

    from documents.models import Reviewer
    from documents.tests.factories import ReviewFactory, SubmissionFactory

    _t, _league, document, blocks, volunteers, teams = _soccer_world(reviewers=4, teams=1)
    (team,) = teams
    assigned = [Reviewer.objects.get(user=v.user, league=document.league) for v in volunteers[:3]]
    for reviewer in assigned:
        for block in blocks:
            ReviewAssignmentFactory(review_block=block, reviewer=reviewer, team=team)
    submission = SubmissionFactory(team=team, document=document)
    ReviewFactory(
        submission=submission, reviewer=assigned[0].user, conflict_declared_at=timezone.now()
    )

    proposal = build_proposal(document)

    assert [(t, r.user) for t, r in proposal.pairs] == [(team, volunteers[3].user)]

    ReviewAssignment.objects.filter(reviewer=assigned[0]).delete()
    again = build_proposal(document)

    assert [(t, r.user) for t, r in again.pairs] == [(team, volunteers[3].user)]
