"""The Advance wizard: Teams, Seeding, Pairings, Generate, Placement.

Every step offers its default and can be skipped; the stage's own entries are the state.
"""

import datetime as dt
import re

import pytest
from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType
from django.urls import reverse
from django.utils import timezone

from core.models import StageEntry, StageRound, Team
from core.tests.factories import (
    LeagueFactory,
    StageEntryFactory,
    StageFactory,
    TeamFactory,
    UserFactory,
)
from soccer.models import STAGE_TYPE_ROUND_ROBIN, STAGE_TYPE_SINGLE_ELIM, STAGE_TYPE_SWISS, Match
from soccer.services.advance import advance_state, placement_summary
from soccer.tests.factories import MatchFactory, SoccerStageConfigFactory

pytestmark = pytest.mark.django_db


def _url(stage, name):
    kwargs = {"slug": stage.league.tournament.slug, "abbrev": stage.league.abbrev}
    return reverse(name, kwargs={**kwargs, "pk": stage.pk})


def _team(target, name):
    return Team.objects.get(league=target.league, name=name)


def _seeded(target):
    return [e.team.name for e in target.entries.select_related("team").order_by("seed", "id")]


def _seeds(target):
    return {e.team.name: e.seed for e in target.entries.select_related("team")}


def _flashes(response):
    return [str(m) for m in response.wsgi_request._messages]


def _teams_step(client, target, *names, **extra):
    ids = [_team(target, n).pk for n in names]
    return client.post(
        _url(target, "soccer:advance_teams"),
        {"selection": "1", "advance": ids, "confirm_replace": "1", **extra},
    )


def _hidden(html):
    """The hidden fields of the Generate step's form, as a POST body."""
    body: dict[str, list[str]] = {}
    for name, value in re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)"', html):
        if name not in ("csrfmiddlewaretoken", "next"):
            body.setdefault(name, []).append(value)
    return body


def _walk(client, target, *, ticks=None):
    """Next on every step with nothing changed; returns the Generate response."""
    ticked = ticks or [
        t.name for t in Team.objects.filter(league=target.league).order_by("start_number")
    ]
    preview = client.get(_url(target, "soccer:advance_preview"))
    assert preview.status_code == 200
    ids = re.findall(r'name="advance" value="(\d+)"[^>]*checked', preview.content.decode())
    if ticks is None:
        assert ids  # the qualifiers are pre-ticked
        resp = client.post(
            _url(target, "soccer:advance_teams"),
            {"selection": "1", "advance": ids, "confirm_replace": "1"},
        )
    else:
        resp = _teams_step(client, target, *ticked)
    assert resp.status_code == 302 and resp.url == _url(target, "soccer:advance_seeding")
    seeding = client.get(resp.url)
    assert seeding.status_code == 200
    body = {
        m[0]: m[1] for m in re.findall(r'name="(seed-\d+)" value="(\d+)"', seeding.content.decode())
    }
    resp = client.post(_url(target, "soccer:advance_seeding"), body)
    assert resp.status_code == 302 and resp.url == _url(target, "soccer:advance_pairings")
    pairings = client.get(resp.url)
    assert pairings.status_code == 200
    gen_url = _url(target, "soccer:advance_generate")
    generate = client.get(gen_url)
    assert generate.status_code == 200
    return client.post(gen_url, _hidden(generate.content.decode()))


def _snapshot(target):
    entries = _seeds(target)
    matches = [
        (m.code.split(":", 1)[-1], m.home_label, m.away_label)
        for m in Match.objects.filter(stage=target).order_by("sequence")
    ]
    return entries, matches


class TestWalkThrough:
    def test_a_swiss_source_into_a_knockout_every_step(self, host_client, league):
        source = StageFactory(league=league, stage_type=STAGE_TYPE_SWISS, order=1, name="Swiss")
        SoccerStageConfigFactory(stage=source, swiss_rounds=1)
        teams = [TeamFactory(league=league, name=f"T{i}", start_number=i) for i in range(1, 9)]
        for team in teams:
            StageEntryFactory(stage=source, team=team)
        round_ = StageRound.objects.create(stage=source, index=1, paired_at=timezone.now())
        seq = 0
        for i, home in enumerate(teams):
            for away in teams[i + 1 :]:
                seq += 1
                MatchFactory(
                    stage=source,
                    sequence=seq,
                    home_team=home,
                    away_team=away,
                    status=Match.Status.COMPLETED,
                    home_goals=2,
                    away_goals=0,
                    home_points=3,
                    away_points=0,
                    reported_by=UserFactory(),
                    reported_at=timezone.now(),
                    stage_round=round_,
                )
        target = StageFactory(league=league, stage_type=STAGE_TYPE_SINGLE_ELIM, order=2)
        SoccerStageConfigFactory(
            stage=target, seed_source_stage=source, se_bracket_size=4, third_place_match=False
        )

        # 1. Teams: the top four are pre-ticked and nothing is saved by looking.
        html = host_client.get(_url(target, "soccer:advance_preview")).content.decode()
        assert 'id="advance-steps"' in html and "1. Teams" in html
        assert re.findall(r'aria-label="Advance ([^"]+)"\s*checked', html) == [
            "T1",
            "T2",
            "T3",
            "T4",
        ]
        assert not target.entries.exists()
        resp = _teams_step(host_client, target, "T1", "T2", "T3", "T4")
        assert resp.url == _url(target, "soccer:advance_seeding")
        assert _seeded(target) == ["T1", "T2", "T3", "T4"]

        # 2. Seeding.
        html = host_client.get(resp.url).content.decode()
        assert "Step 2 of 5" in html and 'name="seed-' in html
        resp = host_client.post(resp.url, {})
        assert resp.url == _url(target, "soccer:advance_pairings")

        # 3. Pairings: the proposal, nothing written.
        html = host_client.get(resp.url).content.decode()
        assert "Step 3 of 5" in html and 'id="fixture-preview"' in html
        assert 'id="update-preview"' in html
        assert not Match.objects.filter(stage=target).exists()

        # 4. Generate.
        html = host_client.get(_url(target, "soccer:advance_generate")).content.decode()
        assert "Step 4 of 5" in html and "locks the team list" in html
        resp = host_client.post(_url(target, "soccer:advance_generate"), _hidden(html))
        assert resp.status_code == 302 and resp.url == _url(target, "soccer:advance_placement")
        assert Match.objects.filter(stage=target).count() == 3

        # 5. Placement.
        html = host_client.get(resp.url).content.decode()
        assert "Step 5 of 5" in html and 'id="placement-tools"' in html

    def test_skipping_every_step_gives_what_one_click_advance_gives(
        self,
        host_client,
        tournament,
        advanceable,
        league,
    ):
        one_click = advanceable(n=6, size=4)
        host_client.post(_url(one_click, "soccer:advance_confirm"))
        want = _snapshot(one_click)

        # A second, identical league, walked through with "Next" everywhere.
        other = LeagueFactory(tournament=tournament, abbrev="OT", name="Other")
        source = StageFactory(league=other, stage_type=STAGE_TYPE_ROUND_ROBIN, order=1)
        target = StageFactory(league=other, stage_type=STAGE_TYPE_SINGLE_ELIM, order=2)
        SoccerStageConfigFactory(
            stage=target, seed_source_stage=source, se_bracket_size=4, third_place_match=False
        )
        for i in range(1, 7):
            StageEntryFactory(
                stage=source, team=TeamFactory(league=other, name=f"Team{i}", start_number=i)
            )
        teams = {t.name: t for t in other.teams.all()}
        seq = 0
        for i in range(1, 7):
            for j in range(i + 1, 7):
                seq += 1
                MatchFactory(
                    stage=source,
                    group=1,
                    sequence=seq,
                    home_team=teams[f"Team{i}"],
                    away_team=teams[f"Team{j}"],
                    status=Match.Status.COMPLETED,
                    home_goals=2,
                    away_goals=0,
                    home_points=3,
                    away_points=0,
                    reported_by=UserFactory(),
                    reported_at=timezone.now(),
                )
        resp = _walk(host_client, target)
        assert resp.status_code == 302 and resp.url == _url(target, "soccer:advance_placement")
        got = _snapshot(target)
        assert got[0] == want[0]  # the same seeds
        strip = lambda rows: [(c.rsplit("#", 1)[-1], h, a) for c, h, a in rows]  # noqa: E731
        assert strip(got[1]) == strip(want[1])

    def test_a_manual_add_a_seed_override_and_a_swap_survive_generate(
        self,
        host_client,
        league,
        advanceable,
    ):
        TeamFactory(league=league, name="Guest", start_number=99)
        target = advanceable(n=6, size=4)

        # Teams: untick Team4, bring in Guest (a league team outside the source).
        resp = _teams_step(host_client, target, "Team1", "Team2", "Team3", "Guest")
        assert resp.url == _url(target, "soccer:advance_seeding")
        assert _seeded(target) == ["Team1", "Team2", "Team3", "Guest"]

        # Seeding: Team3 becomes the top seed.
        body = {f"seed-{e.pk}": e.seed for e in target.entries.all()}
        body[f"seed-{StageEntry.objects.get(stage=target, team=_team(target, 'Team3')).pk}"] = 1
        resp = host_client.post(_url(target, "soccer:advance_seeding"), body)
        assert resp.url == _url(target, "soccer:advance_pairings")
        assert _seeded(target) == ["Team3", "Team1", "Team2", "Guest"]

        # Pairings: swap the away team of the first semi with the home team of the second.
        html = host_client.get(resp.url).content.decode()
        seats = re.findall(r'name="seat-([^"]+)"', html)
        assert len(seats) == 4
        ids = {n: _team(target, n).pk for n in ("Team1", "Team2", "Team3", "Guest")}
        # Seeds 1 v 4 and 2 v 3 before the swap: Team3 v Guest, Team1 v Team2.
        edits = {
            f"seat-{seats[0]}": ids["Team3"],
            f"seat-{seats[1]}": ids["Team1"],
            f"seat-{seats[2]}": ids["Guest"],
            f"seat-{seats[3]}": ids["Team2"],
        }
        pairings = host_client.get(resp.url, edits).content.decode()
        assert "Team3" in pairings

        # Generate carries the edits, and the matches keep them.
        gen = host_client.get(_url(target, "soccer:advance_generate"), edits).content.decode()
        resp = host_client.post(_url(target, "soccer:advance_generate"), _hidden(gen))
        assert resp.url == _url(target, "soccer:advance_placement")
        semis = list(Match.objects.filter(stage=target, code__regex=r"SF\d").order_by("sequence"))
        pairs = [(m.home_team.name, m.away_team.name) for m in semis]
        assert pairs == [("Team3", "Team1"), ("Guest", "Team2")]
        # The manual add and the seed override are what the stage holds (the swap moved the
        # seats it was made for, as hand edits always do).
        assert _seeded(target)[0] == "Team3"
        assert set(_seeded(target)) == {"Team1", "Team2", "Team3", "Guest"}

    def test_the_seed_override_and_the_selection_are_audited(
        self,
        host_client,
        host,
        advanceable,
    ):
        target = advanceable(n=6, size=4)
        _teams_step(host_client, target, "Team1", "Team2", "Team3", "Team4")
        entry = StageEntry.objects.get(stage=target, team=_team(target, "Team4"))
        host_client.post(_url(target, "soccer:advance_seeding"), {f"seed-{entry.pk}": 1})
        log = LogEntry.objects.filter(
            content_type=ContentType.objects.get_for_model(StageEntry),
            object_pk=str(entry.pk),
            action=LogEntry.Action.UPDATE,
        )
        assert log.exists() and log.first().actor == host
        created = LogEntry.objects.filter(
            content_type=ContentType.objects.get_for_model(StageEntry),
            action=LogEntry.Action.CREATE,
            object_pk__in=[str(pk) for pk in target.entries.values_list("pk", flat=True)],
        )
        assert created.count() == 4


class TestTeamsStep:
    def test_back_on_the_page_shows_the_teams_chosen_earlier(self, host_client, advanceable):
        target = advanceable(n=6, size=4)
        _teams_step(host_client, target, "Team1", "Team2", "Team3", "Team6")
        html = host_client.get(_url(target, "soccer:advance_preview")).content.decode()
        assert re.findall(r'aria-label="Advance ([^"]+)"\s*checked', html) == [
            "Team1",
            "Team2",
            "Team3",
            "Team6",
        ]
        assert 'id="advance-resumed"' in html
        html = host_client.get(
            _url(target, "soccer:advance_preview") + "?qualifiers=1"
        ).content.decode()
        assert re.findall(r'aria-label="Advance ([^"]+)"\s*checked', html) == [
            "Team1",
            "Team2",
            "Team3",
            "Team4",
        ]

    def test_next_again_with_the_same_teams_keeps_the_seeds_the_host_set(
        self,
        host_client,
        advanceable,
    ):
        target = advanceable(n=6, size=4)
        _teams_step(host_client, target, "Team1", "Team2", "Team3", "Team4")
        entry = StageEntry.objects.get(stage=target, team=_team(target, "Team4"))
        host_client.post(_url(target, "soccer:advance_seeding"), {f"seed-{entry.pk}": 1})
        assert _seeded(target)[0] == "Team4"
        _teams_step(host_client, target, "Team1", "Team2", "Team3", "Team4")
        assert _seeded(target)[0] == "Team4"

    def test_a_changed_team_set_keeps_the_seeds_the_host_set_for_the_teams_that_stay(
        self, host_client, advanceable
    ):
        target = advanceable(n=6, size=4)
        _teams_step(host_client, target, "Team1", "Team2", "Team3", "Team4")
        entry = StageEntry.objects.get(stage=target, team=_team(target, "Team4"))
        host_client.post(_url(target, "soccer:advance_seeding"), {f"seed-{entry.pk}": 1})
        assert _seeded(target) == ["Team4", "Team1", "Team2", "Team3"]
        # Team3 out, Team5 in: Team4 stays first, the others keep their order, the new team
        # sits where its rank puts it (last here).
        resp = _teams_step(host_client, target, "Team1", "Team2", "Team4", "Team5")
        assert _seeded(target) == ["Team4", "Team1", "Team2", "Team5"]
        assert any("kept" in m for m in _flashes(resp))
        # Dropping the hand-seeded team leaves the rest in their order.
        _teams_step(host_client, target, "Team1", "Team2", "Team5", "Team6")
        assert _seeded(target) == ["Team1", "Team2", "Team5", "Team6"]

    def test_new_teams_are_slotted_in_by_their_source_rank(self, host_client, advanceable):
        target = advanceable(n=6, size=4)
        _teams_step(host_client, target, "Team2", "Team3", "Team4", "Team5")
        entry = StageEntry.objects.get(stage=target, team=_team(target, "Team5"))
        host_client.post(_url(target, "soccer:advance_seeding"), {f"seed-{entry.pk}": 1})
        assert _seeded(target) == ["Team5", "Team2", "Team3", "Team4"]
        # Team4 out, Team1 (the best ranked) in: the hand-set Team5 stays first, Team2 and
        # Team3 keep their order, and Team1 goes in at its rank's place, not after them.
        _teams_step(host_client, target, "Team1", "Team2", "Team3", "Team5")
        assert _seeded(target) == ["Team1", "Team5", "Team2", "Team3"]
        # Team3 out, Team4 in (3rd by rank of the four): slotted at index 2, before Team2.
        _teams_step(host_client, target, "Team1", "Team2", "Team4", "Team5")
        assert _seeded(target) == ["Team1", "Team5", "Team4", "Team2"]

    def test_a_changed_team_set_without_hand_seeds_is_seeded_from_the_ranking(
        self, host_client, advanceable
    ):
        target = advanceable(n=6, size=4)
        _teams_step(host_client, target, "Team2", "Team3", "Team4", "Team5")
        assert _seeded(target) == ["Team2", "Team3", "Team4", "Team5"]
        _teams_step(host_client, target, "Team1", "Team2", "Team3", "Team4")
        assert _seeded(target) == ["Team1", "Team2", "Team3", "Team4"]

    def test_too_few_teams_are_refused_and_nothing_is_written(self, host_client, advanceable):
        target = advanceable(n=6, size=4)
        resp = _teams_step(host_client, target, "Team1")
        assert resp.url == _url(target, "soccer:advance_preview")
        assert not target.entries.exists()
        assert any("at least 2" in m for m in _flashes(resp))

    def test_the_picker_offers_every_league_team(self, host_client, advanceable, league):
        TeamFactory(league=league, name="Guest")
        target = advanceable(n=6, size=4)
        html = host_client.get(_url(target, "soccer:advance_preview")).content.decode()
        for name in ("Team1", "Team6", "Guest"):
            assert f'aria-label="Advance {name}"' in html

    def test_the_one_click_button_is_still_there(self, host_client, advanceable):
        target = advanceable(n=6, size=4)
        html = host_client.get(_url(target, "soccer:advance_preview")).content.decode()
        assert 'id="advance-one-step"' in html


class TestTieAtTheCut:
    def test_the_tied_teams_are_shown_and_the_host_must_decide(self, host_client, advanceable):
        target = advanceable(n=4, size=2, draws=True)
        html = host_client.get(_url(target, "soccer:advance_preview")).content.decode()
        assert 'id="advance-tie"' in html and "decided by start number" in html
        assert 'id="advance-tied"' in html and 'name="tie_ok"' in html

        # "Next" with the pre-ticked teams and no decision: back to the page, nothing written.
        resp = _teams_step(host_client, target, "Team1", "Team2")
        assert resp.url == _url(target, "soccer:advance_preview")
        assert not target.entries.exists()
        assert any("level at the cut line" in m for m in _flashes(resp))

        # Keeping the order is the decision.
        resp = _teams_step(host_client, target, "Team1", "Team2", tie_ok="1")
        assert resp.url == _url(target, "soccer:advance_seeding")
        assert _seeded(target) == ["Team1", "Team2"]

    def test_ticking_the_other_tied_team_is_a_decision_too(self, host_client, advanceable):
        target = advanceable(n=4, size=2, draws=True)
        resp = _teams_step(host_client, target, "Team1", "Team3")
        assert resp.url == _url(target, "soccer:advance_seeding")
        assert set(_seeded(target)) == {"Team1", "Team3"}

    def test_a_clean_cut_asks_nothing(self, host_client, advanceable):
        target = advanceable(n=6, size=4)
        html = host_client.get(_url(target, "soccer:advance_preview")).content.decode()
        assert 'id="advance-tie"' not in html and 'name="tie_ok"' not in html

    def test_the_link_the_wizard_and_the_tie_page_agree(self, host_client, advanceable):
        target = advanceable(n=4, size=2, draws=True)
        state = advance_state(target)
        assert state.tie_at_cut and state.cut.tie_at_cut
        assert state.cut_snapshot == state.plan.snapshot
        source = state.source
        url = reverse(
            "tournament:entry_populate_from_source",
            kwargs={
                "slug": target.league.tournament.slug,
                "abbrev": target.league.abbrev,
                "pk": target.pk,
            },
        )
        assert source is not None
        html = host_client.get(url).content.decode()
        assert "Confirm qualification decided by start number" in html


class TestSeedingStep:
    def _entry(self, target, name):
        return StageEntry.objects.get(stage=target, team=_team(target, name))

    def test_a_number_moves_that_team_up_and_the_others_make_room(self, host_client, advanceable):
        target = advanceable(n=6, size=4)
        _teams_step(host_client, target, "Team1", "Team2", "Team3", "Team4")
        resp = host_client.post(
            _url(target, "soccer:advance_seeding"), {f"seed-{self._entry(target, 'Team3').pk}": 1}
        )
        assert resp.url == _url(target, "soccer:advance_pairings")
        assert _seeds(target) == {"Team3": 1, "Team1": 2, "Team2": 3, "Team4": 4}

    def test_a_number_below_one_is_refused(self, host_client, advanceable):
        target = advanceable(n=6, size=4)
        _teams_step(host_client, target, "Team1", "Team2", "Team3", "Team4")
        before = _seeds(target)
        resp = host_client.post(
            _url(target, "soccer:advance_seeding"), {f"seed-{self._entry(target, 'Team3').pk}": 0}
        )
        assert resp.url == _url(target, "soccer:advance_seeding")
        assert _seeds(target) == before

    def test_the_ranking_order_can_be_restored(self, host_client, advanceable):
        target = advanceable(n=6, size=4)
        _teams_step(host_client, target, "Team1", "Team2", "Team3", "Team4")
        host_client.post(
            _url(target, "soccer:advance_seeding"), {f"seed-{self._entry(target, 'Team4').pk}": 1}
        )
        html = host_client.get(_url(target, "soccer:advance_seeding")).content.decode()
        assert 'id="seeding-reset"' in html
        resp = host_client.post(_url(target, "soccer:advance_seeding"), {"reset": "1"})
        assert resp.url == _url(target, "soccer:advance_seeding")
        assert _seeded(target) == ["Team1", "Team2", "Team3", "Team4"]

    def test_the_reset_button_lists_the_seeds_it_overwrites(self, host_client, advanceable):
        target = advanceable(n=6, size=4)
        _teams_step(host_client, target, "Team1", "Team2", "Team3", "Team4")
        host_client.post(
            _url(target, "soccer:advance_seeding"), {f"seed-{self._entry(target, 'Team4').pk}": 1}
        )
        html = host_client.get(_url(target, "soccer:advance_seeding")).content.decode()
        assert "<strong>Replaces:</strong>" in html
        assert "including any you set by hand" in html
        assert "Team4 1" in html  # the hand-set seed that goes
        assert "the order of the ranking: " in html and "Team4 4" in html

    def test_changing_the_teams_first_names_who_goes_and_who_comes(self, host_client, advanceable):
        target = advanceable(n=6, size=4)
        _teams_step(host_client, target, "Team1", "Team2", "Team3", "Team4")
        ids = [_team(target, n).pk for n in ("Team1", "Team2", "Team3", "Team5")]
        resp = host_client.post(
            _url(target, "soccer:advance_teams"), {"selection": "1", "advance": ids}
        )
        html = resp.content.decode()
        assert resp.status_code == 200
        assert "removes 1 team (Team4) and adds 1 (Team5)" in html
        assert 'name="confirm_replace"' in html
        assert "Team4" in _seeded(target)  # nothing written yet
        assert "Team5" not in _seeded(target)

    def test_skipping_the_steps_first_names_who_goes_and_who_comes(self, host_client, advanceable):
        target = advanceable(n=6, size=4)
        # Teams the host entered by hand earlier: Team6 is not a qualifier, Team4 is.
        _teams_step(host_client, target, "Team1", "Team2", "Team3", "Team6")
        resp = host_client.post(_url(target, "soccer:advance_confirm"))
        html = resp.content.decode()
        assert resp.status_code == 200
        assert "<strong>Replaces:</strong>" in html
        assert "removes 1 team (Team6) and adds 1 (Team4)" in html
        assert 'name="confirm_replace"' in html
        assert f'action="{_url(target, "soccer:advance_confirm")}"' in html
        assert "Team6" in _seeded(target)  # nothing written yet
        assert not Match.objects.filter(stage=target).exists()
        # Saying yes does the one-click work.
        resp = host_client.post(_url(target, "soccer:advance_confirm"), {"confirm_replace": "1"})
        assert resp.status_code == 302
        assert "Team6" not in _seeded(target) and "Team4" in _seeded(target)
        assert Match.objects.filter(stage=target).count() == 3

    def test_skipping_the_steps_asks_nothing_when_no_team_changes(self, host_client, advanceable):
        target = advanceable(n=6, size=4)
        resp = host_client.post(_url(target, "soccer:advance_confirm"))
        assert resp.status_code == 302
        assert Match.objects.filter(stage=target).count() == 3

    def test_without_teams_the_step_sends_the_host_back(self, host_client, advanceable):
        target = advanceable(n=6, size=4)
        resp = host_client.get(_url(target, "soccer:advance_seeding"))
        assert resp.status_code == 302 and resp.url == _url(target, "soccer:advance_preview")

    def test_every_step_can_go_back_before_generate(self, host_client, advanceable):
        target = advanceable(n=6, size=4)
        _teams_step(host_client, target, "Team1", "Team2", "Team3", "Team4")
        html = host_client.get(_url(target, "soccer:advance_seeding")).content.decode()
        assert _url(target, "soccer:advance_preview") in html


class TestPairingsAndGenerate:
    def test_pairings_write_nothing_and_generate_refuses_a_stale_preview(
        self,
        host_client,
        advanceable,
    ):
        target = advanceable(n=6, size=4)
        _teams_step(host_client, target, "Team1", "Team2", "Team3", "Team4")
        gen_url = _url(target, "soccer:advance_generate")
        html = host_client.get(gen_url).content.decode()
        fields = _hidden(html)
        assert not Match.objects.filter(stage=target).exists()
        # The team list changes after the host looked.
        _teams_step(host_client, target, "Team1", "Team2", "Team3", "Team5")
        resp = host_client.post(gen_url, fields)
        assert resp.status_code == 200
        assert not Match.objects.filter(stage=target).exists()

    def test_generate_without_a_fingerprint_is_refused(self, host_client, advanceable):
        target = advanceable(n=6, size=4)
        _teams_step(host_client, target, "Team1", "Team2", "Team3", "Team4")
        resp = host_client.post(_url(target, "soccer:advance_generate"), {})
        assert not Match.objects.filter(stage=target).exists()
        assert resp.status_code in (200, 400)

    def test_after_generate_the_earlier_steps_lead_to_placement(self, host_client, advanceable):
        target = advanceable(n=6, size=4)
        assert _walk(host_client, target).status_code == 302
        for name in ("advance_seeding", "advance_pairings", "advance_generate"):
            resp = host_client.get(_url(target, f"soccer:{name}"))
            assert resp.url == _url(target, "soccer:advance_placement"), name
        # The Teams page says the stage already has fixtures.
        html = host_client.get(_url(target, "soccer:advance_preview")).content.decode()
        assert "already has fixtures" in html


class TestSourceWithoutResults:
    def _target(self, advanceable):
        target = advanceable(n=4, size=4, complete=False)
        Match.objects.filter(stage=target.soccer_config.seed_source_stage).delete()
        return target

    def test_the_state_says_why(self, advanceable):
        target = self._target(advanceable)
        state = advance_state(target)
        assert not state.is_eligible and state.reason == "source_no_results"
        assert "has no results yet" in state.reason_copy

    def test_the_league_page_shows_the_reason_instead_of_the_link(
        self,
        host_client,
        advanceable,
        league,
    ):
        self._target(advanceable)
        url = reverse(
            "tournament:league_detail",
            kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev},
        )
        html = host_client.get(url).content.decode()
        assert 'data-advance-reason="source_no_results"' in html
        assert "has no results yet" in html
        # The to-do list may name the step, marked as waiting; the stage row has no link.
        for hit in re.finditer("advance/preview/", html):
            assert "todo-wait" in html[hit.end() : hit.end() + 400]

    def test_the_wizard_refuses_at_every_step(self, host_client, advanceable):
        target = self._target(advanceable)
        html = host_client.get(_url(target, "soccer:advance_preview")).content.decode()
        assert 'id="advance-no-results"' in html and 'id="advance-form"' not in html
        resp = _teams_step(host_client, target, "Team1", "Team2")
        assert resp.url == _url(target, "soccer:advance_preview")
        assert not target.entries.exists()
        for name in ("advance_seeding", "advance_pairings", "advance_generate"):
            assert host_client.get(_url(target, f"soccer:{name}")).status_code == 302
        resp = host_client.post(_url(target, "soccer:advance_generate"), {})
        assert resp.status_code == 302 and not Match.objects.filter(stage=target).exists()
        # The one-click path refuses too, in the same words.
        resp = host_client.post(_url(target, "soccer:advance_confirm"))
        report = host_client.get(resp.url).content.decode()
        assert "has no results yet" in report and not target.entries.exists()

    def test_manual_entry_still_works(self, host_client, advanceable):
        target = self._target(advanceable)
        team = _team(target, "Team1")
        url = reverse(
            "tournament:entry_create",
            kwargs={
                "slug": target.league.tournament.slug,
                "abbrev": target.league.abbrev,
                "pk": target.pk,
            },
        )
        resp = host_client.post(url, {"team": team.pk})
        assert resp.status_code in (200, 302)

    def test_the_link_and_the_wizard_agree_for_a_ready_source(self, host_client, advanceable):
        target = advanceable(n=6, size=4)
        assert advance_state(target).is_eligible
        assert host_client.get(_url(target, "soccer:advance_seeding")).status_code == 302
        assert host_client.get(_url(target, "soccer:advance_preview")).status_code == 200


class TestPlacementHandOff:
    def _plan_bracket(self, host_client, advanceable, tournament, placed):
        target = advanceable(n=4, size=4)
        host_client.post(_url(target, "tournament:stage_plan_fixtures_confirm"))
        start = timezone.make_aware(dt.datetime.combine(tournament.start_date, dt.time(9, 0)))
        rows = list(Match.objects.filter(stage=target).order_by("sequence"))
        for i, match in enumerate(rows[:placed]):
            match.scheduled_start = start + dt.timedelta(hours=i)
            match.save(update_fields=["scheduled_start"])
        assert _walk(host_client, target).status_code == 302
        return target

    def test_planned_times_are_kept_and_the_page_says_so(
        self,
        host_client,
        advanceable,
        tournament,
    ):
        target = self._plan_bracket(host_client, advanceable, tournament, placed=3)
        before = {m.code: m.scheduled_start for m in target.matches.all()}
        assert all(before.values())
        html = host_client.get(_url(target, "soccer:advance_placement")).content.decode()
        assert 'id="placement-kept"' in html and "3 of them already have a time" in html
        assert "Nothing is left to schedule." in html
        assert 'id="placement-tools"' not in html
        assert {m.code: m.scheduled_start for m in target.matches.all()} == before

    def test_some_planned_times_are_kept_and_the_rest_can_be_placed(
        self,
        host_client,
        advanceable,
        tournament,
    ):
        target = self._plan_bracket(host_client, advanceable, tournament, placed=2)
        summary = placement_summary(target)
        assert (summary.total, summary.placed, summary.unplaced) == (3, 2, 1)
        html = host_client.get(_url(target, "soccer:advance_placement")).content.decode()
        assert "2 of them already have a time" in html
        assert "1 still needs a time" in html
        assert 'id="placement-tools"' in html

    def test_without_planned_times_the_tools_are_offered_and_nothing_is_placed(
        self,
        host_client,
        advanceable,
    ):
        target = advanceable(n=4, size=4)
        assert _walk(host_client, target).status_code == 302
        html = host_client.get(_url(target, "soccer:advance_placement")).content.decode()
        assert 'id="placement-kept"' not in html
        assert "None of them has a time yet" in html
        assert _url(target, "tournament:stage_autoplace_confirm") in html
        assert _url(target, "soccer:stage_schedule") in html
        assert "Suggested" in html
        assert not target.matches.filter(scheduled_start__isnull=False).exists()

    def test_a_stage_without_matches_has_nothing_to_place(self, host_client, advanceable):
        target = advanceable(n=4, size=4)
        html = host_client.get(_url(target, "soccer:advance_placement")).content.decode()
        assert 'id="placement-nothing"' in html

    def test_the_one_click_report_hands_over_to_the_same_step(self, host_client, advanceable):
        target = advanceable(n=4, size=4)
        resp = host_client.post(_url(target, "soccer:advance_confirm"))
        html = host_client.get(resp.url).content.decode()
        assert _url(target, "soccer:advance_placement") in html


class TestArchived:
    def test_the_wizard_writes_nothing_when_the_tournament_is_archived(
        self,
        host_client,
        tournament,
        advanceable,
    ):
        target = advanceable(n=6, size=4)
        tournament.is_archived = True
        tournament.save()
        resp = _teams_step(host_client, target, "Team1", "Team2", "Team3", "Team4")
        assert resp.status_code == 423
        assert not target.entries.exists()


class TestSeedingMoveDown:
    def test_v1_8_a_larger_number_puts_the_team_exactly_there(self, host_client, advanceable):
        target = advanceable(n=6, size=4)
        _teams_step(host_client, target, "Team1", "Team2", "Team3", "Team4")
        entry = StageEntry.objects.get(stage=target, team=_team(target, "Team1"))

        resp = host_client.post(_url(target, "soccer:advance_seeding"), {f"seed-{entry.pk}": 3})

        assert resp.url == _url(target, "soccer:advance_pairings")
        assert _seeds(target) == {"Team2": 1, "Team3": 2, "Team1": 3, "Team4": 4}


class TestSeedingStaleForm:
    def test_v1_26_a_form_rendered_for_other_entries_is_refused(self, host_client, advanceable):
        target = advanceable(n=6, size=4)
        _teams_step(host_client, target, "Team1", "Team2", "Team3", "Team4")
        url = _url(target, "soccer:advance_seeding")
        html = host_client.get(url).content.decode()
        token = re.search(r'name="entries_token" value="([^"]+)"', html).group(1)
        # Meanwhile the team list changes in another tab.
        _teams_step(host_client, target, "Team1", "Team2", "Team3", "Team5")
        before = _seeds(target)
        entry = StageEntry.objects.get(stage=target, team=_team(target, "Team1"))

        resp = host_client.post(url, {"entries_token": token, f"seed-{entry.pk}": 3})

        assert resp.url == url and _seeds(target) == before
        assert any("changed since" in m for m in _flashes(resp))
        fresh = re.search(
            r'name="entries_token" value="([^"]+)"', host_client.get(url).content.decode()
        )
        ok = host_client.post(url, {"entries_token": fresh.group(1), f"seed-{entry.pk}": 3})
        assert ok.url == _url(target, "soccer:advance_pairings")


def test_one_click_rechecks_readiness_after_the_saved_source_is_reopened(
    host_client, host, advanceable
):
    from soccer.services.match_reopen import reopen_match

    target = advanceable()
    source = target.soccer_config.seed_source_stage
    assert _teams_step(host_client, target, "Team1", "Team2", "Team3", "Team4").status_code == 302
    selected = list(target.entries.values_list("team_id", flat=True))
    source_match = source.matches.filter(status=Match.Status.COMPLETED, is_bye=False).first()
    assert reopen_match(match=source_match, actor=host, submitted_version=source_match.version).ok
    assert not advance_state(target).is_eligible

    response = host_client.post(
        _url(target, "soccer:advance_confirm"), {"selection": "1", "advance": selected}
    )

    assert response.status_code == 302
    assert not target.matches.exists()
    assert not target.entries.filter(frozen_at__isnull=False).exists()
    assert set(target.entries.values_list("team_id", flat=True)) == set(selected)
