import datetime as dt
import re
from functools import partial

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
from soccer.schedule.autoplace import autoplace_stage
from soccer.services.advance import advance_state
from soccer.tests.factories import (
    FieldAvailabilityFactory,
    MatchFactory,
    PersonAvailabilityFactory,
    RefereeFactory,
    RefereeLeagueEligibilityFactory,
)
from soccer.views.seeding import _serialize_cut_snapshot
from tests.facets import run_facets

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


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


def facet_the_preview_cta_selection_and_withdrawals_of_one_source(
    host_client, advanceable, league, client_for, public_tournament, django_assert_max_num_queries
):
    """One source of 8 teams into a knockout of 4, read by the preview, the league page and the
    refusals (none writes anything), then advanced with one team withdrawn."""
    TeamFactory(league=league, name="Guest")
    target = advanceable(n=8, size=4)
    url = _url(target, "soccer:advance_preview")
    host_client.get(url)
    with django_assert_max_num_queries(
        49
    ):  # + the running-tournaments banner, the sidebar's application link and enquiry count
        assert host_client.get(url).status_code == 200
    html = _preview(host_client, target)
    for i in range(1, 9):
        assert f"Team{i}" in html
    assert 'data-qualifies="true"' in html and 'data-qualifies="false"' in html
    assert 'data-cut="true"' in html and 'id="advance-form"' in html
    assert 'name="confirmed_cut_token"' not in html and 'name="advance"' in html
    assert html.count("checked") == 4  # the qualifiers are pre-ticked, nothing else

    league_page = reverse(
        "tournament:league_detail", kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev}
    )
    html = host_client.get(league_page).content.decode()
    assert "advance/preview/" in html and "Advance to" in html
    other = client_for("referee").get(league_page).content.decode()
    assert "advance/preview/" not in other  # hidden from non-hosts

    # A selection the target cannot take is refused before anything is written.
    for names, message in [
        (["Team1"], "Pick at least 2 teams"),
        (["Team1", "Team2", "Team3", "Team4", "Team5"], "the knockout takes 4"),
    ]:
        report = _report(host_client, _pick(host_client, target, *names))
        assert message in report, names
        assert not target.entries.exists() and not Match.objects.filter(stage=target).exists()
    stranger = TeamFactory(league=LeagueFactory(tournament=league.tournament, abbrev="ZZ"))
    resp = _advance(
        host_client, target, selection="1", advance=[stranger.pk, _team(target, "Team1").pk]
    )
    assert "are not in" in _report(host_client, resp)
    assert not target.entries.exists()

    # A withdrawn qualifier is not ticked and the note says so; the form never blocks.
    _withdraw(target, "Team2")
    html = _preview(host_client, target)
    assert _ticked(html) == ["Team1", "Team3", "Team4"]
    assert "4 qualify, 1 withdrawn (Team2): pick a replacement or continue with 3." in html
    assert "withdrawn from" in html and 'id="advance-form"' in html
    # A plain post skips the withdrawn qualifier and continues with fewer.
    _report(host_client, _advance(host_client, target))
    assert _seeded(target) == ["Team1", "Team3", "Team4"]
    assert Match.objects.filter(stage=target).exists()


def facet_every_target_type_pre_ticks_the_qualifiers_and_follows_the_host(
    host_client, advanceable, league, target_type, config, pre_ticked, withdrawn_leaves_ok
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
    _report(host_client, _pick(host_client, target, *names))
    assert "Team2" not in _seeded(target) and replacement in _seeded(target)
    assert len(_seeded(target)) == len(names)
    assert Match.objects.filter(stage=target).exists()
    # The commit records the host's selection in the audit entries.
    recorded = (
        LogEntry.objects.filter(
            content_type=ContentType.objects.get_for_model(StageEntry),
            action=LogEntry.Action.CREATE,
            additional_data__advance_selection__isnull=False,
        )
        .first()
        .additional_data["advance_selection"]
    )
    assert set(recorded["selected"]) == set(names)
    assert recorded["outside_source"] == (["Guest"] if replacement == "Guest" else [])
    assert recorded["not_pre_ticked"] == [replacement]
    assert recorded["withdrawn_picked"] == []


def facet_a_tie_at_the_cut_warns_and_only_a_valid_token_advances(host_client, advanceable):
    target = advanceable(size=2, draws=True)
    assert advance_state(target).tie_at_cut
    html = _preview(host_client, target)
    assert "decided by start number" in html and 'name="confirmed_cut_token"' in html
    for data in ({}, {"confirmed_cut_token": "not-a-valid-signed-token"}):
        resp = _advance(host_client, target, **data)
        assert resp.url == _url(target, "soccer:advance_preview")
        assert not target.entries.exists()
    token = _serialize_cut_snapshot(advance_state(target).cut_snapshot)
    _report(host_client, _advance(host_client, target, confirmed_cut_token=token))
    assert target.entries.count() == 2


def facet_an_incomplete_source_links_its_progress_and_hides_the_form(
    host_client, advanceable, league
):
    target = advanceable(complete=False)
    html = _preview(host_client, target)
    assert "Source stage has 6 matches outstanding." in html
    source = target.soccer_config.seed_source_stage
    assert _url(source, "soccer:stage_progress") in html
    assert 'id="advance-form"' not in html
    league_page = reverse(
        "tournament:league_detail", kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev}
    )
    html = host_client.get(league_page).content.decode()
    assert "6 outstanding" in html and "progress/" in html


def facet_an_under_supply_still_offers_the_form_and_seeds_the_pre_ticked_teams(
    host_client, advanceable, league
):
    target = advanceable(n=4, size=8)
    html = _preview(host_client, target)
    assert 'id="advance-form"' in html and "Under-supply" not in html
    assert 'id="advance-note"' in html and "8 places" in html
    assert html.count("checked") == 4
    league_page = reverse(
        "tournament:league_detail", kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev}
    )
    html = host_client.get(league_page).content.decode()
    assert "advance/preview/" in html and "Advance unavailable" not in html
    report = _report(host_client, _advance(host_client, target))
    assert "4 entries seeded." in report
    assert _seeded(target) == ["Team1", "Team2", "Team3", "Team4"]


def facet_a_target_with_matches_stops_at_seed_and_the_league_page_says_unavailable(
    host_client, advanceable, league
):
    target = advanceable()
    MatchFactory(stage=target, sequence=1, code="SOC#2:F")
    league_page = reverse(
        "tournament:league_detail", kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev}
    )
    assert "Advance unavailable" in host_client.get(league_page).content.decode()
    assert "<strong>seed</strong>" in _report(host_client, _advance(host_client, target))
    assert not target.entries.exists()


def facet_a_generator_failure_keeps_the_seeded_entries_and_a_later_advance_reports(
    host_client, advanceable, league
):
    def boom(stage, *, actor=None, fingerprint=None, edits=None, confirmed_kinds=None):
        raise FixtureGenerationError("synthetic generator failure")

    target = advanceable()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("soccer.views.advance.generate_fixtures", boom)
        report = _report(host_client, _advance(host_client, target))
    assert "<strong>generate</strong>" in report
    assert ">synthetic generator failure<" in report  # not the error's list form
    assert target.entries.count() == 4
    assert not Match.objects.filter(stage=target).exists()

    # "Teams come from" names the source; a stage in between does not stop it.
    target.order = 3
    target.save(update_fields=["order"])
    StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN, order=2)
    resp = _advance(host_client, target)
    report = _report(host_client, resp)
    assert "direct-next" not in report and target.entries.count() == 4
    assert Match.objects.filter(stage=target).count() == 3
    assert "4 entries seeded." in report and "3 matches generated." in report
    assert "Schedule these matches" in report and "Open fixtures" in report
    assert "#1</span> Team1" in report and "Team1 vs Team4" in report
    assert "Winner SF1 vs Winner SF2" in report and "Winner of" not in report
    # Advancing places nothing: no times, no fields. The report is shown once.
    assert not Match.objects.filter(stage=target, scheduled_start__isnull=False).exists()
    assert not Match.objects.filter(stage=target, field__isnull=False).exists()
    assert "No report yet." in host_client.get(resp.url).content.decode()


def facet_an_unconfigured_target_is_unavailable(host_client, league):
    StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN, order=1)
    StageFactory(league=league, stage_type=STAGE_TYPE_SINGLE_ELIM, order=2)
    league_page = reverse(
        "tournament:league_detail", kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev}
    )
    html = host_client.get(league_page).content.decode()
    assert "advance/preview/" not in html and "Advance unavailable" in html


def _plan(host_client, advanceable, tournament):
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


def facet_advance_fills_the_planned_rows_keeps_their_times_and_confirms_a_team_overlap(
    host_client, advanceable, tournament, league
):
    """#378: the knockout exists as pairing-pending rows before its teams are known."""
    target = _plan(host_client, advanceable, tournament)
    rows = list(Match.objects.filter(stage=target).order_by("sequence"))
    assert len(rows) == 3
    assert all(m.is_pairing_pending and m.status_label == "Not scheduled" for m in rows)
    assert [(m.home_placeholder, m.away_placeholder) for m in rows[:2]] == [
        ("Seed 1", "Seed 4"),
        ("Seed 2", "Seed 3"),
    ]
    assert rows[2].home_placeholder.startswith("Winner of ")
    assert not target.entries.exists()
    assert advance_state(target).is_eligible  # planned rows do not block advancing

    ref = RefereeFactory(tournament=tournament)
    RefereeLeagueEligibilityFactory(referee=ref, league=league)
    day_start = timezone.make_aware(dt.datetime.combine(tournament.start_date, dt.time(9, 0)))
    PersonAvailabilityFactory(
        referee=ref,
        starts_at=day_start - dt.timedelta(hours=1),
        ends_at=day_start + dt.timedelta(hours=8),
    )
    autoplace_stage(target)
    before = {m.code: (m.pk, m.scheduled_start, m.field_id) for m in target.matches.all()}
    assert all(start is not None for _pk, start, _f in before.values())

    # The team of seed 1 also plays elsewhere when the first planned row starts: a red check.
    planned = target.matches.order_by("sequence").first()
    team = target.soccer_config.seed_source_stage.entries.order_by("seed").first().team
    other = StageFactory(league=league, order=target.order + 1)
    MatchFactory(
        stage=other,
        home_team=team,
        scheduled_start=planned.scheduled_start,
        field=FieldFactory(tournament=tournament),
    )
    template = tournament.schedule_template
    template.rest_threshold_minutes = 0
    template.save()

    refused = _advance(host_client, target)
    assert refused.status_code == 200 and b'name="confirm_red"' in refused.content
    planned.refresh_from_db()
    assert planned.home_team_id is None
    amber = _advance(host_client, target, confirm_blocked="1", confirm_kinds=["team_overlap"])
    assert amber.status_code == 200
    accepted = _advance(host_client, target, confirm_red="1", confirm_kinds=["team_overlap"])
    assert accepted.status_code == 302
    after = {m.code: (m.pk, m.scheduled_start, m.field_id) for m in target.matches.all()}
    assert after == before
    semi = Match.objects.get(stage=target, code__endswith="SF1")
    assert semi.home_team.name == "Team1" and semi.away_team.name == "Team4"
    assert not semi.is_pairing_pending
    assert Match.objects.get(stage=target, code__endswith=":F").is_pairing_pending
    assert LogEntry.objects.filter(
        content_type__model="match",
        object_pk=str(planned.pk),
        changes__has_key="confirmed_team_overlap",
    ).exists()


def facet_a_short_supply_fills_what_it_can_of_the_planned_rows(host_client, advanceable):
    target = advanceable(n=3, size=4)
    host_client.post(_url(target, "tournament:stage_plan_fixtures_confirm"))
    planned = {m.pk for m in target.matches.all()}
    assert len(planned) == 3

    _advance(host_client, target)

    assert _seeded(target) == ["Team1", "Team2", "Team3"]
    assert target.matches.count() == 2 and {m.pk for m in target.matches.all()} <= planned
    assert not target.matches.filter(home_placeholder__startswith="Seed ").exists()


@pytest.mark.sweep
def test_the_advance_stage_preview_and_confirm_part_1(
    client,
    host,
    host_client,
    advanceable,
    league,
    client_for,
    public_tournament,
    django_assert_max_num_queries,
    tournament,
):
    """The one-click Advance (preview, selection, withdrawals, ties, planned rows): one world, each facet rolled back (run_facets), so the fixtures are paid for once. (Part 1 of 3.)"""
    run_facets(
        locals(),
        facet_the_preview_cta_selection_and_withdrawals_of_one_source,
        facet_a_target_with_matches_stops_at_seed_and_the_league_page_says_unavailable,
        facet_an_unconfigured_target_is_unavailable,
    )


def test_the_advance_stage_preview_and_confirm_part_2(
    client,
    host,
    host_client,
    advanceable,
    league,
    client_for,
    public_tournament,
    django_assert_max_num_queries,
    tournament,
):
    """The one-click Advance (preview, selection, withdrawals, ties, planned rows): one world, each facet rolled back (run_facets), so the fixtures are paid for once. (Part 2 of 3.)"""
    run_facets(
        locals(),
        facet_an_under_supply_still_offers_the_form_and_seeds_the_pre_ticked_teams,
        facet_a_generator_failure_keeps_the_seeded_entries_and_a_later_advance_reports,
        facet_advance_fills_the_planned_rows_keeps_their_times_and_confirms_a_team_overlap,
        facet_a_short_supply_fills_what_it_can_of_the_planned_rows,
    )


def test_the_advance_stage_preview_and_confirm_part_3(
    client,
    host,
    host_client,
    advanceable,
    league,
    client_for,
    public_tournament,
    django_assert_max_num_queries,
    tournament,
):
    """The one-click Advance (preview, selection, withdrawals, ties, planned rows): one world, each facet rolled back (run_facets), so the fixtures are paid for once. (Part 3 of 3.)"""
    run_facets(
        locals(),
        partial(
            facet_every_target_type_pre_ticks_the_qualifiers_and_follows_the_host,
            target_type=STAGE_TYPE_SWISS,
            config={"swiss_rounds": 2},
            pre_ticked=6,
            withdrawn_leaves_ok=True,
        ),
        partial(
            facet_every_target_type_pre_ticks_the_qualifiers_and_follows_the_host,
            target_type=STAGE_TYPE_SINGLE_ELIM,
            config={"knockout_format": "final_third"},
            pre_ticked=4,
            withdrawn_leaves_ok=False,
        ),
        facet_a_tie_at_the_cut_warns_and_only_a_valid_token_advances,
        facet_an_incomplete_source_links_its_progress_and_hides_the_form,
    )
