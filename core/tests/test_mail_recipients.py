"""P-M15a: the recipient rule (audience x hand-in filter), without a screen."""

import pytest
from django.utils import timezone

from core.mail.recipients import evaluate
from core.models import TeamContact
from core.tests.factories import (
    LeagueFactory,
    PersonFactory,
    RoleAssignmentFactory,
    RoleFactory,
    TeamFactory,
    TournamentFactory,
    UserFactory,
)
from documents.tests.factories import DocumentFactory, SubmissionFactory
from soccer.models import RefereeLeagueEligibility
from soccer.tests.factories import RefereeFactory
from tests.helpers import give_permission
from tests.world import module_world

pytestmark = pytest.mark.django_db


def build_world():
    t = TournamentFactory()
    se = LeagueFactory(tournament=t, abbrev="SE", league_type="soccer")
    sl = LeagueFactory(tournament=t, abbrev="SL", league_type="soccer")
    rl = LeagueFactory(tournament=t, abbrev="RL", league_type="rescue")
    poster = DocumentFactory(league=se, name="Poster", requirement="required")
    DocumentFactory(league=se, name="Short-form video")
    done = TeamFactory(league=se, name="Done")
    gap = TeamFactory(league=se, name="Gap")
    other = TeamFactory(league=sl, name="Lightweight")
    rescue_team = TeamFactory(league=rl, name="Rescuers")
    for team, kind in ((done, "mentor"), (gap, "mentor"), (gap, "member"), (other, "mentor")):
        TeamContact.objects.create(team=team, email=f"{kind}.{team.pk}@x.test", kind=kind)
    TeamContact.objects.create(team=rescue_team, email="r@x.test", kind="mentor")
    SubmissionFactory(team=done, document=poster, submitted_at=timezone.now())
    # "video" is optional: handed in by nobody, so both SE teams "still have" it
    ref = RefereeFactory(tournament=t, person__email="ref@x.test")
    RefereeLeagueEligibility.objects.create(referee=ref, league=se)
    host = UserFactory(email="chris@x.test")
    return dict(t=t, se=se, sl=sl, rl=rl, done=done, gap=gap, other=other, ref=ref, host=host)


world = module_world(build_world)


def _names(r):
    return [hit.team.name for hit in r.teams]


AUDIENCES = {
    "se_teams": lambda w: {"sections": [{"kind": "teams", "leagues": [w["se"].pk]}]},
    "se_teams_mentors": lambda w: {
        "sections": [{"kind": "teams", "leagues": [w["se"].pk], "contacts": ["mentor"]}]
    },
    "soccer_all": lambda w: {"disciplines": ["soccer"]},
    "mix": lambda w: {
        "sections": [
            {"kind": "teams", "leagues": [w["se"].pk]},
            {"kind": "referees", "discipline": "soccer", "leagues": [w["se"].pk]},
        ],
        "people": [w["host"].pk],
    },
}


@pytest.mark.parametrize(
    "audience,handin",
    [
        # Each audience shape unfiltered; the filters on the audience that reaches a league with
        # no items (Lightweight: complete) and on the one with referees and people (untouched).
        ("se_teams", "any"),
        ("se_teams_mentors", "any"),
        ("soccer_all", "any"),
        ("soccer_all", "missing"),
        ("soccer_all", "complete"),
        ("mix", "any"),
        ("mix", "missing"),
    ],
)
def test_the_filter_narrows_teams_only(world, audience, handin):
    """The filter never touches the other sections."""
    rule = {"audience": AUDIENCES[audience](world), "handin": handin, "items": ["Poster"]}
    result = evaluate(rule, tournament=world["t"])
    unfiltered = evaluate({**rule, "handin": "any"}, tournament=world["t"])
    assert result.referees == unfiltered.referees
    assert result.users == unfiltered.users
    expected = {
        "any": set(_names(unfiltered)),
        # A team of a league with no items (Lightweight) has nothing to hand in: complete.
        "missing": {n for n in _names(unfiltered) if n == "Gap"},
        "complete": {n for n in _names(unfiltered) if n != "Gap"},
    }[handin]
    assert set(_names(result)) == expected
    counts = result.counts
    assert counts["addresses"] == len(list(result))
    assert counts["teams"] == len(result.teams)


@pytest.mark.sweep
def test_missing_items_are_named_and_contacts_come_by_kind(world):
    rule = {"audience": AUDIENCES["se_teams"](world), "handin": "any"}
    result = evaluate(rule, tournament=world["t"])
    gap = next(h for h in result.teams if h.team.name == "Gap")
    assert set(gap.missing) == {"Poster", "Short-form video"}
    done = next(h for h in result.teams if h.team.name == "Done")
    assert done.missing == ["Short-form video"]
    assert result.counts["members"] == 1 and result.counts["mentors"] == 2
    mentors_only = evaluate(
        {"audience": AUDIENCES["se_teams_mentors"](world)}, tournament=world["t"]
    )
    assert mentors_only.counts["members"] == 0 and mentors_only.counts["mentors"] == 2


@pytest.mark.sweep
def test_an_item_list_narrows_what_missing_means(world):
    rule = {
        "audience": AUDIENCES["se_teams"](world),
        "handin": "missing",
        "items": ["Short-form video"],
    }
    assert set(_names(evaluate(rule, tournament=world["t"]))) == {"Done", "Gap"}
    rule["items"] = ["Poster"]
    assert _names(evaluate(rule, tournament=world["t"])) == ["Gap"]


def test_excluded_teams_are_left_out(world):
    rule = {"audience": AUDIENCES["se_teams"](world), "excluded": [world["gap"].pk]}
    assert _names(evaluate(rule, tournament=world["t"])) == ["Done"]


@pytest.mark.sweep
def test_other_sections_resolve_and_deduplicate(world):
    t = world["t"]
    se_vol = PersonFactory(tournament=t, email="v1@x.test")
    RoleAssignmentFactory(person=se_vol, role=RoleFactory(tournament=t, league=world["se"]))
    general = PersonFactory(tournament=t, email="gen@x.test")
    RoleAssignmentFactory(person=general, role=RoleFactory(tournament=t, league=None))
    twin = t.referees.get().person  # the referee's person, with a role too
    RoleAssignmentFactory(person=twin, role=RoleFactory(tournament=t, league=world["se"]))
    committee = UserFactory(email="comm@x.test")
    give_permission(committee, t, "soccer.committee")
    audience = {
        "sections": [
            {"kind": "referees", "discipline": "soccer", "leagues": [world["se"].pk]},
            {"kind": "volunteers", "discipline": "soccer", "all": True},
            {"kind": "volunteers", "discipline": None, "all": True},
        ]
    }
    result = evaluate({"audience": audience}, tournament=t)
    assert [p["email"] for p in result.referees] == ["ref@x.test"]
    assert sorted(p["email"] for p in result.volunteers) == ["gen@x.test", "v1@x.test"]
    assert [p["email"] for p in result.users] == ["comm@x.test"]
    assert result.counts["addresses"] == 4


def test_evaluate_takes_the_tournament_first_too_and_an_empty_rule_reaches_nobody(world):
    rule = {"audience": AUDIENCES["se_teams"](world)}
    assert len(evaluate(world["t"], rule)) == len(evaluate(rule, tournament=world["t"]))
    assert len(evaluate({}, tournament=world["t"])) == 0
