"""Election rules: the default graphs against the code they replaced, rules a board changed,
the reasons, the sentences, the Federation's requirements and the pages."""

import copy
import datetime
import json

import pytest
from django.urls import reverse
from django.utils import timezone

from core.rule_graph import model
from core.rule_graph.check import check
from core.tests.factories import UserFactory
from regional import board, electorate, leagues
from regional.bylaws import drafts, template
from regional.models import BylawsVersion, Election, Member, Seat, StandInTeam
from regional.rules import defaults, federation
from regional.rules.evaluation import ask
from regional.rules.sentences import sentence
from regional.tests.factories import (
    ElectionFactory,
    InstitutionFactory,
    MemberFactory,
    RegionFactory,
    SeatFactory,
    StandInTeamFactory,
)

pytestmark = pytest.mark.django_db

TODAY = datetime.date(2027, 1, 1)


def _day(text: str) -> datetime.date:
    return datetime.date.fromisoformat(text)


def _adopt(region, **rules) -> BylawsVersion:
    return BylawsVersion.objects.create(
        region=region,
        number=1,
        settings={},
        rules=rules,
        text="",
        state=BylawsVersion.State.ADOPTED,
        proposed_by=region.created_by,
        adopted_on=TODAY,
    )


def _with(key: str, node: str, **settings) -> dict:
    """The default rule ``key`` with other settings on one of its boxes."""
    graph = defaults.default_graph(key)
    next(n for n in graph["nodes"] if n["id"] == node)["settings"].update(settings)
    return graph


def _board_votes(key: str = "league_rep_vote") -> dict:
    """A who-votes rule that gives every board member one vote."""
    graph = defaults.default_graph("motion_vote")
    graph["name"] = defaults.BY_KEY[key].title
    return graph


# ---- the default rules against the code they replaced ------------------------------------------


def _old_chair_bar(member, branch, today) -> bool:
    """``regional.board.chair_bar`` as it was before the rules were graphs."""
    terms = sorted(
        Seat.objects.filter(member=member, role=Seat.Role.CHAIR, branch=branch),
        key=lambda seat: seat.starts_on,
    )
    in_a_row, free_from = 0, None
    for seat in terms:
        in_a_row = 1 if free_from is None or seat.starts_on >= free_from else in_a_row + 1
        free_from = board.term_end(seat.last_day, 1) + datetime.timedelta(days=2)
    return in_a_row >= 2 and today < free_from


def _old_slots(election) -> set[tuple[str, int]]:
    """``regional.electorate.slots`` as it was, as ``(slot key, account)``."""
    if election.kind == Election.Kind.LEAGUE_REP:
        teams = StandInTeam.objects.filter(
            region=election.region,
            league=election.league,
            confirmed_at__isnull=False,
            institution__confirmed_at__isnull=False,
        )
        return {(f"team-{team.pk}", team.mentor_id) for team in teams}
    return {
        ("me", seat.member.user_id)
        for seat in board.current_seats(election.region)
        if election.kind != Election.Kind.CHAIR or seat.branch == election.branch
    }


@pytest.mark.parametrize(
    ("terms", "today"),
    [
        ([], "2027-01-01"),
        ([("2020-01-01", "2022-12-31")], "2023-01-01"),
        ([("2020-01-01", "2022-12-31"), ("2023-01-01", "2025-12-31")], "2025-06-01"),
        ([("2020-01-01", "2022-12-31"), ("2023-01-01", "2025-12-31")], "2026-12-31"),
        ([("2020-01-01", "2022-12-31"), ("2023-01-01", "2025-12-31")], "2027-01-01"),
        # Half a year out is no break: the next term is still the second in a row.
        ([("2020-01-01", "2022-12-31"), ("2023-07-01", "2026-06-30")], "2026-07-01"),
        ([("2020-01-01", "2022-12-31"), ("2024-01-01", "2026-12-31")], "2027-01-01"),
        # Three in a row, and the day the year of break is over (after a 29 February).
        ([("2015-01-01", "2017-12-31"), ("2018-01-01", "2020-12-31"), ("2021-01-01", "2024-02-29")], "2025-02-28"),
        ([("2015-01-01", "2017-12-31"), ("2018-01-01", "2020-12-31"), ("2021-01-01", "2024-02-29")], "2025-03-01"),
    ],
)  # fmt: skip
def test_the_default_chair_rule_bars_whom_the_old_code_barred(terms, today):
    member = MemberFactory()
    for start, end in terms:
        SeatFactory(member=member, role=Seat.Role.CHAIR, starts_on=_day(start), ends_on=_day(end))
    # Neither chair terms: a plain seat, and a chair's term in the other branch.
    SeatFactory(member=member, starts_on=_day("2010-01-01"), ends_on=_day("2030-01-01"))
    SeatFactory(
        member=member,
        role=Seat.Role.CHAIR,
        branch=leagues.MAJOR,
        starts_on=_day("2026-01-01"),
        ends_on=_day("2028-12-31"),
    )

    barred = bool(board.chair_bar(member, leagues.JUNIOR, _day(today)))

    assert barred is _old_chair_bar(member, leagues.JUNIOR, _day(today))


def _world():
    """A region with every case the old code told apart; returns it with its people by name."""
    region = RegionFactory()
    today = timezone.localdate()
    people = {name: MemberFactory(region=region, name=name) for name in ("Ann", "Ben", "Cy", "Di")}
    SeatFactory(member=people["Ann"], role=Seat.Role.CHAIR)
    SeatFactory(member=people["Ann"], branch=leagues.MAJOR)  # two seats, one person
    SeatFactory(member=people["Ben"], branch=leagues.MAJOR)
    # A seat that ended yesterday, and one its holder left.
    SeatFactory(member=people["Cy"], ends_on=today - datetime.timedelta(days=1))
    SeatFactory(member=people["Di"], left_on=today - datetime.timedelta(days=1))
    school = InstitutionFactory(region=region)
    unconfirmed = InstitutionFactory(region=region, confirmed_at=None)
    StandInTeamFactory.create_batch(2, institution=school, mentor=people["Ben"].user)
    StandInTeamFactory(institution=school, mentor=people["Cy"].user, league="junior-rescue")
    StandInTeamFactory(institution=school, mentor=people["Di"].user, confirmed_at=None)
    StandInTeamFactory(institution=unconfirmed, mentor=people["Di"].user)
    StandInTeamFactory(institution=school, mentor=UserFactory())  # a mentor with no other part
    StandInTeamFactory()  # another region's
    return region, people


@pytest.mark.parametrize(
    ("kind", "branch", "league"),
    [
        (Election.Kind.LEAGUE_REP, leagues.JUNIOR, "junior-soccer"),
        (Election.Kind.LEAGUE_REP, leagues.JUNIOR, "junior-rescue"),
        (Election.Kind.LEAGUE_REP, leagues.JUNIOR, "junior-onstage"),
        (Election.Kind.CHAIR, leagues.JUNIOR, ""),
        (Election.Kind.CHAIR, leagues.MAJOR, ""),
        (Election.Kind.MOTION, "", ""),
    ],
)
def test_the_default_rules_give_the_votes_the_old_code_gave(kind, branch, league):
    region, people = _world()
    election = ElectionFactory(region=region, kind=kind, branch=branch, league=league)

    found = electorate.slots(election)

    assert {(slot.key, slot.user_id) for slot in found} == _old_slots(election)
    assert len(found) == len(_old_slots(election))
    if kind != Election.Kind.MOTION:
        # Everybody with a part in the region may stand (none of them was chair twice).
        outsider = Member(user=UserFactory())
        assert [electorate.standing_bar(election, m) for m in people.values()] == [""] * 4
        assert "has no part in" in electorate.standing_bar(election, outsider)


# ---- rules a board changed ------------------------------------------------------------------------


def test_a_changed_rule_changes_who_may_stand_and_who_votes():
    election = ElectionFactory()
    region = election.region
    twice = MemberFactory(region=region)
    today = timezone.localdate()
    for years in (4, 1):
        SeatFactory(
            member=twice,
            role=Seat.Role.CHAIR,
            starts_on=today.replace(year=today.year - years, month=1, day=1),
            ends_on=today.replace(year=today.year - years + 2, month=12, day=31),
        )
    StandInTeamFactory(institution=InstitutionFactory(region=region))
    chair = ElectionFactory(region=region, kind=Election.Kind.CHAIR, league="")
    before = (electorate.standing_bar(chair, twice), electorate.slots(election))

    _adopt(
        region,
        chair_stand=_with("chair_stand", "limit", value="3"),
        league_rep_vote=_board_votes(),
    )

    assert before[0] and [slot.key for slot in before[1]] != ["me"]
    assert electorate.standing_bar(chair, twice) == ""
    assert [(slot.key, slot.user_id) for slot in electorate.slots(election)] == [
        ("me", twice.user_id)
    ]


# ---- reasons and sentences ------------------------------------------------------------------------


def test_a_refusal_names_what_each_deciding_box_found():
    region = RegionFactory(name="Lantern Coast")
    member = MemberFactory(region=region, name="Ilse Brandt")
    for start, end in (("2021-01-01", "2023-12-31"), ("2024-01-01", "2026-12-31")):
        SeatFactory(member=member, role=Seat.Role.CHAIR, starts_on=_day(start), ends_on=_day(end))
    election = ElectionFactory(region=region, kind=Election.Kind.CHAIR, league="")
    outsider = UserFactory(first_name="Gus", last_name="Petek")

    refusal = board.chair_bar(member, leagues.JUNIOR, _day("2027-06-01"))
    answer = ask("chair_stand", defaults.default_graph("chair_stand"), outsider, election)

    assert refusal == (
        "Ilse Brandt has been chair of the Junior branch for 2 terms in a row. "
        "Ilse Brandt's last term as chair of the Junior branch ended less than 1 year ago."
    )
    assert (answer.yes, answer.reason) == (
        False,
        "Gus Petek has no part in Lantern Coast (founder, institution admin, mentor of a team "
        "or board member).",
    )
    assert [said.label for said in answer.said] == ["Has a part in the region"]
    assert ("Terms as chair of this branch, in a row", "0") in answer.facts


def test_a_rule_is_shown_as_a_sentence():
    changed = _with("chair_stand", "limit", value="3")
    either = defaults.default_graph("league_rep_stand")
    either["nodes"] += [
        {"id": "admin", "type": "institution_admin", "label": "", "settings": {}},
        {"id": "no", "type": "not", "label": "", "settings": {}},
        {"id": "or", "type": "or", "label": "", "settings": {}},
    ]
    either["links"] = defaults._links(
        ("fact.has", "or.inputs", "yesno"),
        ("admin.acts", "no.in", "yesno"),
        ("no.result", "or.inputs", "yesno"),
        ("or.result", "final.answer", "yesno"),
    )

    assert sentence("chair_stand", defaults.default_graph("chair_stand")) == (
        "Somebody who has a part in the region (founder, institution admin, mentor of a team or "
        "board member), if one of these is true: they have been chair of that branch for fewer "
        "than 2 terms in a row, or their last term as chair of that branch ended at least 1 year "
        "ago."
    )
    assert "for fewer than 3 terms in a row" in sentence("chair_stand", changed)
    assert sentence("league_rep_vote", defaults.default_graph("league_rep_vote")) == (
        "Each team of that league that its institution has confirmed, when a site admin has "
        "confirmed the institution. One vote for each team, cast by its mentor."
    )
    assert sentence("motion_vote", defaults.default_graph("motion_vote")) == (
        "Everybody who holds a seat on the board when voting opens. One vote each."
    )
    assert sentence("league_rep_stand", either) == (
        "Anybody, if one of these is true: they have a part in the region (founder, institution "
        "admin, mentor of a team or board member), or it is not true that they act for a "
        "confirmed institution of the region."
    )


# ---- the engine keeps the kinds of graph apart ------------------------------------------------------


def _codes(graph) -> set[tuple[str, str]]:
    return {(p.code, p.nodes[0] if p.nodes else "") for p in check(graph)}


@pytest.mark.parametrize("scope", ["line", "ranking", model.VOTE])
def test_the_boxes_of_an_election_rule_are_refused_in_other_graphs_and_theirs_here(scope):
    here = defaults.default_graph("league_rep_stand")
    here["nodes"] += [
        {"id": "tick", "type": "tick", "label": "", "settings": {}},
        {"id": "add", "type": "add", "label": "", "settings": {}},
        {"id": "score", "type": "result", "label": "", "settings": {}},
    ]
    other = model.empty_graph(scope, "Other")
    other["nodes"] += [
        {"id": "part", "type": "region_part", "label": "", "settings": {}},
        {"id": "stand", "type": "may_stand", "label": "", "settings": {}},
    ]

    assert {("wrong-scope", node) for node in ("tick", "add", "score")} <= _codes(here)
    assert ("wrong-scope", "fact") not in _codes(here)
    # A fact about a person fits both kinds of election rule; "May stand" only its own.
    refused = {"stand"} if scope == model.VOTE else {"part", "stand"}
    assert {node for code, node in _codes(other) if code == "wrong-scope"} == refused


def test_the_slot_manager_box_says_no_and_the_check_says_why():
    election = ElectionFactory()
    member = MemberFactory(region=election.region)
    graph = defaults._one_fact(
        defaults.BY_KEY["league_rep_stand"],
        "slot_position",
        "Is a trustee",
        "holds",
        position="trustee",
    )

    answer = ask("league_rep_stand", graph, member.user, election)

    assert (answer.yes, answer.reason) == (
        False,
        "The scoreboard cannot read the slot manager yet, so nobody counts as an RCF trustee.",
    )
    assert "slot-manager" in {p.code for p in check(graph)}
    assert defaults.unusable("league_rep_stand", graph) == ""


# ---- the pages ------------------------------------------------------------------------------------


def _url(region, name, **kwargs) -> str:
    return reverse(f"regional:{name}", kwargs={"slug": region.slug, **kwargs})


def _chair(client, region=None):
    region = region or RegionFactory()
    member = MemberFactory(region=region)
    SeatFactory(member=member, role=Seat.Role.CHAIR)
    client.force_login(member.user)
    return region, member


def _save(client, region, key: str, graph: dict, base: dict | None = None):
    base = base or defaults.default_graph(key)
    return client.post(
        _url(region, "rule_edit", rule=key),
        {"action": "save", "graph": json.dumps(graph), "base_hash": model.content_hash(base)},
    )


def test_everybody_reads_the_rules_and_their_graphs_and_nobody_changes_them_there(client):
    region = RegionFactory()

    rules = client.get(_url(region, "rules")).content.decode()
    graph = client.get(_url(region, "rule_graph", rule="chair_stand"))
    page = graph.content.decode()
    posted = client.post(_url(region, "rule_graph", rule="chair_stand"), {"action": "try"})

    assert "fewer than 2 terms in a row" in rules and "Propose a change" not in rules
    assert "One vote for each team, cast by its mentor." in rules
    assert (graph.status_code, "data-rg-readonly" in page) == (200, True)
    assert 'value="save"' not in page and "Try it on a person" not in page
    assert posted.status_code == 400
    assert client.get(_url(region, "rule_graph", rule="no_such_rule")).status_code == 404
    assert client.get(_url(region, "rule_edit", rule="chair_stand")).status_code == 302


def test_try_it_on_a_person_shows_the_facts_the_answer_and_the_reason(client):
    region, chair = _chair(client)
    outsider = MemberFactory(name="Gus Petek")  # of another region: not offered
    url = _url(region, "rule_graph", rule="chair_vote")

    page = client.post(
        url, {"action": "try", "try_run": str(chair.pk), "try_for": leagues.JUNIOR}
    ).content.decode()
    other = client.post(url, {"action": "try", "try_run": str(outsider.pk)}).content.decode()

    assert "Has a vote" in page and f"{chair.name} holds a seat in the Junior branch today." in page
    assert "<dt>Holds a seat in this branch</dt><dd>yes</dd>" in page
    assert "Pick a person first." in other and "Gus Petek" not in other


def test_a_rule_is_changed_in_the_draft_and_the_motion_names_it(client):
    region, _chair_member = _chair(client)
    graph = _with("chair_stand", "limit", value="3")

    editor = client.get(_url(region, "rule_edit", rule="chair_stand")).content.decode()
    saved = _save(client, region, "chair_stand", graph)
    draft = drafts.draft_of(region)
    stale = _save(client, region, "chair_stand", defaults.default_graph("chair_stand"))
    client.post(_url(region, "bylaws_draft_call"), {"token": draft.updated_at.isoformat()})
    motion = region.elections.get()
    page = client.get(_url(region, "election", pk=motion.pk)).content.decode()

    assert 'value="save"' in editor and "data-rg-readonly" not in editor
    assert (saved.status_code, stale.status_code) == (302, 409)
    assert draft.state == BylawsVersion.State.DRAFT and list(draft.rules) == ["chair_stand"]
    line = next(line for line in drafts.changes(draft) if "Election rule" in line)
    assert line.startswith("Election rule changed, who may stand as chair: Somebody who")
    assert "fewer than 2 terms in a row" in line and "→" in line
    assert line.endswith("for fewer than 3 terms in a row, or their last term as chair of that "
                         "branch ended at least 1 year ago.")  # fmt: skip
    assert line in motion.text
    assert "data-rule-changes" in page and "fewer than 3 terms in a row" in page
    # Nothing is in force before the vote.
    assert template.in_force(region)[1] is None


def test_rules_against_the_federation_are_flagged_and_saved_all_the_same(client):
    region, _chair_member = _chair(client)

    saved = _save(client, region, "league_rep_vote", _board_votes())
    draft = drafts.draft_of(region)
    on_bylaws = client.get(_url(region, "bylaws")).content.decode()
    on_editor = client.get(_url(region, "rule_edit", rule="league_rep_vote")).content.decode()
    client.post(_url(region, "bylaws_draft_call"), {"token": draft.updated_at.isoformat()})
    motion = region.elections.get()
    on_motion = client.get(_url(region, "election", pk=motion.pk)).content.decode()

    assert saved.status_code == 302
    assert draft.changed_clauses == ["rules_league_rep_vote"]
    assert region.bylaws.get().changed_clauses == ["rules_league_rep_vote"]
    warning = "the league representatives still represent the teams of their league in the region."
    for page in (on_bylaws, on_editor, on_motion):
        assert page.count("data-changed-rules") == 1 and warning in page
    assert "data-changed-clauses" not in on_motion
    # The default rules meet every requirement; each of these changes fails exactly one.
    assert federation.failed({}) == []
    assert federation.failed({"chair_vote": defaults.default_graph("league_rep_vote")}) == [
        "rules_chair_vote"
    ]
    assert federation.failed({"chair_stand": _with("chair_stand", "limit", value="3")}) == [
        "rules_chair_stand"
    ]
    by_person = _with("league_rep_vote", "final", votes="one")
    assert federation.failed({"league_rep_vote": by_person}) == ["rules_league_rep_vote"]


def test_a_graph_the_editor_refuses_is_not_saved(client):
    region, _chair_member = _chair(client)
    graph = defaults.default_graph("chair_vote")
    graph["links"] = []

    refused = _save(client, region, "chair_vote", graph)

    assert refused.status_code == 400
    assert "needs a link into" in refused.content.decode()
    assert drafts.draft_of(region) is None


def test_a_stored_graph_of_the_wrong_shape_never_breaks_a_page(client):
    region, chair = _chair(client)
    looped = defaults.default_graph("league_rep_stand")
    looped["links"] += copy.deepcopy(looped["links"])
    scoring = model.empty_graph("ranking", "A scoring graph")
    version = _adopt(
        region,
        chair_stand={"nodes": "none"},
        chair_vote=[1, 2],
        league_rep_stand=looped,
        league_rep_vote=scoring,
        motion_vote={**defaults.default_graph("motion_vote"), "nodes": [{"id": 7}]},
    )
    election = ElectionFactory(region=region)
    draft = drafts.new_draft(region, chair.user)
    draft.text = ""
    draft.save()
    pages = [_url(region, "rules"), _url(region, "bylaws"), _url(region, "bylaws_propose")]
    pages += [_url(region, "election", pk=election.pk)]
    for rule in defaults.RULES:
        pages += [
            _url(region, "rule_graph", rule=rule.key),
            _url(region, "rule_graph", rule=rule.key) + f"?version={version.number}",
            _url(region, "rule_edit", rule=rule.key),
        ]

    statuses = {url: client.get(url).status_code for url in pages}
    tried = client.post(
        _url(region, "rule_graph", rule="chair_stand"),
        {"action": "try", "try_run": str(chair.pk)},
    )

    assert set(statuses.values()) == {200}, statuses
    assert tried.status_code == 200
    assert electorate.slots(election) == []
    assert electorate.standing_bar(election, chair).startswith(
        "The rule “Who may stand as league representative” cannot be worked out:"
    )
    assert len(federation.failed(version.rules)) == len(federation.REQUIRED)
