"""Hand edits in the fixture preview: swap, bench, bring in (#375)."""

import pytest
from auditlog.models import LogEntry
from django.urls import reverse

from core.models import StageEntry, StageRound
from core.tests.factories import (
    LeagueFactory,
    StageEntryFactory,
    StageFactory,
    StageRoundFactory,
    TeamFactory,
)
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
    Match,
)
from soccer.tests.factories import MatchFactory, SoccerStageConfigFactory, report_match

pytestmark = pytest.mark.django_db


def _gen_url(stage):
    kwargs = {"slug": stage.league.tournament.slug, "abbrev": stage.league.abbrev, "pk": stage.pk}
    return reverse("tournament:stage_generate_fixtures_confirm", kwargs=kwargs)


def _round_url(stage, name="stage_next_round_confirm"):
    kwargs = {"slug": stage.league.tournament.slug, "abbrev": stage.league.abbrev, "pk": stage.pk}
    return reverse(f"tournament:{name}", kwargs=kwargs)


def _stage(league, stage_type, n, groups=None, **config):
    stage = StageFactory(league=league, stage_type=stage_type)
    SoccerStageConfigFactory(stage=stage, **config)
    teams = []
    for i in range(n):
        team = TeamFactory(league=league, name=f"T{i}", start_number=i + 1)
        StageEntryFactory(stage=stage, team=team, seed=i + 1, group=groups[i] if groups else None)
        teams.append(team)
    return stage, teams


def _pairs(stage):
    return {
        frozenset({m.home_team.name, m.away_team.name})
        for m in Match.objects.filter(stage=stage, is_bye=False, home_team__isnull=False)
    }


def _post_data(resp, **extra):
    """The fields the confirm form would post: the preview's fingerprint plus ``extra``."""
    return {"fingerprint": resp.context["plan"].fingerprint, **extra}


class TestSwissRoundOne:
    def test_confirming_an_edited_pairing_creates_exactly_that_pairing(self, host_client, league):
        stage, teams = _stage(league, STAGE_TYPE_SWISS, 4, swiss_rounds=2)
        resp = host_client.get(_gen_url(stage))
        proposal = resp.context["plan"].preview.proposal
        assert _pairs_of(proposal) == {frozenset({"T0", "T1"}), frozenset({"T2", "T3"})}
        # Swap T1 and T2 between the two pairings.
        data = {"seat-m0a": teams[2].pk, "seat-m1h": teams[1].pk}
        shown = host_client.get(_gen_url(stage), data)
        assert _pairs_of(shown.context["plan"].preview.proposal) == {
            frozenset({"T0", "T2"}),
            frozenset({"T1", "T3"}),
        }
        host_client.post(_gen_url(stage), _post_data(shown, **data))
        assert _pairs(stage) == {frozenset({"T0", "T2"}), frozenset({"T1", "T3"})}

    def test_a_team_seated_twice_is_refused(self, host_client, league):
        stage, teams = _stage(league, STAGE_TYPE_SWISS, 4, swiss_rounds=2)
        data = {"seat-m0a": teams[2].pk, "seat-m1h": teams[2].pk}
        resp = host_client.get(_gen_url(stage), data)
        assert not resp.context["plan"].can_run
        assert "T2 is seated twice." in resp.content.decode()
        posted = host_client.post(_gen_url(stage), {**data, "fingerprint": "x"})
        assert "seated twice" in posted.context["error_message"]
        assert not Match.objects.filter(stage=stage).exists()

    def test_a_team_of_another_league_is_refused_as_a_swap_and_as_a_bring_in(
        self, host_client, league
    ):
        stage, _teams = _stage(league, STAGE_TYPE_SWISS, 4, swiss_rounds=2)
        foreign = TeamFactory(league=LeagueFactory(tournament=league.tournament, abbrev="OTH"))
        swap = host_client.get(_gen_url(stage), {"seat-m0a": foreign.pk})
        assert "no longer applies" in swap.content.decode()  # dropped with a notice
        bring = host_client.get(_gen_url(stage), {"bring": foreign.pk})
        assert not bring.context["plan"].can_run
        host_client.post(_gen_url(stage), {"bring": foreign.pk, "fingerprint": "x"})
        assert not Match.objects.filter(stage=stage).exists()

    def test_unknown_ids_are_refused(self, host_client, league):
        stage, _teams = _stage(league, STAGE_TYPE_SWISS, 4, swiss_rounds=2)
        resp = host_client.post(_gen_url(stage), {"bench": "9999999", "fingerprint": "x"})
        assert resp.status_code == 200
        assert not Match.objects.filter(stage=stage).exists()
        resp = host_client.post(_gen_url(stage), {"bring": "not-a-number", "fingerprint": "x"})
        assert not Match.objects.filter(stage=stage).exists()

    def test_benching_before_freezing_deletes_the_entry(self, host_client, league):
        stage, teams = _stage(league, STAGE_TYPE_SWISS, 5, swiss_rounds=2)
        data = {"bench": teams[4].pk}
        shown = host_client.get(_gen_url(stage), data)
        host_client.post(_gen_url(stage), _post_data(shown, **data))
        assert not stage.entries.filter(team=teams[4]).exists()
        # Swiss rounds planned ahead (#378) are pending rows without teams.
        assert Match.objects.filter(stage=stage, is_bye=False, home_team__isnull=False).count() == 2

    def test_bringing_in_a_team_enters_it(self, host_client, league):
        stage, _teams = _stage(league, STAGE_TYPE_SWISS, 3, swiss_rounds=2)
        extra = TeamFactory(league=league, name="Extra")
        data = {"bring": extra.pk}
        shown = host_client.get(_gen_url(stage), data)
        assert not stage.entries.filter(team=extra).exists()  # the preview writes nothing
        host_client.post(_gen_url(stage), _post_data(shown, **data))
        entry = stage.entries.get(team=extra)
        assert entry.frozen_at is not None
        # Swiss rounds planned ahead (#378) are pending rows without teams.
        assert Match.objects.filter(stage=stage, is_bye=False, home_team__isnull=False).count() == 2

    def test_a_roster_edit_after_the_preview_is_a_stale_preview(self, host_client, league):
        stage, teams = _stage(league, STAGE_TYPE_SWISS, 4, swiss_rounds=2)
        shown = host_client.get(_gen_url(stage))
        resp = host_client.post(_gen_url(stage), _post_data(shown, bench=teams[0].pk))
        assert "changed since this preview" in resp.context["error_message"]
        assert not Match.objects.filter(stage=stage).exists()
        assert stage.entries.filter(team=teams[0]).exists()


def _pairs_of(proposal):
    return {
        frozenset({proposal.team_at(m.home_seat).name, proposal.team_at(m.away_seat).name})
        for m in proposal.matches
        if not m.is_bye
    }


def _play_round_one(stage, teams):
    round_ = StageRoundFactory(stage=stage, index=1)
    for home, away in [(teams[0], teams[1]), (teams[2], teams[3])]:
        report_match(
            MatchFactory(stage=stage, stage_round=round_, home_team=home, away_team=away), 2, 1
        )
    return round_


@pytest.fixture
def swiss_round_two(league):
    stage, teams = _stage(league, STAGE_TYPE_SWISS, 4, swiss_rounds=3)
    _play_round_one(stage, teams)
    from django.utils import timezone

    now = timezone.now()
    for entry in stage.entries.all():
        entry.frozen_at = now
        entry.save(update_fields=["frozen_at"])
    return stage, teams


class TestLaterSwissRound:
    def test_bringing_a_team_in_is_possible_and_it_is_paired(self, host_client, swiss_round_two):
        stage, _teams = swiss_round_two
        late = TeamFactory(league=stage.league, name="Late")
        # Five teams: one bye, plus two pairs.
        data = {"bring": late.pk}
        shown = host_client.get(_round_url(stage), data)
        assert shown.context["plan"].can_run
        proposal = shown.context["plan"].preview.proposal
        assert late in {proposal.team_at(m.home_seat) for m in proposal.matches} | {
            proposal.team_at(m.away_seat) for m in proposal.matches if m.away_seat
        }
        assert "Rematch" not in shown.content.decode()
        host_client.post(_round_url(stage, "stage_next_round"), _post_data(shown, **data))
        entry = stage.entries.get(team=late)
        assert entry.status == StageEntry.Status.ACTIVE and entry.frozen_at is not None
        assert StageRound.objects.filter(stage=stage, index=2).exists()
        round_two = Match.objects.filter(stage__pk=stage.pk, stage_round__index=2)
        assert (
            round_two.filter(home_team=late).exists() or round_two.filter(away_team=late).exists()
        )

    def test_benching_in_a_running_stage_withdraws(self, host_client, swiss_round_two):
        stage, teams = swiss_round_two
        data = {"bench": teams[3].pk, "bring": TeamFactory(league=stage.league).pk}
        shown = host_client.get(_round_url(stage), data)
        host_client.post(_round_url(stage, "stage_next_round"), _post_data(shown, **data))
        assert stage.entries.get(team=teams[3]).status == StageEntry.Status.WITHDRAWN

    def test_a_rematch_warns_but_still_confirms(self, host_client, swiss_round_two):
        stage, teams = swiss_round_two
        # Round 1 was T0-T1 and T2-T3; seat T1 against T0 again.
        shown = host_client.get(_round_url(stage))
        proposal = shown.context["plan"].preview.proposal
        first = proposal.matches[0]
        second = proposal.matches[1]
        data = {
            f"seat-{first.home_seat}": teams[0].pk,
            f"seat-{first.away_seat}": teams[1].pk,
            f"seat-{second.home_seat}": teams[2].pk,
            f"seat-{second.away_seat}": teams[3].pk,
        }
        again = host_client.get(_round_url(stage), data)
        assert "Rematch: T0 and T1 already played." in again.content.decode()
        assert again.context["plan"].can_run
        host_client.post(_round_url(stage, "stage_next_round"), _post_data(again, **data))
        assert StageRound.objects.filter(stage=stage, index=2).exists()


class TestBracketAndGroups:
    def test_a_bracket_seat_swap_creates_that_bracket_and_stores_seeds(self, host_client, league):
        stage, teams = _stage(
            league, STAGE_TYPE_SINGLE_ELIM, 4, se_bracket_size=4, third_place_match=False
        )
        data = {"seat-s1": teams[3].pk, "seat-s4": teams[0].pk}
        shown = host_client.get(_gen_url(stage), data)
        assert "out of seed order" in shown.content.decode()
        host_client.post(_gen_url(stage), _post_data(shown, **data))
        semi = Match.objects.get(stage=stage, code__endswith=":SF1")
        assert {semi.home_team.name, semi.away_team.name} == {"T3", "T0"}
        assert stage.entries.get(team=teams[3]).seed == 1
        assert stage.entries.get(team=teams[0]).seed == 4

    def test_a_group_move_in_a_round_robin(self, host_client, league):
        stage, teams = _stage(league, STAGE_TYPE_ROUND_ROBIN, 4, groups=[1, 1, 2, 2], rr_legs=1)
        shown = host_client.get(_gen_url(stage))
        seat_of = {s.team.pk: s.key for s in shown.context["plan"].preview.proposal.seats}
        data = {
            f"seat-{seat_of[teams[1].pk]}": teams[2].pk,
            f"seat-{seat_of[teams[2].pk]}": teams[1].pk,
        }
        shown = host_client.get(_gen_url(stage), data)
        host_client.post(_gen_url(stage), _post_data(shown, **data))
        assert _pairs(stage) == {frozenset({"T0", "T2"}), frozenset({"T1", "T3"})}
        assert stage.entries.get(team=teams[2]).group == 1
        assert stage.entries.get(team=teams[1]).group == 2


def _browser_fields(shown):
    """What the browser submits from a rendered preview: every seat select plus the roster."""
    proposal = shown.context["plan"].preview.proposal
    data = {f"seat-{seat.key}": proposal.assignment[seat.key].pk for seat in proposal.seats}
    data["rendered-roster"] = ",".join(str(row.team.pk) for row in proposal.roster)
    return data


class TestUpdatePreviewSubmitsEverySeat:
    """Every seat <select> is posted, not just the swapped ones (#375 review)."""

    def _seed_order(self, shown):
        proposal = shown.context["plan"].preview.proposal
        return [proposal.assignment[seat.key].name for seat in proposal.seats]

    def test_benching_the_top_seed_replans_instead_of_applying_stale_seats(
        self, host_client, league
    ):
        stage, teams = _stage(
            league, STAGE_TYPE_SINGLE_ELIM, 4, se_bracket_size=4, third_place_match=False
        )
        data = _browser_fields(host_client.get(_gen_url(stage)))
        shown = host_client.get(_gen_url(stage), {**data, "bench": teams[0].pk})
        assert self._seed_order(shown) == ["T1", "T2", "T3"]
        assert "re-planned" in shown.content.decode()
        # Generating straight from the old seat values refuses; nothing is written.
        refused = host_client.post(_gen_url(stage), _post_data(shown, **data, bench=teams[0].pk))
        assert "no longer fit" in refused.content.decode()
        assert not Match.objects.filter(stage=stage).exists()
        fresh = {**_browser_fields(shown), "bench": teams[0].pk}
        host_client.post(_gen_url(stage), _post_data(shown, **fresh))
        final = Match.objects.get(stage=stage, code__endswith=":F")
        assert "T1" in (
            final.home_team and final.home_team.name,
            final.away_team and final.away_team.name,
        )
        assert [e.seed for e in stage.entries.order_by("seed")] == [2, 3, 4]  # no hand swap stored

    def test_bringing_in_a_team_replans_too(self, host_client, league):
        stage, _teams = _stage(
            league, STAGE_TYPE_SINGLE_ELIM, 3, se_bracket_size=4, third_place_match=False
        )
        extra = TeamFactory(league=league, name="Extra")
        data = _browser_fields(host_client.get(_gen_url(stage)))
        shown = host_client.get(_gen_url(stage), {**data, "bring": extra.pk})
        assert self._seed_order(shown) == ["T0", "T1", "T2", "Extra"]

    def test_a_swap_with_an_unchanged_roster_still_applies(self, host_client, league):
        stage, _teams = _stage(
            league, STAGE_TYPE_SINGLE_ELIM, 4, se_bracket_size=4, third_place_match=False
        )
        data = _browser_fields(host_client.get(_gen_url(stage)))
        data["seat-s1"], data["seat-s4"] = data["seat-s4"], data["seat-s1"]
        shown = host_client.get(_gen_url(stage), data)
        assert self._seed_order(shown) == ["T3", "T1", "T2", "T0"]

    def test_a_swap_made_after_a_bench_survives_the_next_update(self, host_client, league):
        stage, teams = _stage(
            league, STAGE_TYPE_SINGLE_ELIM, 4, se_bracket_size=4, third_place_match=False
        )
        first = host_client.get(_gen_url(stage), {"bench": teams[0].pk})
        data = {**_browser_fields(first), "bench": teams[0].pk}
        data["seat-s1"], data["seat-s2"] = data["seat-s2"], data["seat-s1"]
        shown = host_client.get(_gen_url(stage), data)
        assert self._seed_order(shown)[:2] == ["T2", "T1"]

    def test_round_robin_bench_with_every_seat_posted_replans(self, host_client, league):
        stage, teams = _stage(league, STAGE_TYPE_ROUND_ROBIN, 4, groups=[1, 1, 1, 1], rr_legs=1)
        data = _browser_fields(host_client.get(_gen_url(stage)))
        shown = host_client.get(_gen_url(stage), {**data, "bench": teams[0].pk})
        assert {s.team.name for s in shown.context["plan"].preview.proposal.seats} == {
            "T1",
            "T2",
            "T3",
        }
        assert _pairs_of(shown.context["plan"].preview.proposal) == {
            frozenset({"T1", "T2"}),
            frozenset({"T1", "T3"}),
            frozenset({"T2", "T3"}),
        }


class TestKnockoutFormatsWithSeatSwaps:
    """Page playoff and final+third go through the same hand-edit layer (#437/#438 + #375)."""

    def test_page_playoff_swap_commits_and_warns_out_of_seed_order(self, host_client, league):
        stage, teams = _stage(
            league,
            STAGE_TYPE_SINGLE_ELIM,
            4,
            se_bracket_size=4,
            knockout_format="page_playoff",
            third_place_match=True,
        )
        data = {"seat-s1": teams[1].pk, "seat-s2": teams[0].pk}
        shown = host_client.get(_gen_url(stage), data)
        assert "out of seed order" in shown.content.decode()
        host_client.post(_gen_url(stage), _post_data(shown, **data))
        codes = {m.code.rpartition(":")[2]: m for m in Match.objects.filter(stage=stage)}
        assert set(codes) == {"PO", "F", "3RD"}
        assert codes["F"].home_team.name == "T1"
        assert {codes["PO"].home_team.name, codes["PO"].away_team.name} == {"T0", "T2"}

    def test_page_playoff_of_three_teams_commits(self, host_client, league):
        stage, _teams = _stage(
            league,
            STAGE_TYPE_SINGLE_ELIM,
            3,
            se_bracket_size=3,
            knockout_format="page_playoff",
            third_place_match=False,
        )
        shown = host_client.get(_gen_url(stage))
        assert "Play-off" in shown.content.decode()
        host_client.post(_gen_url(stage), _post_data(shown))
        assert sorted(m.code.rpartition(":")[2] for m in Match.objects.filter(stage=stage)) == [
            "F",
            "PO",
        ]

    def test_final_and_third_swap_commits(self, host_client, league):
        stage, teams = _stage(
            league,
            STAGE_TYPE_SINGLE_ELIM,
            4,
            se_bracket_size=4,
            knockout_format="final_third",
            third_place_match=True,
        )
        data = {"seat-s2": teams[2].pk, "seat-s3": teams[1].pk}
        shown = host_client.get(_gen_url(stage), data)
        host_client.post(_gen_url(stage), _post_data(shown, **data))
        by_code = {m.code.rpartition(":")[2]: m for m in Match.objects.filter(stage=stage)}
        assert {by_code["F"].home_team.name, by_code["F"].away_team.name} == {"T0", "T2"}
        assert {by_code["3RD"].home_team.name, by_code["3RD"].away_team.name} == {"T1", "T3"}


def test_the_commit_is_logged_with_the_edits(host_client, league):
    stage, teams = _stage(league, STAGE_TYPE_SWISS, 4, swiss_rounds=2)
    data = {"seat-m0a": teams[2].pk, "seat-m1h": teams[1].pk}
    shown = host_client.get(_gen_url(stage), data)
    host_client.post(_gen_url(stage), _post_data(shown, **data))
    edits = [
        e.additional_data["fixture_edits"]
        for e in LogEntry.objects.all()
        if (e.additional_data or {}).get("fixture_edits")
    ]
    assert edits
    assert {"seat": "m0a", "from": "T1", "to": "T2"} in edits[0]["swaps"]


class TestBringInThenSwapThenGenerate:
    """U018: Generate commits the seat mapping that was reviewed, or refuses with a fresh preview."""

    @staticmethod
    def _bring_in(host_client, league, stage):
        extra = TeamFactory(league=league, name="Extra")
        first = host_client.get(_gen_url(stage), {"bring": extra.pk})
        return extra, first, {**_browser_fields(first), "bring": extra.pk}

    @pytest.mark.parametrize("index", [0, 1, 2])
    def test_a_swap_made_after_bringing_a_team_in_is_what_generate_writes(
        self, host_client, league, index
    ):
        stage, _teams = _stage(league, STAGE_TYPE_ROUND_ROBIN, 2, rr_legs=1)
        _extra, first, data = self._bring_in(host_client, league, stage)
        proposal = first.context["plan"].preview.proposal
        match = proposal.matches[index]
        home = proposal.assignment[match.home_seat]
        away = proposal.assignment[match.away_seat]
        data[f"seat-{match.home_seat}"], data[f"seat-{match.away_seat}"] = away.pk, home.pk
        host_client.post(_gen_url(stage), _post_data(first, **data))
        written = Match.objects.get(stage=stage, code=match.code)
        assert (written.home_team, written.away_team) == (away, home)
        assert stage.entries.filter(team__name="Extra", status="active").exists()

    def test_seat_changes_that_no_longer_fit_the_team_list_refuse_instead_of_resetting(
        self, host_client, league
    ):
        stage, _teams = _stage(league, STAGE_TYPE_ROUND_ROBIN, 2, rr_legs=1)
        shown = host_client.get(_gen_url(stage))
        data = _browser_fields(shown)
        a, b = sorted(k for k in data if k.startswith("seat-"))
        data[a], data[b] = data[b], data[a]
        extra = TeamFactory(league=league, name="Extra")
        # The seats were reviewed against two teams; Extra is brought in without an update.
        response = host_client.post(_gen_url(stage), _post_data(shown, **data, bring=extra.pk))
        assert response.status_code == 200
        assert "no longer fit" in response.content.decode()
        assert not Match.objects.filter(stage=stage).exists()
        assert not stage.entries.filter(team=extra).exists()
        assert not stage.entries.filter(frozen_at__isnull=False).exists()
        # The page shows a fresh preview that confirms.
        fresh = response.context["plan"]
        assert fresh.can_run and fresh.fingerprint != shown.context["plan"].fingerprint
