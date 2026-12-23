"""Auto-assign for one document: who is eligible per sport, the proposal and its two-step view."""

import pytest
from auditlog.models import LogEntry
from django.contrib.messages import get_messages
from django.urls import reverse
from django.utils import timezone

from core.models import TeamContact
from core.roles import REVIEWER_ROLES
from core.tests.factories import (
    LeagueFactory,
    PersonFactory,
    RoleAssignmentFactory,
    RoleFactory,
    TeamFactory,
    TournamentFactory,
    add_staff,
)
from documents.auto_assign import build_proposal, eligible_reviewers
from documents.conflicts import save_rules
from documents.models import ReviewAssignment, Reviewer, ReviewOffer
from documents.tests.factories import (
    DocumentFactory,
    ReviewAssignmentFactory,
    ReviewBlockFactory,
    ReviewFactory,
    SubmissionFactory,
    login_host,
)
from tests.world import module_world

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


def _volunteer(tournament, sport, *, wishes=(), role_league=None, grant=True, **extra):
    """A volunteer with a login, the sport's Document reviewer role (a ``Reviewer`` row in each
    of its leagues), wishes and optionally a volunteer role of ``role_league``."""
    volunteer = PersonFactory(
        tournament=tournament,
        preferred_roles=list(wishes),
        staff_roles=[REVIEWER_ROLES[sport]] if grant else [],
        **extra,
    )
    if role_league is not None:
        RoleAssignmentFactory(
            person=volunteer,
            role=RoleFactory(tournament=tournament, league=role_league),
        )

    return volunteer


def _names(league):
    return {volunteer.pk for _reviewer, volunteer in eligible_reviewers(league)}


# ---------------------------------------------------------------------------
# Eligibility
# ---------------------------------------------------------------------------


def test_rescue_reviewers_need_a_document_reviewer_wish_or_a_number_for_the_league():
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
    league_role = _volunteer(tournament, "rescue", role_league=line)  # a league role is no wish
    sport_wish = _volunteer(tournament, "rescue", wishes=[_wish("Rescue: Document reviewer", None)])
    offered = _volunteer(tournament, "rescue")
    ReviewOffer.objects.create(
        person=offered, document=ReviewBlockFactory(league=maze).document, count=4
    )

    assert _names(line) == {wished.pk, shouty.pk, sport_wish.pk}
    assert _names(maze) == {other_league.pk, sport_wish.pk, offered.pk}
    assert not {not_a_reviewer_wish.pk, general.pk, nothing.pk, league_role.pk} & (
        _names(line) | _names(maze)
    )


@pytest.mark.parametrize("sport", ["soccer", "onstage"])
def test_soccer_and_onstage_reviewers_need_a_role_of_the_league_not_a_wish(sport):
    tournament = TournamentFactory()
    league = _league(tournament, sport)
    other = _league(tournament, sport)
    holder = _volunteer(tournament, sport, role_league=league)
    elsewhere = _volunteer(tournament, sport, role_league=other)
    wish_only = _volunteer(tournament, sport, wishes=[_wish("Document reviewer", league.name)])
    general_role = _volunteer(tournament, sport)
    RoleAssignmentFactory(person=general_role, role=RoleFactory(tournament=tournament, league=None))

    assert _names(league) == {holder.pk}
    assert _names(other) == {elsewhere.pk}
    assert wish_only.pk not in _names(league) | _names(other)
    assert general_role.pk not in _names(league) | _names(other)


def test_a_soccer_number_counts_only_for_a_live_rubric_document_and_a_login_with_the_role():
    tournament = TournamentFactory()
    league = _league(tournament, "soccer")
    other = _league(tournament, "soccer")
    offered = _volunteer(tournament, "soccer")
    ReviewOffer.objects.create(
        person=offered, document=ReviewBlockFactory(league=league).document, count=4
    )
    off = DocumentFactory(league=league, name="Off", requirement="off")
    ReviewBlockFactory(document=off)
    bare = DocumentFactory(league=league, name="Bare")
    declined = _volunteer(tournament, "soccer")
    for document in (off, bare):
        ReviewOffer.objects.create(person=declined, document=document, count=9)
    ok = _volunteer(tournament, "soccer", role_league=league)
    _volunteer(tournament, "soccer", role_league=league, grant=False)  # no reviewer role
    no_login = PersonFactory(tournament=tournament)
    RoleAssignmentFactory(person=no_login, role=RoleFactory(tournament=tournament, league=league))
    _volunteer(tournament, "onstage", role_league=league)  # the onstage grant has no soccer row
    other_tournament = _volunteer(TournamentFactory(), "soccer")

    assert _names(league) == {offered.pk, ok.pk}
    assert _names(other) == set(), "a number is for one league's document"
    assert other_tournament.pk not in _names(league)


# ---------------------------------------------------------------------------
# The proposal
# ---------------------------------------------------------------------------


def _soccer_world(reviewers=4, teams=3, sections=2, count=10):
    """A soccer document with ``sections`` rubric sections, ``teams`` teams and ``reviewers``
    eligible reviewers who each can review ``count`` of it (None: no number)."""
    tournament = TournamentFactory(is_public=False)
    league = _league(tournament, "soccer")
    document = DocumentFactory(league=league, name="TDP")
    blocks = [ReviewBlockFactory(document=document) for _ in range(sections)]
    volunteers = [_volunteer(tournament, "soccer", role_league=league) for _ in range(reviewers)]
    if count is not None:
        for volunteer in volunteers:
            ReviewOffer.objects.create(person=volunteer, document=document, count=count)
    team_rows = [TeamFactory(league=league, name=f"Team {i}") for i in range(teams)]
    return tournament, league, document, blocks, volunteers, team_rows


def build_four():
    return _soccer_world()


def build_three():
    return _soccer_world(reviewers=3)


four = module_world(build_four)
three = module_world(build_three)


def _holder(volunteer, document):
    return Reviewer.objects.get(user=volunteer.user, league=document.league)


def test_the_proposal_gives_every_team_three_distinct_reviewers_within_their_numbers(four):
    _t, _unused, document, _blocks, volunteers, teams = four

    proposal = build_proposal(document)

    assert proposal.short == []
    per_team = {team: [r for t, r in proposal.pairs if t == team] for team in teams}
    assert all(len(set(reviewers)) == 3 for reviewers in per_team.values())
    assert sum(row.total for row in proposal.reviewers) == 9

    capped = ReviewOffer.objects.get(person=volunteers[0])
    capped.count = 1
    capped.save()

    proposal = build_proposal(document)

    per_user = {}
    for _team, reviewer in proposal.pairs:
        per_user[reviewer.user_id] = per_user.get(reviewer.user_id, 0) + 1
    assert per_user[volunteers[0].user_id] == 1, "nobody gets more teams than their number"
    assert len(proposal.pairs) == 9 and proposal.short == []
    (row,) = [r for r in proposal.reviewers if r.volunteer == volunteers[0]]
    assert row.offered == 1 and row.total == 1


def test_a_conflicted_reviewer_is_left_out_and_a_short_team_says_why(three):
    _t, _unused, document, _blocks, volunteers, teams = three
    TeamContact.objects.create(team=teams[0], email=volunteers[0].user.email)

    proposal = build_proposal(document)

    assert not any(t == teams[0] and r.user == volunteers[0].user for t, r in proposal.pairs)
    (short,) = proposal.short
    assert short.team == teams[0] and short.have == 2
    assert "conflict of interest" in short.reason

    save_rules(document.league.tournament, set())  # with every rule off a contact is no conflict

    proposal = build_proposal(document)

    assert proposal.short == []
    assert sum(1 for t, _r in proposal.pairs if t == teams[0]) == 3


def test_without_eligible_reviewers_every_team_is_short():
    tournament = TournamentFactory(is_public=False)
    league = _league(tournament, "soccer")
    document = DocumentFactory(league=league, name="TDP")
    ReviewBlockFactory(document=document)
    TeamFactory(league=league)

    proposal = build_proposal(document)

    assert proposal.pairs == [] and len(proposal.short) == 1
    assert "No eligible reviewer" in proposal.short[0].reason


def test_a_reviewer_without_a_number_for_the_document_gets_none_and_the_reason_says_so(four):
    _t, _unused, document, _blocks, volunteers, teams = four
    ReviewOffer.objects.filter(person=volunteers[0]).delete()
    other = DocumentFactory(league=document.league, name="Poster")
    ReviewOffer.objects.create(person=volunteers[1], document=other, count=50)
    ReviewOffer.objects.filter(person=volunteers[1], document=document).delete()

    proposal = build_proposal(document)

    users = {reviewer.user_id for _team, reviewer in proposal.pairs}
    assert volunteers[0].user_id not in users and volunteers[1].user_id not in users
    rows = {row.volunteer.pk: row for row in proposal.reviewers}
    assert rows[volunteers[0].pk].offered is None and rows[volunteers[0].pk].teams == []
    assert {short.team for short in proposal.short} == set(teams)
    assert all(
        "2 reviewer(s) entered no amount for this document" in short.reason
        for short in proposal.short
    )


def test_existing_assignments_count_but_not_an_unconfirmed_conflicted_or_declared_one(four):
    _t, _unused, document, blocks, volunteers, teams = four
    first, second, third = (_holder(v, document) for v in volunteers[:3])
    ReviewAssignmentFactory(review_block=blocks[0], reviewer=first)  # all teams
    ReviewAssignmentFactory(review_block=blocks[0], reviewer=second, team=teams[0])

    proposal = build_proposal(document)

    new = {(t.pk, r.pk) for t, r in proposal.pairs}
    assert all((t.pk, first.pk) not in new for t in teams)
    assert (teams[0].pk, second.pk) not in new
    assert len(proposal.pairs) == (3 - 2) + (3 - 1) + (3 - 1)

    # An all-teams assignment of a reviewer in conflict with a team is skipped for that team.
    ReviewAssignment.objects.all().delete()
    TeamContact.objects.create(team=teams[0], email=volunteers[0].user.email)
    for block in blocks:
        ReviewAssignmentFactory(review_block=block, reviewer=first)

    assert sum(1 for t, _r in build_proposal(document).pairs if t == teams[0]) == 3

    # A reviewer who declared a conflict does not count and is not proposed again.
    ReviewAssignment.objects.all().delete()
    team = teams[1]
    for reviewer in (first, second, third):
        for block in blocks:
            ReviewAssignmentFactory(review_block=block, reviewer=reviewer, team=team)
    ReviewFactory(
        submission=SubmissionFactory(team=team, document=document),
        reviewer=first.user,
        conflict_declared_at=timezone.now(),
    )

    def for_team():
        return [(t, r.user) for t, r in build_proposal(document).pairs if t == team]

    assert for_team() == [(team, volunteers[3].user)]
    ReviewAssignment.objects.filter(reviewer=first).delete()
    assert for_team() == [(team, volunteers[3].user)]


# ---------------------------------------------------------------------------
# The view: preview, then apply
# ---------------------------------------------------------------------------


def _url(tournament):
    return reverse("documents:reviewers", kwargs={"slug": tournament.slug})


def test_the_preview_shows_the_proposal_and_saves_nothing(client, four):
    tournament, _unused, document, _blocks, volunteers, teams = four
    for volunteer in volunteers[2:]:
        volunteer.delete()
    volunteers[0].preferred_roles = [_wish("Document reviewer", None)]
    volunteers[0].save()
    ReviewOffer.objects.filter(person=volunteers[1]).delete()
    login_host(client, tournament)

    page = client.post(_url(tournament), {"action": "auto_preview", "document": document.pk})

    assert page.status_code == 200
    html = page.content.decode()
    assert volunteers[0].full_name in html and "1. Document reviewer" in html
    assert "stay below 3 reviewers" in html and teams[0].name in html
    assert "no amount entered" in html and "entered no amount for this document" in html
    assert len(page.context["proposal"].pairs) == 3
    assert not ReviewAssignment.objects.exists()


def test_applying_writes_every_section_audited_recomputes_and_a_rerun_adds_nothing(client, four):
    tournament, _unused, document, blocks, volunteers, teams = four
    client.force_login(add_staff(tournament, "rescue.committee"))
    for action in ("auto_preview", "auto_apply"):
        resp = client.post(_url(tournament), {"action": action, "document": document.pk})
        assert resp.status_code == 403, "another sport's committee"
    assert not ReviewAssignment.objects.exists()
    login_host(client, tournament)
    post = {"action": "auto_apply", "document": document.pk}

    resp = client.post(
        _url(tournament),
        {**post, "reviewer": [_holder(volunteers[0], document).pk], "team": [999999]},
    )  # a posted proposal is ignored: the server computes its own

    assert resp.status_code == 302
    assert set(ReviewAssignment.objects.values_list("team_id", flat=True)) == {t.pk for t in teams}
    assert ReviewAssignment.objects.count() == 9 * len(blocks)
    logged = LogEntry.objects.filter(
        content_type__model="reviewassignment", action=LogEntry.Action.CREATE
    )
    assert logged.count() == 9 * len(blocks)
    assert logged.first().additional_data["auto_assigned"] is True
    assert any("Auto-assigned 9" in str(m) for m in get_messages(resp.wsgi_request))

    again = client.post(_url(tournament), post)

    assert ReviewAssignment.objects.count() == 9 * len(blocks)
    assert logged.count() == 9 * len(blocks)
    assert any("Nothing to assign" in str(m) for m in get_messages(again.wsgi_request))
