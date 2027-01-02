import logging
from urllib.parse import quote

import pytest
from django.contrib.messages import get_messages
from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.urls import reverse
from django.utils import timezone

from core.models import Stage, StageEntry, StageRound
from core.tests.factories import (
    StageEntryFactory,
    StageFactory,
    StageRoundFactory,
    TeamFactory,
    UserFactory,
)
from soccer.fixtures import FixtureEdits, FixtureGenerationError, plan_fixtures
from soccer.models import STAGE_TYPE_ROUND_ROBIN, STAGE_TYPE_SWISS, Match, SoccerStageConfig
from soccer.tests.factories import MatchFactory, SoccerStageConfigFactory
from soccer.views.swiss import build_next_round_plan
from tests.audit_guard import unlogged_writes
from tests.facets import facet, patched

pytestmark = pytest.mark.django_db


@pytest.fixture
def swiss(league):
    """``swiss(n)`` -> (stage, teams): a Swiss stage with no rounds, teams named T0..Tn-1."""

    def make(n=4, rounds=3, names=None):
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_SWISS)
        SoccerStageConfigFactory(stage=stage, swiss_rounds=rounds)
        teams = [TeamFactory(league=league, name=name) for name in names or _names(n)]
        for team in teams:
            StageEntryFactory(stage=stage, team=team)
        return stage, teams

    return make


def _names(n):
    return [f"T{i}" for i in range(n)]


def play_round(stage, index, pairs=(), byes=(), completed=True):
    """Round ``index``: each (home, away) pair won 1-0 by home, plus completed byes."""
    stage_round = StageRoundFactory(stage=stage, index=index)
    result = {}
    if completed:
        result = {"home_goals": 1, "away_goals": 0, "reported_at": timezone.now()}
    for home, away in pairs:
        MatchFactory(
            stage=stage,
            stage_round=stage_round,
            home_team=home,
            away_team=away,
            status=Match.Status.COMPLETED if completed else Match.Status.SCHEDULED,
            reported_by=UserFactory() if completed else None,
            **result,
        )
    for team in byes:
        MatchFactory(
            stage=stage,
            stage_round=stage_round,
            home_team=team,
            away_team=None,
            is_bye=True,
            status=Match.Status.COMPLETED,
            home_goals=10,
            away_goals=0,
        )


def play_round_1(stage, teams):
    pairs = list(zip(teams[::2], teams[1::2], strict=False))
    play_round(stage, 1, pairs, byes=teams[-1:] if len(teams) % 2 else ())


def _url(stage, name="tournament:stage_next_round_confirm"):
    kwargs = {"slug": stage.league.tournament.slug, "abbrev": stage.league.abbrev}
    return reverse(name, kwargs={**kwargs, "pk": stage.pk})


def _post(client, stage, fingerprint=None):
    if fingerprint is None:
        try:
            fingerprint = plan_fixtures(stage).fingerprint()
        except FixtureGenerationError:
            fingerprint = "x"  # the generator refuses before the preview matters
    return client.post(_url(stage, "tournament:stage_next_round"), {"fingerprint": fingerprint})


def _row(plan, label):
    for p in plan.preconditions:
        if p.label == label:
            return p
    raise AssertionError(f"No precondition {label!r} in {[p.label for p in plan.preconditions]}")


def _fails(plan):
    return [p.label for p in plan.preconditions if p.status == "fail"]


def test_the_confirm_page_and_the_post_of_a_ready_stage(host_client, swiss, caplog):
    """Four teams, round 1 complete: the page, the pairings, every refusal of the post and the
    generator's errors, each in its own rolled-back facet (one world instead of one per case)."""
    stage, teams = swiss()
    play_round_1(stage, teams)
    next_round = _url(stage, "tournament:stage_next_round")
    outdated = "preview is outdated, please review again"

    with facet("summary and the real pairings, no rematch"):
        resp = host_client.get(_url(stage))
        plan = resp.context["plan"]
        assert (plan.current_round_index, plan.target_round_index) == (1, 2)
        assert (plan.active_entry_count, plan.predicted_match_count) == (4, 2)
        assert plan.can_run
        assert plan.bye_recipient_name is None
        body = resp.content.decode()
        assert "Current round</dt><dd>1 of 3<" in body
        assert "Target round</dt><dd>2<" in body
        assert "Generate round 2" in body
        assert "Top of standings" in body
        assert "auto-bye" not in body.lower()
        assert "disabled" not in body
        assert 'id="fixture-preview"' in body
        proposal = plan.preview.proposal
        pairs = {
            frozenset({proposal.team_at(m.home_seat).pk, proposal.team_at(m.away_seat).pk})
            for m in proposal.matches
        }
        assert pairs == {
            frozenset({teams[0].pk, teams[2].pk}),
            frozenset({teams[1].pk, teams[3].pk}),
        }

    with facet("a withdrawn team is left out of the standings preview"):
        with unlogged_writes("test data: a withdrawn team"):
            stage.entries.filter(team=teams[0]).update(status=StageEntry.Status.WITHDRAWN)
        resp = host_client.get(_url(stage))
        names = [row.team_name for row in resp.context["plan"].top_standings]
        assert names and "T0" not in names
        body = resp.content.decode()
        start = body.find('<div class="panel-title">Top of standings</div>')
        assert start != -1
        assert "T0" not in body[start : body.find("</ol>", start)]

    with facet("the post creates the next round and links autoplace"):
        resp = _post(host_client, stage)
        assert resp["Location"] == _url(stage, "soccer:stage_progress")
        round_2 = StageRound.objects.get(stage=stage, index=2)
        assert round_2.matches.filter(is_bye=False).count() == 2
        assert not round_2.matches.filter(is_bye=True).exists()
        [flash] = [str(m) for m in get_messages(resp.wsgi_request)]
        assert "Generated round 2 with 2 matches." in flash
        assert f'<a href="{_url(stage, "tournament:stage_autoplace_confirm")}">' in flash
        assert "Schedule these matches." in flash

    with facet("a stale fingerprint writes nothing"):
        fingerprint = host_client.get(_url(stage)).context["plan"].fingerprint
        entry = stage.entries.get(team=teams[0])
        entry.status = StageEntry.Status.WITHDRAWN
        entry.save(update_fields=["status"])
        again = host_client.post(next_round, {"fingerprint": fingerprint})
        assert again.status_code == 200
        assert "changed since this preview" in again.context["error_message"]
        assert not StageRound.objects.filter(stage=stage, index=2).exists()

    with facet("a missing, wrong or absent fingerprint writes nothing"):
        for data in ({"fingerprint": ""}, {"fingerprint": "0" * 24}, None):
            resp = host_client.post(next_round, data)
            assert resp.status_code == 200, data
            assert outdated in resp.context["error_message"], data
            assert not StageRound.objects.filter(stage=stage, index=2, paired_at__isnull=False)

    with facet("an open previous round refuses the post"):
        play_round(stage, 2, [teams[:2]], completed=False)
        resp = _post(host_client, stage)
        assert resp.status_code == 200
        assert "Round 2 has 1 match without a result" in resp.content.decode()
        assert not StageRound.objects.filter(stage=stage, index=3).exists()

    with facet("the max rounds refuse the post and offer no stage edit"):
        for index in (2, 3):
            play_round(stage, index, [teams[:2], teams[2:]])
        resp = _post(host_client, stage)
        assert resp.status_code == 200
        assert _fails(resp.context["plan"]) == ["Within max rounds"]
        body = resp.content.decode()
        assert "already played the most Swiss rounds its current 4 teams allow (3)." in body
        assert _url(stage, "tournament:stage_edit") not in body
        assert not StageRound.objects.filter(stage=stage, index=4).exists()

    def boom(exc):
        def raiser(stage, *, actor=None, fingerprint=None, edits=None, confirmed_kinds=None):
            raise exc

        return raiser

    for exc, logged in (
        (FixtureGenerationError("domain-rejection"), False),
        (ValidationError("unexpected-from-match-save"), True),
    ):
        with facet(f"generator error {exc.messages[0]}"), patched() as p:
            p.monkeypatch.setattr("soccer.views.swiss.generate_swiss_round", boom(exc))
            caplog.clear()
            with caplog.at_level(logging.ERROR):
                resp = _post(host_client, stage)
            assert resp.status_code == 200
            assert exc.messages[0] in resp.content.decode()
            assert "plan" in resp.context
            errors = [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
            assert any("Unexpected ValidationError" in m for m in errors) is logged

    with facet("an integrity error is logged and hidden"), patched() as p:
        secret = IntegrityError("UNIQUE constraint failed: secret-schema-detail")
        p.monkeypatch.setattr("soccer.views.swiss.generate_swiss_round", boom(secret))
        caplog.clear()
        with caplog.at_level(logging.ERROR):
            resp = _post(host_client, stage)
        body = resp.content.decode()
        assert resp.status_code == 200
        assert "database integrity error" in body
        assert "site administrators" in body
        assert "secret-schema-detail" not in body
        assert any(
            "IntegrityError" in r.getMessage() and "secret-schema-detail" in r.getMessage()
            for r in caplog.records
        )
        assert not StageRound.objects.filter(stage=stage, index=2).exists()


def test_the_bye_sentence_names_the_team_moved_into_the_bye_row(swiss):
    stage, teams = swiss(5)
    play_round_1(stage, teams)
    proposal = build_next_round_plan(stage).preview.proposal
    seats = {seat.key: seat.team for seat in proposal.seats}
    other = next(key for key in seats if key != "bye")
    drawn, moved = seats["bye"], seats[other]
    swapped = {key: team.pk for key, team in seats.items()} | {"bye": moved.pk, other: drawn.pk}

    plan = build_next_round_plan(stage, FixtureEdits(assignment=swapped))

    assert plan.bye_recipient_name == moved.name


def test_a_stage_without_rounds_and_an_odd_number_of_teams(host_client, swiss):
    """A fresh stage targets round 1 and a post is refused; five teams name the lowest-ranked
    bye recipient and an odd round posts its bye."""
    stage, _teams = swiss(3)
    resp = host_client.get(_url(stage))
    plan = resp.context["plan"]
    assert (plan.current_round_index, plan.target_round_index) == (0, 1)
    assert len(plan.top_standings) == 3
    assert all(row.points == 0 for row in plan.top_standings)
    assert "Top of standings" not in resp.content.decode()
    resp = _post(host_client, stage)
    assert resp.status_code == 200
    assert _row(resp.context["plan"], "Round 1 has been generated").status == "fail"
    assert b"Submission blocked" in resp.content
    assert b"disabled" in resp.content
    assert not StageRound.objects.filter(stage=stage).exists()

    stage, _teams = swiss(names=["Falcons", "Robotron", "Hexanauts", "Quanta", "Zelos"])
    resp = host_client.get(_url(stage))
    plan = resp.context["plan"]
    assert plan.predicted_match_count == 3
    assert plan.bye_recipient_name == "Zelos"
    body = resp.content.decode().lower()
    assert "zelos" in body
    assert "auto-bye" in body
    assert "auto-completed" in body

    stage, teams = swiss(names=["P", "Q", "R"], rounds=4)
    play_round(stage, 1, [teams[1:]], byes=teams[:1])
    resp = _post(host_client, stage)
    assert resp.status_code == 302
    round_2 = StageRound.objects.get(stage=stage, index=2)
    assert round_2.matches.filter(is_bye=True).count() == 1
    assert round_2.matches.filter(is_bye=False).count() == 1
    [flash] = [str(m) for m in get_messages(resp.wsgi_request)]
    assert "Generated round 2 with 1 match and 1 bye." in flash


def _drop_config(stage, teams):
    SoccerStageConfig.objects.filter(stage=stage).delete()


def _leave_one_team(stage, teams):
    with unlogged_writes("test data: withdrawn teams"):
        stage.entries.exclude(team=teams[0]).update(status=StageEntry.Status.WITHDRAWN)


def _leave_round_1_open(stage, teams):
    play_round(stage, 1, [teams[:2]], completed=False)


def _play_every_round(stage, teams):
    for index in (1, 2, 3):
        play_round(stage, index, [teams[:2], teams[2:]])


def _play_two_of_two_rounds(stage, teams):
    with unlogged_writes("test data: a two-round Swiss stage"):
        SoccerStageConfig.objects.filter(stage=stage).update(swiss_rounds=2)
    for index in (1, 2):
        play_round(stage, index, [teams[:2], teams[2:]])


FIX_LINKS = [
    (_drop_config, "Number of Swiss rounds", "tournament:stage_edit", True),
    (_leave_one_team, "At least 2 active teams", "tournament:entry_list", False),
    (None, "Round 1 has been generated", "tournament:stage_generate_fixtures_confirm", False),
    (_leave_round_1_open, "Previous round complete", "soccer:stage_progress", False),
    # At max_rounds_for(4) == 3 the stage form rejects any higher swiss_rounds, so no link;
    # below the cap, raising swiss_rounds is the fix.
    (_play_every_round, "Within max rounds", None, False),
    (_play_two_of_two_rounds, "Within max rounds", "tournament:stage_edit", True),
]


def test_the_preconditions_and_where_each_failing_row_links_to_its_fix(league, swiss):
    """Service level, one four-team stage: each facet breaks one precondition of the plan."""
    stage, teams = swiss()
    row_in = lambda label: _row(build_next_round_plan(Stage.objects.get(pk=stage.pk)), label)  # noqa: E731

    for tweak, label, url_name, loops_back in FIX_LINKS:
        with facet(label):
            if tweak:
                tweak(stage, teams)
            row = row_in(label)
            assert row.status == "fail"
            if url_name is None:
                assert row.fix_url is None
                continue
            assert row.fix_url.startswith(_url(stage, url_name))
            assert row.fix_label
            back = f"next={quote(_url(stage), safe='')}"
            assert (back in row.fix_url) is loops_back

    with facet("an open previous round, or one with no matches, is not complete"):
        play_round(stage, 1, [teams[:2]], completed=False)
        row = row_in("Previous round complete")
        assert row.status == "fail"
        assert "Round 1 has 1 match without a result" in row.detail
    with facet("a hand-created round has no matches and no host fix"):
        StageRoundFactory(stage=stage, index=1)
        row = row_in("Previous round complete")
        assert row.status == "fail"
        assert "no matches" in row.detail
        assert "hand-created" in row.detail
        assert row.fix_url is None
        rr = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        assert _row(build_next_round_plan(rr), "Stage is Swiss").fix_url is None

    with facet("the bye goes to a team that had none; when all had one, it links to the entries"):
        three, (a, b, c) = swiss(names=["A", "B", "C"], rounds=4)
        play_round(three, 1, [(a, b)], byes=[c])
        assert build_next_round_plan(three).bye_recipient_name in ("A", "B")
        exhausted, players = swiss(names=["X", "Y", "Z"], rounds=10)
        for index, team in enumerate(players, start=1):
            others = [other for other in players if other is not team]
            play_round(exhausted, index, [others], byes=[team])
        plan = build_next_round_plan(exhausted)
        row = _row(plan, "Bye candidate available")
        assert row.status == "fail"
        assert not plan.can_run
        assert row.fix_url == _url(exhausted, "tournament:entry_list")
