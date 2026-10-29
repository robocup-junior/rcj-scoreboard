import pytest
from django.urls import reverse
from django.utils import timezone

from core.tests.factories import (
    StageEntryFactory,
    StageFactory,
    TeamFactory,
    UserFactory,
)
from soccer.fixtures.errors import FixtureGenerationError
from soccer.models import STAGE_TYPE_ROUND_ROBIN, STAGE_TYPE_SINGLE_ELIM, Match
from soccer.tests.factories import (
    MatchFactory,
    SoccerStageConfigFactory,
)
from soccer.views.advance import _advance_state
from soccer.views.seeding import _serialize_cut_snapshot

pytestmark = pytest.mark.django_db


@pytest.fixture
def advanceable(tournament, league):
    """``advanceable(n, size)`` -> target: RR source (order 1) of ``n`` teams, SE target (order 2).

    A complete source ranks Team1 > Team2 > ...; ``draws=True`` makes every match 1-1 so the
    start-number fallback decides the cut.
    """
    tournament.has_third_place_match = False
    tournament.save()

    def make(n=4, size=4, complete=True, draws=False):
        source = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN, order=1)
        target = StageFactory(league=league, stage_type=STAGE_TYPE_SINGLE_ELIM, order=2)
        SoccerStageConfigFactory(stage=target, se_bracket_size=size, seed_source_stage=source)
        teams = [
            TeamFactory(league=league, name=f"Team{i}", start_number=i) for i in range(1, n + 1)
        ]
        for team in teams:
            StageEntryFactory(stage=source, team=team)
        pairs = [(home, away) for i, home in enumerate(teams) for away in teams[i + 1 :]]
        for seq, (home, away) in enumerate(pairs, start=1):
            result = {}
            if complete:
                goals = (1, 1) if draws else (2, 0)
                result = {
                    "home_goals": goals[0],
                    "away_goals": goals[1],
                    "home_points": 1 if draws else 3,
                    "away_points": 1 if draws else 0,
                    "reported_by": UserFactory(),
                    "reported_at": timezone.now(),
                }
            MatchFactory(
                stage=source,
                group=1,
                sequence=seq,
                home_team=home,
                away_team=away,
                status=Match.Status.COMPLETED if complete else Match.Status.SCHEDULED,
                **result,
            )
        return target

    return make


def _url(stage, name):
    kwargs = {"slug": stage.league.tournament.slug, "abbrev": stage.league.abbrev}
    return reverse(name, kwargs={**kwargs, "pk": stage.pk})


def _preview(client, target):
    return client.get(_url(target, "soccer:advance_preview")).content.decode()


def _advance(client, target, **data):
    return client.post(_url(target, "soccer:advance_confirm"), data)


def _report(client, resp):
    assert resp.status_code == 302
    assert "advance/report/" in resp.url
    return client.get(resp.url).content.decode()


class TestPreview:
    def test_standings_with_cut_line_and_confirm_form(self, host_client, advanceable):
        html = _preview(host_client, advanceable(n=6))
        for i in range(1, 7):
            assert f"Team{i}" in html
        assert 'data-qualifies="true"' in html
        assert 'data-qualifies="false"' in html
        assert 'data-cut="true"' in html
        assert 'name="confirm"' in html
        assert 'name="confirmed_cut_token"' not in html

    def test_under_supply_hides_the_form(self, host_client, advanceable):
        html = _preview(host_client, advanceable(n=4, size=8))
        assert "Under-supply: 4 teams available, bracket wants 8." in html
        assert 'name="confirm"' not in html

    def test_tie_at_cut_warns_and_embeds_token(self, host_client, advanceable):
        target = advanceable(size=2, draws=True)
        assert _advance_state(target).tie_at_cut
        html = _preview(host_client, target)
        assert "decided by start number" in html
        assert 'name="confirmed_cut_token"' in html

    def test_incomplete_source_links_progress(self, host_client, advanceable):
        target = advanceable(complete=False)
        html = _preview(host_client, target)
        assert "Source stage has 6 matches outstanding." in html
        source = target.soccer_config.seed_source_stage
        assert _url(source, "soccer:stage_progress") in html
        assert 'name="confirm"' not in html


class TestConfirm:
    def test_seeds_generates_and_reports_without_fields(self, host_client, advanceable):
        target = advanceable()
        report = _report(host_client, _advance(host_client, target))
        assert target.entries.count() == 4
        assert Match.objects.filter(stage=target).count() == 3
        assert "4 entries seeded." in report
        assert "3 matches generated." in report
        assert "Schedule these matches" in report
        assert "Open fixtures" in report
        assert "#1</span> Team1" in report

    @pytest.mark.parametrize("data", [{}, {"confirmed_cut_token": "not-a-valid-signed-token"}])
    def test_tie_without_valid_token_returns_to_preview(self, host_client, advanceable, data):
        target = advanceable(size=2, draws=True)
        resp = _advance(host_client, target, **data)
        assert resp.url == _url(target, "soccer:advance_preview")
        assert not target.entries.exists()

    def test_tie_with_matching_token_advances(self, host_client, advanceable):
        target = advanceable(size=2, draws=True)
        token = _serialize_cut_snapshot(_advance_state(target).cut_snapshot)
        _report(host_client, _advance(host_client, target, confirmed_cut_token=token))
        assert target.entries.count() == 2

    def test_under_supply_stops_at_seed(self, host_client, advanceable):
        target = advanceable(n=4, size=8)
        report = _report(host_client, _advance(host_client, target))
        assert "<strong>seed</strong>" in report
        assert "N=8" in report and "A=4" in report
        assert not target.entries.exists()

    def test_target_with_matches_stops_at_seed(self, host_client, advanceable):
        target = advanceable()
        MatchFactory(stage=target, sequence=1, code="SOC#2:F")
        assert "<strong>seed</strong>" in _report(host_client, _advance(host_client, target))
        assert not target.entries.exists()

    def test_non_adjacent_target_is_refused_before_seeding(self, host_client, advanceable, league):
        # auto_seed_from_source would seed a non-adjacent target; only the view guard stops it.
        target = advanceable()
        target.order = 3
        target.save(update_fields=["order"])
        StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN, order=2)
        report = _report(host_client, _advance(host_client, target))
        assert "direct-next" in report
        assert not target.entries.exists()
        assert not Match.objects.filter(stage=target).exists()

    def test_generator_failure_keeps_seeded_entries(self, host_client, advanceable, monkeypatch):
        def boom(stage, *, actor=None, fingerprint=None, edits=None):
            raise FixtureGenerationError("synthetic generator failure")

        monkeypatch.setattr("soccer.views.advance.generate_fixtures", boom)
        target = advanceable()
        report = _report(host_client, _advance(host_client, target))
        assert "<strong>generate</strong>" in report
        assert "synthetic generator failure" in report
        assert target.entries.count() == 4
        assert not Match.objects.filter(stage=target).exists()

    def test_advancing_does_not_place_matches(self, host_client, advanceable, monkeypatch):
        calls = []
        monkeypatch.setattr("soccer.scheduling.autoplace_stage", lambda *a, **k: calls.append(1))
        target = advanceable()
        report = _report(host_client, _advance(host_client, target))
        assert not calls
        assert not Match.objects.filter(stage=target, scheduled_start__isnull=False).exists()
        assert not Match.objects.filter(stage=target, field__isnull=False).exists()
        assert "2 matches placed" not in report

    def test_report_lists_every_match_with_readable_placeholders(self, host_client, advanceable):
        target = advanceable()
        report = _report(host_client, _advance(host_client, target))
        assert "Team1 vs Team4" in report
        assert "Winner SF1 vs Winner SF2" in report
        assert "Winner of" not in report

    def test_report_ignores_unknown_keys_from_an_older_deploy(self, host_client, advanceable):
        target = advanceable()
        session = host_client.session
        session[f"advance_report_{target.pk}"] = {"seeded_count": 4, "placed_count": 2}
        session.save()
        html = host_client.get(_url(target, "soccer:advance_report")).content.decode()
        assert "4 entries seeded." in html

    def test_report_is_consumed_once(self, host_client, advanceable):
        target = advanceable()
        _report(host_client, _advance(host_client, target))
        html = host_client.get(_url(target, "soccer:advance_report")).content.decode()
        assert "No report yet." in html


class TestLeagueDetailCta:
    def _html(self, client, league):
        slug = league.tournament.slug
        url = reverse("tournament:league_detail", kwargs={"slug": slug, "abbrev": league.abbrev})
        return client.get(url).content.decode()

    def test_eligible_target_gets_primary_cta(self, host_client, advanceable, league):
        advanceable()
        html = self._html(host_client, league)
        assert "advance/preview/" in html
        assert "Advance to" in html

    def test_incomplete_source_links_progress(self, host_client, advanceable, league):
        advanceable(complete=False)
        html = self._html(host_client, league)
        assert "6 outstanding" in html
        assert "progress/" in html

    def test_target_with_matches_is_unavailable(self, host_client, advanceable, league):
        target = advanceable()
        MatchFactory(stage=target, sequence=1, code="SOC#2:F")
        assert "Advance unavailable" in self._html(host_client, league)

    def test_under_supply_is_unavailable(self, host_client, advanceable, league):
        advanceable(n=4, size=8)
        html = self._html(host_client, league)
        assert "advance/preview/" not in html
        assert "Advance unavailable" in html

    def test_unconfigured_target_is_unavailable(self, host_client, league):
        StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN, order=1)
        StageFactory(league=league, stage_type=STAGE_TYPE_SINGLE_ELIM, order=2)
        html = self._html(host_client, league)
        assert "advance/preview/" not in html
        assert "Advance unavailable" in html

    @pytest.mark.parametrize("role", ["scorer", "viewer"])
    def test_hidden_from_non_hosts(self, client_for, public_tournament, advanceable, league, role):
        advanceable()
        assert "advance/preview/" not in self._html(client_for(role), league)


def test_preview_query_count_bounded(host_client, advanceable, django_assert_max_num_queries):
    target = advanceable(n=8, size=8)
    url = _url(target, "soccer:advance_preview")
    host_client.get(url)
    with django_assert_max_num_queries(45):
        assert host_client.get(url).status_code == 200
