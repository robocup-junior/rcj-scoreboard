"""Regression tests for the step 1 (Scheduling) review findings, 2026-11-04 (V1-n)."""

import re

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import Stage, StageRound, Team
from core.tests.factories import StageFactory
from soccer.models import STAGE_TYPE_SINGLE_ELIM, STAGE_TYPE_SWISS, Match, SoccerStageConfig
from soccer.services.advance import advance_state
from soccer.services.stage_source import expected_team_ids, source_has_results, source_is_complete
from soccer.tests.factories import MatchFactory, SoccerStageConfigFactory
from soccer.tests.test_auto_seed import _source, _target
from tests.audit_guard import unlogged_writes

pytestmark = pytest.mark.django_db


def test_v1_2_expected_team_ids_follow_the_receiving_stages_place_range():
    source, teams = _source(8)
    target = _target(source, size=4, takes_from_place=5, takes_to_place=8)
    ids, found_source = expected_team_ids(Stage.objects.get(pk=target.pk))
    assert found_source == source
    assert ids == {team.pk for team in teams[4:8]}


def test_v1_3_unpaired_planned_swiss_rows_do_not_block_an_early_end():
    source, _teams = _source(4)
    with unlogged_writes("test data: turn the round robin source into a Swiss stage"):
        Stage.objects.filter(pk=source.pk).update(stage_type=STAGE_TYPE_SWISS)
        SoccerStageConfig.objects.filter(stage=source).update(rr_legs=None, swiss_rounds=3)
    source = Stage.objects.get(pk=source.pk)
    paired = StageRound.objects.create(stage=source, index=1, paired_at=timezone.now())
    with unlogged_writes("test data: put the played matches into round 1"):
        Match.objects.filter(stage=source).update(stage_round=paired)
    for index in (2, 3):  # planned ahead, never paired
        planned = StageRound.objects.create(stage=source, index=index, paired_at=None)
        MatchFactory(stage=source, stage_round=planned, home_team=None, away_team=None)
    assert source_has_results(source)
    assert source_is_complete(source)


def test_v1_4_reset_to_source_ignores_rows_planned_ahead(host_client, league):
    first = StageFactory(league=league, stage_type=STAGE_TYPE_SINGLE_ELIM, order=1)
    SoccerStageConfigFactory(stage=first, se_bracket_size=4)
    MatchFactory(
        stage=first,
        home_team=None,
        away_team=None,
        home_placeholder="Seed 1",
        away_placeholder="Seed 4",
    )
    url = reverse(
        "tournament:entry_populate_from_source",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev, "pk": first.pk},
    )

    assert host_client.get(url).status_code == 200  # the confirm page, not "unfreeze it first"

    MatchFactory(stage=first)  # a real fixture: now it refuses
    assert host_client.get(url).status_code == 302


def test_v1_7_generate_keeps_the_hand_edits_after_a_stale_re_render(host_client, advanceable):
    from soccer.tests.test_advance_wizard import _hidden, _team, _teams_step, _url

    target = advanceable(n=6, size=4)
    _teams_step(host_client, target, "Team1", "Team2", "Team3", "Team4")
    gen_url = _url(target, "soccer:advance_generate")
    benched = _team(target, "Team2").pk
    html = host_client.get(gen_url, {"bench": benched}).content.decode()
    fields = _hidden(html)
    assert fields["bench"] == [str(benched)]
    # The stage changes after the host looked, so the fingerprint is stale.
    _teams_step(host_client, target, "Team1", "Team2", "Team3", "Team5")

    response = host_client.post(gen_url, fields)

    assert response.status_code == 200
    assert not Match.objects.filter(stage=target).exists()
    assert _hidden(response.content.decode())["bench"] == [str(benched)]


class TestSkipTheSteps:
    """V1-9: "Skip the steps" keeps the seeds set by hand and asks about a tie at the cut."""

    def _skip(self, client, target, *names, **extra):
        from soccer.tests.test_advance_wizard import _team, _url

        ids = [_team(target, n).pk for n in names]
        return client.post(
            _url(target, "soccer:advance_confirm"),
            {"selection": "1", "advance": ids, **extra},
        )

    def test_hand_set_seeds_survive_a_skip(self, host_client, advanceable):
        from core.models import StageEntry
        from soccer.tests.test_advance_wizard import _seeds, _team, _teams_step, _url

        target = advanceable(n=6, size=4)
        _teams_step(host_client, target, "Team1", "Team2", "Team3", "Team4")
        entry = StageEntry.objects.get(stage=target, team=_team(target, "Team3"))
        host_client.post(_url(target, "soccer:advance_seeding"), {f"seed-{entry.pk}": 1})
        by_hand = _seeds(target)
        assert by_hand["Team3"] == 1

        self._skip(host_client, target, "Team1", "Team2", "Team3", "Team4")

        assert _seeds(target) == by_hand
        assert Match.objects.filter(stage=target).exists()

    def test_a_tie_at_the_cut_needs_the_tick_on_skip(self, host_client, advanceable):
        from soccer.tests.test_advance_wizard import _url

        target = advanceable(n=4, size=2, draws=True)
        state_url = _url(target, "soccer:advance_preview")
        suggested = advance_state(target).plan.suggested_ids
        names = [t.name for t in Team.objects.filter(pk__in=suggested)]

        refused = self._skip(host_client, target, *names)

        assert refused.status_code == 302 and refused.url == state_url
        assert not Match.objects.filter(stage=target).exists()
        accepted = self._skip(host_client, target, *names, tie_ok="1")
        assert accepted.status_code == 302 and accepted.url != state_url
        assert Match.objects.filter(stage=target).exists()


def test_v1_13_a_second_advance_post_keeps_the_first_report(host_client, advanceable):
    from soccer.tests.test_advance_wizard import _url

    target = advanceable(n=4, size=4)
    ids = [t.pk for t in Team.objects.filter(league=target.league)]
    body = {"selection": "1", "advance": ids}
    first = host_client.post(_url(target, "soccer:advance_confirm"), body)
    assert first.status_code == 302 and first.url == _url(target, "soccer:advance_report")

    second = host_client.post(_url(target, "soccer:advance_confirm"), body)

    assert second.status_code == 302 and second.url == _url(target, "soccer:advance_report")
    page = host_client.get(second.url)
    assert b"already has fixtures" not in page.content
    assert b"Generated" in page.content or b"match" in page.content


@pytest.mark.parametrize("one_click", [False, True])
def test_v1_15_source_planned_swiss_rounds_are_kept_until_generation(
    host_client, league, one_click
):
    from soccer.fixtures import generate_swiss_round
    from soccer.tests.factories import make_soccer_stage
    from soccer.tests.test_advance_wizard import _hidden, _url
    from soccer.tests.test_swiss_fixtures import _play

    source, _ = make_soccer_stage(STAGE_TYPE_SWISS, entries=4, swiss_rounds=3, league=league)
    round_one = generate_swiss_round(source)
    _play(round_one)
    planned = Match.objects.filter(stage=source, stage_round__paired_at__isnull=True)
    assert planned.count() == 4
    target = StageFactory(
        league=source.league, stage_type=STAGE_TYPE_SINGLE_ELIM, order=source.order + 1
    )
    SoccerStageConfigFactory(stage=target, se_bracket_size=2, seed_source_stage=source)
    ids = [t.pk for t in Team.objects.filter(league=source.league).order_by("start_number")[:2]]

    response = host_client.post(
        _url(target, "soccer:advance_confirm" if one_click else "soccer:advance_teams"),
        {"selection": "1", "advance": ids, "confirm_replace": "1"},
    )

    assert response.status_code == 302
    assert target.entries.count() == 2
    if not one_click:
        assert planned.count() == 4  # still planned: the host may leave the wizard here

        html = host_client.get(_url(target, "soccer:advance_generate")).content.decode()
        host_client.post(_url(target, "soccer:advance_generate"), _hidden(html))

    assert Match.objects.filter(stage=target).exists()
    assert not Match.objects.filter(stage=source, stage_round__paired_at__isnull=True).exists()


class TestFillingAPlannedRowChecksItsTeams:
    """V1-16: the teams paired into a planned row get the usual overlap and rest checks."""

    def _world(self, league):
        import datetime

        from soccer.fixtures import commit_proposal, plan_fixtures
        from soccer.schedule import autoplace as scheduling
        from soccer.tests.factories import make_soccer_stage
        from soccer.tests.scheduling_helpers import (
            eligible_referee,
            open_field,
            scheduled_match,
            slot_25,
        )
        from soccer.tests.test_swiss_fixtures import _play

        stage, _ = make_soccer_stage(STAGE_TYPE_SWISS, entries=4, swiss_rounds=2, league=league)
        tournament = league.tournament
        slot_25(tournament)
        template = tournament.schedule_template
        template.rest_threshold_minutes = 0
        template.save(update_fields=["rest_threshold_minutes"])
        open_field(tournament, end=datetime.time(18))
        eligible_referee(league)
        commit_proposal(stage, fingerprint=plan_fixtures(stage).fingerprint())
        scheduling.autoplace_stage(stage)
        _play(StageRound.objects.get(stage=stage, index=1))
        planned = list(Match.objects.filter(stage=stage, stage_round__index=2).order_by("sequence"))
        assert all(m.scheduled_start for m in planned)
        # Every team also plays elsewhere at the first planned row's time.
        other = StageFactory(
            league=league, stage_type=STAGE_TYPE_SINGLE_ELIM, order=stage.order + 1
        )
        teams = list(Team.objects.filter(league=league).order_by("pk"))
        extra = open_field(tournament, end=datetime.time(18))
        for sequence, (home, away) in enumerate(((teams[0], teams[1]), (teams[2], teams[3]))):
            scheduled_match(
                other,
                sequence=sequence + 1,
                start=planned[0].scheduled_start,
                field=extra,
                home_team=home,
                away_team=away,
            )
        return stage, planned

    def _post(self, client, stage, **extra):
        from soccer.fixtures import plan_fixtures
        from soccer.tests.test_advance_wizard import _url

        body = {"fingerprint": plan_fixtures(stage).fingerprint(), **extra}
        return client.post(_url(stage, "tournament:stage_next_round"), body)

    def test_a_team_in_two_places_asks_for_the_red_confirmation(self, host_client, league):
        stage, planned = self._world(league)

        refused = self._post(host_client, stage)

        assert refused.status_code == 200
        assert b"confirm_red" in refused.content and b"Generate anyway" in refused.content
        assert StageRound.objects.get(stage=stage, index=2).paired_at is None
        amber_only = self._post(
            host_client, stage, confirm_blocked="1", confirm_kinds=["team_overlap"]
        )
        assert amber_only.status_code == 200  # the amber button does not cover a red kind
        assert StageRound.objects.get(stage=stage, index=2).paired_at is None

        ok = self._post(host_client, stage, confirm_red="1", confirm_kinds=["team_overlap"])

        assert ok.status_code == 302
        assert StageRound.objects.get(stage=stage, index=2).paired_at is not None
        assert Match.objects.get(pk=planned[0].pk).scheduled_start == planned[0].scheduled_start

    def test_the_automatic_pairing_never_asks(self, league, host):
        from soccer.fixtures import generate_swiss_round

        stage, _planned = self._world(league)

        round_ = generate_swiss_round(stage, keep_planned=True)

        assert round_.paired_at is not None

    def test_new_short_notice_warning_keeps_the_previous_red_confirmation(
        self, host_client, league, monkeypatch
    ):
        import datetime
        import re
        from types import SimpleNamespace

        from soccer.fixtures import fill_checks

        stage, planned = self._world(league)
        template = league.tournament.schedule_template
        template.rest_threshold_minutes = 30
        template.save()
        now = [planned[0].scheduled_start - datetime.timedelta(minutes=31)]
        monkeypatch.setattr(fill_checks, "timezone", SimpleNamespace(now=lambda: now[0]))
        first = self._post(host_client, stage)
        assert first.status_code == 200
        first_kinds = re.findall(r'name="confirm_kinds" value="([^"]+)"', first.content.decode())
        assert "team_overlap" in first_kinds and "short_notice" not in first_kinds

        now[0] += datetime.timedelta(minutes=2)
        second = self._post(host_client, stage, confirm_red="1", confirm_kinds=first_kinds)
        second_kinds = re.findall(r'name="confirm_kinds" value="([^"]+)"', second.content.decode())

        assert second.status_code == 200
        assert set(first_kinds) | {"short_notice"} <= set(second_kinds)
        assert b'name="confirm_red"' in second.content
        accepted = self._post(host_client, stage, confirm_red="1", confirm_kinds=second_kinds)
        assert accepted.status_code == 302
        assert StageRound.objects.get(stage=stage, index=2).paired_at is not None


def test_v1_18_the_indexed_conflict_map_equals_comparing_every_pair(league):
    from core.tests.factories import TeamFactory
    from soccer.referees.conflicts import ConflictRules, affiliation_kinds, conflict_map
    from soccer.tests.factories import RefereeFactory

    tournament = league.tournament
    specs = [
        (["Alpha School"], ["germany"]),
        (["alpha  school"], []),
        ([], ["germany", "japan"]),
        (["Beta", "Gamma"], ["japan"]),
        ([], []),
        ([" "], []),
    ]
    referees = [
        RefereeFactory(tournament=tournament, organizations=orgs, regions=regions)
        for orgs, regions in specs
    ]
    teams = [
        TeamFactory(league=league, organizations=orgs, regions=regions)
        for orgs, regions in [*specs, (["Gamma"], ["germany"])]
    ]
    rules = ConflictRules(team=False)

    found = conflict_map([r.pk for r in referees], [t.pk for t in teams], rules)

    expected = {}
    for ref in referees:
        for team in teams:
            kinds = affiliation_kinds(
                ref.organizations, ref.regions, team.organizations, team.regions, rules
            )
            if kinds:
                expected.setdefault(ref.pk, {})[team.pk] = kinds
    assert found == expected
    assert len(found) >= 3


def test_v1_23_only_teams_this_page_chose_count_as_chosen_earlier(host_client, advanceable):
    from core.tests.factories import StageEntryFactory
    from soccer.tests.test_advance_wizard import _team, _teams_step, _url

    target = advanceable(n=6, size=4)
    StageEntryFactory(stage=target, team=_team(target, "Team5"), seed=1)  # entered by hand
    url = _url(target, "soccer:advance_preview")

    assert b"advance-resumed" not in host_client.get(url).content

    _teams_step(host_client, target, "Team1", "Team2", "Team3", "Team4")

    assert b"advance-resumed" in host_client.get(url).content


def test_v1_24_plan_the_referees_needs_the_referee_right(host_client, advanceable, monkeypatch):
    from core.roles import Cap
    from core.scopes import StaffSnapshot
    from soccer.tests.test_advance_wizard import _url, _walk

    target = advanceable(n=6, size=4)
    assert _walk(host_client, target).status_code == 302
    url = _url(target, "soccer:advance_placement")

    assert b"Plan the referees" in host_client.get(url).content

    original = StaffSnapshot.caps
    monkeypatch.setattr(
        StaffSnapshot,
        "caps",
        lambda self, *a, **k: original(self, *a, **k) - {Cap.REFEREES_MANAGE},
    )
    page = host_client.get(url)
    assert page.status_code == 200 and b"Plan the referees" not in page.content


def test_v1_25_the_teams_table_opts_out_of_ticked_first_ordering(host_client, advanceable):
    from soccer.tests.test_advance_wizard import _url

    target = advanceable(n=6, size=4)

    html = host_client.get(_url(target, "soccer:advance_preview")).content.decode()

    assert "data-picklist" in html and "data-select-list" not in html


def test_v1_27_a_refused_reset_does_not_leave_the_implied_source_link(host_client, advanceable):
    target = advanceable(n=4, size=4, complete=False)  # the source still has matches to play
    with unlogged_writes("test data: a stage whose source is only implied by its position"):
        SoccerStageConfig.objects.filter(stage=target).update(seed_source_stage=None)
    url = reverse(
        "tournament:entry_populate_from_source",
        kwargs={
            "slug": target.league.tournament.slug,
            "abbrev": target.league.abbrev,
            "pk": target.pk,
        },
    )

    response = host_client.post(url)

    assert response.status_code == 302
    assert not target.entries.exists()
    assert SoccerStageConfig.objects.get(stage=target).seed_source_stage_id is None


def test_v1_28_step_bar_marks_the_span_and_next_posts_no_ignored_value(host_client, advanceable):
    from soccer.tests.test_advance_wizard import _url

    target = advanceable(n=6, size=4)

    html = host_client.get(_url(target, "soccer:advance_preview")).content.decode()

    assert re.search(r'<span class="pill ok" aria-current="step">1\. Teams', html)
    assert "<li" in html and not re.search(r"<li[^>]*aria-current", html)
    assert 'name="confirm"' not in html
    assert "✓" not in html  # nothing was chosen yet, so no step is ticked
