import datetime as dt
import re

import pytest
from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType
from django.urls import reverse
from django.utils import timezone

from core.models import StageEntry, Team
from core.tests.factories import (
    FieldFactory,
    LeagueFactory,
    StageFactory,
    TeamFactory,
)
from soccer.fixtures.errors import FixtureGenerationError
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
    Match,
)
from soccer.services.advance import advance_state
from soccer.tests.factories import (
    FieldAvailabilityFactory,
    MatchFactory,
    RefereeAvailabilityFactory,
    RefereeFactory,
    RefereeLeagueEligibilityFactory,
)
from soccer.views.seeding import _serialize_cut_snapshot

pytestmark = pytest.mark.django_db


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
        assert 'id="advance-form"' in html
        assert 'name="confirmed_cut_token"' not in html
        assert html.count("checked") == 4  # the qualifiers are pre-ticked, nothing else
        assert 'name="advance"' in html

    def test_under_supply_does_not_hide_the_form(self, host_client, advanceable):
        html = _preview(host_client, advanceable(n=4, size=8))
        assert 'id="advance-form"' in html
        assert "Under-supply" not in html
        assert 'id="advance-note"' in html and "8 places" in html
        assert html.count("checked") == 4

    def test_tie_at_cut_warns_and_embeds_token(self, host_client, advanceable):
        target = advanceable(size=2, draws=True)
        assert advance_state(target).tie_at_cut
        html = _preview(host_client, target)
        assert "decided by start number" in html
        assert 'name="confirmed_cut_token"' in html

    def test_incomplete_source_links_progress(self, host_client, advanceable):
        target = advanceable(complete=False)
        html = _preview(host_client, target)
        assert "Source stage has 6 matches outstanding." in html
        source = target.soccer_config.seed_source_stage
        assert _url(source, "soccer:stage_progress") in html
        assert 'id="advance-form"' not in html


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
        token = _serialize_cut_snapshot(advance_state(target).cut_snapshot)
        _report(host_client, _advance(host_client, target, confirmed_cut_token=token))
        assert target.entries.count() == 2

    def test_a_plain_post_under_supply_seeds_the_pre_ticked_teams(self, host_client, advanceable):
        target = advanceable(n=4, size=8)
        report = _report(host_client, _advance(host_client, target))
        assert "4 entries seeded." in report
        assert _seeded(target) == ["Team1", "Team2", "Team3", "Team4"]

    def test_a_plain_post_skips_a_withdrawn_qualifier(self, host_client, advanceable):
        target = advanceable(n=6, size=4)
        _withdraw(target, "Team2")
        _report(host_client, _advance(host_client, target))
        assert _seeded(target) == ["Team1", "Team3", "Team4"]

    def test_target_with_matches_stops_at_seed(self, host_client, advanceable):
        target = advanceable()
        MatchFactory(stage=target, sequence=1, code="SOC#2:F")
        assert "<strong>seed</strong>" in _report(host_client, _advance(host_client, target))
        assert not target.entries.exists()

    def test_a_non_adjacent_source_named_by_the_stage_is_advanced_from(
        self, host_client, advanceable, league
    ):
        # "Teams come from" names the source; a stage in between does not stop it.
        target = advanceable()
        target.order = 3
        target.save(update_fields=["order"])
        StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN, order=2)
        report = _report(host_client, _advance(host_client, target))
        assert "direct-next" not in report
        assert target.entries.count() == 4

    def test_generator_failure_keeps_seeded_entries(self, host_client, advanceable, monkeypatch):
        def boom(stage, *, actor=None, fingerprint=None, edits=None, confirmed_kinds=None):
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
        monkeypatch.setattr(
            "soccer.schedule.autoplace.autoplace_stage", lambda *a, **k: calls.append(1)
        )
        target = advanceable()
        report = _report(host_client, _advance(host_client, target))
        assert not calls
        assert not Match.objects.filter(stage=target, scheduled_start__isnull=False).exists()
        assert not Match.objects.filter(stage=target, field__isnull=False).exists()
        assert "2 matches scheduled" not in report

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


def _team(target, name):
    return Team.objects.get(league=target.league, name=name)


def _withdraw(target, name):
    source = target.soccer_config.seed_source_stage
    entry = StageEntry.objects.get(stage=source, team=_team(target, name))
    entry.status = StageEntry.Status.WITHDRAWN
    entry.save()


def _ticked(html):
    """Names of the teams whose Advance checkbox is ticked in the preview."""
    return re.findall(r'aria-label="Advance ([^"]+)"\s*checked', html)


def _pick(client, target, *names):
    ids = [_team(target, n).pk for n in names]
    return _advance(client, target, selection="1", advance=ids)


def _seeded(target):
    return [e.team.name for e in target.entries.select_related("team").order_by("seed")]


class TestHostSelection:
    """The host's ticks decide who advances; the qualifiers are only pre-ticked (#375)."""

    def test_the_qualifiers_are_pre_ticked_and_everyone_else_can_be_ticked(
        self, host_client, advanceable, league
    ):
        TeamFactory(league=league, name="Guest")
        target = advanceable(n=6, size=4)
        html = _preview(host_client, target)
        assert _ticked(html) == ["Team1", "Team2", "Team3", "Team4"]
        # Source teams below the cut and a league team outside the source can be ticked too.
        assert 'aria-label="Advance Team6"' in html and 'aria-label="Advance Guest"' in html

    def test_a_withdrawn_qualifier_is_not_ticked_and_the_note_says_so(
        self, host_client, advanceable
    ):
        target = advanceable(n=6, size=4)
        _withdraw(target, "Team2")
        html = _preview(host_client, target)
        assert _ticked(html) == ["Team1", "Team3", "Team4"]
        assert "4 qualify, 1 withdrawn (Team2): pick a replacement or continue with 3." in html
        assert "withdrawn from" in html
        assert 'id="advance-form"' in html  # never blocks

    def test_continuing_with_fewer_after_a_withdrawal_advances_them(self, host_client, advanceable):
        target = advanceable(n=6, size=4)
        _withdraw(target, "Team2")
        _report(host_client, _pick(host_client, target, "Team1", "Team3", "Team4"))
        assert _seeded(target) == ["Team1", "Team3", "Team4"]
        assert Match.objects.filter(stage=target).exists()

    def test_a_disqualified_team_is_replaced_by_the_next_ranked_team(
        self, host_client, advanceable
    ):
        target = advanceable(n=6, size=4)
        _withdraw(target, "Team2")
        _report(host_client, _pick(host_client, target, "Team1", "Team3", "Team4", "Team5"))
        assert _seeded(target) == ["Team1", "Team3", "Team4", "Team5"]

    def test_the_host_can_pick_a_non_qualifier_and_untick_a_qualifier(
        self, host_client, advanceable
    ):
        target = advanceable(n=6, size=4)
        _report(host_client, _pick(host_client, target, "Team2", "Team3", "Team4", "Team6"))
        # Seeds follow the standings of the ticked teams, whatever order they were ticked in.
        assert _seeded(target) == ["Team2", "Team3", "Team4", "Team6"]

    def test_a_team_from_outside_the_source_is_seeded_after_the_ranked_ones(
        self, host_client, advanceable, league
    ):
        TeamFactory(league=league, name="Guest")
        target = advanceable(n=6, size=4)
        _report(host_client, _pick(host_client, target, "Guest", "Team1", "Team2", "Team3"))
        assert _seeded(target) == ["Team1", "Team2", "Team3", "Guest"]

    def test_a_withdrawn_team_can_still_be_ticked_on_purpose(self, host_client, advanceable):
        target = advanceable(n=6, size=4)
        _withdraw(target, "Team2")
        _report(host_client, _pick(host_client, target, "Team1", "Team2", "Team3", "Team4"))
        assert _seeded(target) == ["Team1", "Team2", "Team3", "Team4"]

    def test_the_commit_records_the_selection_in_the_audit_entries(
        self, host_client, advanceable, league
    ):
        TeamFactory(league=league, name="Guest")
        target = advanceable(n=6, size=4)
        _withdraw(target, "Team2")
        _report(host_client, _pick(host_client, target, "Team1", "Team3", "Team4", "Guest"))
        entries = LogEntry.objects.filter(
            content_type=ContentType.objects.get_for_model(StageEntry),
            action=LogEntry.Action.CREATE,
            additional_data__advance_selection__isnull=False,
        )
        assert entries.count() == 4
        recorded = entries.first().additional_data["advance_selection"]
        assert recorded["selected"] == ["Team1", "Team3", "Team4", "Guest"]
        assert recorded["not_pre_ticked"] == ["Guest"]
        assert recorded["outside_source"] == ["Guest"]
        assert recorded["withdrawn_picked"] == []

    @pytest.mark.parametrize(
        ("names", "message"),
        [
            (["Team1"], "Pick at least 2 teams"),
            ([], "Pick at least 2 teams"),
            (["Team1", "Team2", "Team3", "Team4", "Team5"], "the knockout takes 4"),
        ],
    )
    def test_a_selection_the_target_cannot_take_is_refused_before_anything_is_written(
        self, host_client, advanceable, names, message
    ):
        target = advanceable(n=6, size=4)
        report = _report(host_client, _pick(host_client, target, *names))
        assert message in report
        assert not target.entries.exists() and not Match.objects.filter(stage=target).exists()

    def test_a_team_of_another_league_is_refused(self, host_client, advanceable):
        target = advanceable(n=6, size=4)
        stranger = TeamFactory(
            league=LeagueFactory(tournament=target.league.tournament, abbrev="ZZ")
        )
        resp = _advance(
            host_client, target, selection="1", advance=[stranger.pk, _team(target, "Team1").pk]
        )
        assert "are not in" in _report(host_client, resp)
        assert not target.entries.exists()

    def test_the_default_ticks_advance_the_plain_top_n(self, host_client, advanceable):
        target = advanceable(n=6, size=4)
        ids = [_team(target, f"Team{i}").pk for i in range(1, 5)]
        _report(host_client, _advance(host_client, target, selection="1", advance=ids))
        assert _seeded(target) == ["Team1", "Team2", "Team3", "Team4"]

    @pytest.mark.parametrize(
        ("target_type", "config", "pre_ticked", "withdrawn_leaves_ok"),
        [
            (STAGE_TYPE_SWISS, {"swiss_rounds": 2}, 6, True),
            (STAGE_TYPE_ROUND_ROBIN, {"rr_legs": 1}, 6, True),
            (STAGE_TYPE_SINGLE_ELIM, {"knockout_format": "bracket"}, 4, True),
            (STAGE_TYPE_SINGLE_ELIM, {"knockout_format": "page_playoff"}, 4, True),
            (STAGE_TYPE_SINGLE_ELIM, {"knockout_format": "final_third"}, 4, False),
        ],
        ids=["swiss", "round_robin", "bracket", "page_playoff", "final_third"],
    )
    def test_every_target_type_pre_ticks_the_qualifiers_and_follows_the_host(
        self, host_client, advanceable, league, target_type, config, pre_ticked, withdrawn_leaves_ok
    ):
        TeamFactory(league=league, name="Guest")
        target = advanceable(n=6, size=4, target_type=target_type, **config)
        html = _preview(host_client, target)
        assert len(_ticked(html)) == pre_ticked

        _withdraw(target, "Team2")
        html = _preview(host_client, target)
        assert "Team2" not in _ticked(html) and len(_ticked(html)) == pre_ticked - 1
        assert 'id="advance-form"' in html and "1 withdrawn (Team2)" in html

        names = [n for n in _ticked(html)]
        if not withdrawn_leaves_ok:
            # Final and third place needs exactly four: continuing with three is refused, and
            # nothing is written.
            report = _report(host_client, _pick(host_client, target, *names))
            assert "exactly 4 teams" in report and not target.entries.exists()
        # A replacement from the source, or a league team outside it, completes the pick.
        replacement = "Team5" if target_type == STAGE_TYPE_SINGLE_ELIM else "Guest"
        names = [*names, replacement] if replacement not in names else names
        report = _report(host_client, _pick(host_client, target, *names))
        assert "Team2" not in _seeded(target) and replacement in _seeded(target)
        assert len(_seeded(target)) == len(names)
        assert Match.objects.filter(stage=target).exists()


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

    def test_under_supply_is_still_available(self, host_client, advanceable, league):
        advanceable(n=4, size=8)
        html = self._html(host_client, league)
        assert "advance/preview/" in html
        assert "Advance unavailable" not in html

    def test_unconfigured_target_is_unavailable(self, host_client, league):
        StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN, order=1)
        StageFactory(league=league, stage_type=STAGE_TYPE_SINGLE_ELIM, order=2)
        html = self._html(host_client, league)
        assert "advance/preview/" not in html
        assert "Advance unavailable" in html

    @pytest.mark.parametrize("role", ["referee", "viewer"])
    def test_hidden_from_non_hosts(self, client_for, public_tournament, advanceable, league, role):
        advanceable()
        assert "advance/preview/" not in self._html(client_for(role), league)


def test_preview_query_count_bounded(host_client, advanceable, django_assert_max_num_queries):
    target = advanceable(n=8, size=8)
    url = _url(target, "soccer:advance_preview")
    host_client.get(url)
    with django_assert_max_num_queries(46):  # + the running-tournaments banner
        assert host_client.get(url).status_code == 200


class TestPlannedBracket:
    """#378: the knockout exists as pairing-pending rows before its teams are known."""

    def _setup(self, host_client, advanceable, tournament):
        target = advanceable()
        # Plan first: the source is complete here, but the bracket rows come before the seeds.
        FieldAvailabilityFactory(
            field=FieldFactory(tournament=tournament),
            date=tournament.start_date,
            starts_at=dt.time(9, 0),
            ends_at=dt.time(17, 0),
        )
        resp = host_client.post(_url(target, "tournament:stage_plan_fixtures_confirm"))
        assert resp.status_code == 302
        return target

    def test_plan_creates_all_rows_without_teams(self, host_client, advanceable, tournament):
        target = self._setup(host_client, advanceable, tournament)
        rows = list(Match.objects.filter(stage=target).order_by("sequence"))
        assert len(rows) == 3
        assert all(m.is_pairing_pending and m.status_label == "Not scheduled" for m in rows)
        assert [(m.home_placeholder, m.away_placeholder) for m in rows[:2]] == [
            ("Seed 1", "Seed 4"),
            ("Seed 2", "Seed 3"),
        ]
        assert rows[2].home_placeholder.startswith("Winner of ")
        assert not target.entries.exists()

    def test_advance_fills_the_planned_rows_and_keeps_their_times(
        self, host_client, advanceable, tournament, league
    ):
        target = self._setup(host_client, advanceable, tournament)
        ref = RefereeFactory(tournament=tournament)
        RefereeLeagueEligibilityFactory(referee=ref, league=league)
        day_start = timezone.make_aware(dt.datetime.combine(tournament.start_date, dt.time(9, 0)))
        RefereeAvailabilityFactory(
            referee=ref,
            starts_at=day_start - dt.timedelta(hours=1),
            ends_at=day_start + dt.timedelta(hours=8),
        )
        from soccer.schedule.autoplace import autoplace_stage

        autoplace_stage(target)
        before = {m.code: (m.pk, m.scheduled_start, m.field_id) for m in target.matches.all()}
        assert all(start is not None for _pk, start, _f in before.values())

        _report(host_client, _advance(host_client, target))

        after = {m.code: (m.pk, m.scheduled_start, m.field_id) for m in target.matches.all()}
        assert after == before
        semi = Match.objects.get(stage=target, code__endswith="SF1")
        assert semi.home_team.name == "Team1" and semi.away_team.name == "Team4"
        assert not semi.is_pairing_pending
        final = Match.objects.get(stage=target, code__endswith=":F")
        assert final.is_pairing_pending

    def test_one_click_fill_requires_red_confirmation_for_a_team_overlap(
        self, host_client, advanceable, tournament, league
    ):
        target = self._setup(host_client, advanceable, tournament)
        source = target.soccer_config.seed_source_stage
        team = source.entries.order_by("seed").first().team
        start = timezone.make_aware(dt.datetime.combine(tournament.start_date, dt.time(9)))
        planned = target.matches.order_by("sequence").first()
        planned.scheduled_start = start
        planned.field = tournament.fields.first()
        planned.save()
        other = StageFactory(league=league, order=target.order + 1)
        MatchFactory(
            stage=other,
            home_team=team,
            scheduled_start=start,
            field=FieldFactory(tournament=tournament),
        )
        template = tournament.schedule_template
        template.rest_threshold_minutes = 0
        template.save()

        refused = _advance(host_client, target)

        assert refused.status_code == 200
        assert b'name="confirm_red"' in refused.content
        planned.refresh_from_db()
        assert planned.home_team_id is None
        amber = _advance(host_client, target, confirm_blocked="1", confirm_kinds=["team_overlap"])
        assert amber.status_code == 200
        accepted = _advance(host_client, target, confirm_red="1", confirm_kinds=["team_overlap"])
        assert accepted.status_code == 302
        planned.refresh_from_db()
        assert planned.home_team_id is not None
        assert LogEntry.objects.filter(
            content_type__model="match",
            object_pk=str(planned.pk),
            changes__has_key="confirmed_team_overlap",
        ).exists()

    def test_a_short_supply_fills_what_it_can_of_the_planned_rows(
        self, host_client, advanceable, tournament
    ):
        target = advanceable(n=3, size=4)
        host_client.post(_url(target, "tournament:stage_plan_fixtures_confirm"))
        planned = {m.pk for m in target.matches.all()}
        assert len(planned) == 3

        _advance(host_client, target)

        assert _seeded(target) == ["Team1", "Team2", "Team3"]
        assert target.matches.count() == 2 and {m.pk for m in target.matches.all()} <= planned

    def test_a_host_selection_below_supply_fills_the_planned_rows(
        self, host_client, advanceable, tournament
    ):
        target = advanceable(n=3, size=4)
        host_client.post(_url(target, "tournament:stage_plan_fixtures_confirm"))
        planned = {m.code: m.pk for m in target.matches.all()}
        assert len(planned) == 3

        _report(host_client, _pick(host_client, target, "Team1", "Team2", "Team3"))

        assert _seeded(target) == ["Team1", "Team2", "Team3"]
        kept = {m.code: m.pk for m in target.matches.all() if m.pk in planned.values()}
        assert kept and set(kept.values()) <= set(planned.values())
        assert not target.matches.filter(home_placeholder__startswith="Seed ").exists()

    def test_planned_rows_do_not_block_advance(self, host_client, advanceable, tournament):
        target = self._setup(host_client, advanceable, tournament)
        state = advance_state(target)
        assert state.is_eligible
