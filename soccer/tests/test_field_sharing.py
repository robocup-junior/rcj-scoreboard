"""Sharing a field between leagues from the Fields & rooms panel (#377)."""

import datetime

import pytest
from auditlog.models import LogEntry
from django.urls import reverse

from core.forms.field import FieldForm
from core.models import Field, Tournament
from core.tests.factories import FieldFactory, LeagueFactory, StageFactory
from soccer.models import Match
from soccer.schedule import autoplace as scheduling
from soccer.tests.calendar_moves_helpers import Group, run_variants
from soccer.tests.factories import FieldAvailabilityFactory
from soccer.tests.scheduling_helpers import at, eligible_referee, pending_match, scheduled_match
from tests.audit_guard import unlogged_writes
from tests.helpers import assert_access

pytestmark = pytest.mark.django_db


def _page(tournament):
    return reverse("tournament:locations", kwargs={"slug": tournament.slug})


def _data(field, *leagues, name=None, **extra):
    return {
        "action": "save",
        "pk": field.pk,
        "name": name or field.name,
        "short_name": field.short_name,
        "table_type": field.table_type,
        "leagues": [lg.pk for lg in leagues],
        **extra,
    }


def _save(client, field, *leagues, **extra):
    return client.post(_page(field.tournament), _data(field, *leagues, **extra))


def _error(response) -> str:
    return response.context["panel_data"]["panel"]["error"]


def vis(tournament):
    return LeagueFactory(tournament=tournament, abbrev="VIS", name="Vision")


def _played(match):
    # The result fields don't matter here: only the status decides whether a match blocks.
    with unlogged_writes("test data: a played match"):
        Match.objects.filter(pk=match.pk).update(status=Match.Status.COMPLETED)
    return match


def _shared_table(league, *leagues, name="Table 1"):
    field = FieldFactory(tournament=league.tournament, name=name)
    field.leagues.set([league, *leagues])
    FieldAvailabilityFactory(field=field, starts_at=datetime.time(9), ends_at=datetime.time(12))
    return field


def _a_field_shared_from_the_panel_serves_both_leagues(host_client, tournament, league, vis):
    sir = LeagueFactory(tournament=tournament, abbrev="SIR")  # not ticked: must not use the field
    table = FieldFactory(tournament=tournament, name="Table 1")
    table.leagues.set([league])
    assert _save(host_client, table, league, vis).status_code == 302
    assert set(table.leagues.all()) == {league, vis}
    FieldAvailabilityFactory(field=table, starts_at=datetime.time(9), ends_at=datetime.time(12))
    assert list(Field.usable_by(league)) == [table] == list(Field.usable_by(vis))
    assert not Field.usable_by(sir).exists()

    # Auto-place puts each league's match on it, back to back.
    matches = []
    for lg in (league, vis):
        stage = StageFactory(league=lg, stage_type="round_robin")
        eligible_referee(lg)
        matches.append(pending_match(stage))
        assert scheduling.autoplace_stage(stage).placed_count == 1
    for match in matches:
        match.refresh_from_db()
        assert match.field == table
    assert matches[0].scheduled_start != matches[1].scheduled_start


def _no_league_picked_stores_an_empty_set(host_client, tournament, league, vis):
    table = _shared_table(league)
    assert _save(host_client, table).status_code == 302
    assert not table.leagues.exists()
    assert set(Field.usable_by(league)) == {table} == set(Field.usable_by(vis))


def _removing_a_league_with_unplayed_matches_is_refused(host_client, tournament, league, vis):
    table = _shared_table(league, vis)
    stage = StageFactory(league=vis)
    first = scheduled_match(stage, field=table, start=at(tournament, 9))
    second = scheduled_match(stage, field=table, start=at(tournament, 10))
    played = _played(scheduled_match(stage, field=table, start=at(tournament, 11)))

    response = _save(host_client, table, league)

    assert response.status_code == 400
    error = _error(response)
    assert error.startswith("VIS still has 2 unplayed matches on this field: ")
    assert first.code in error and second.code in error
    assert played.code not in error
    assert "keep VIS ticked" in error
    assert set(table.leagues.all()) == {league, vis}


def _the_refusal_lists_ten_matches_then_counts_the_rest(host_client, tournament, league, vis):
    table = _shared_table(league, vis)
    stage = StageFactory(league=vis)
    for hour in range(11):
        scheduled_match(
            stage,
            field=table,
            start=at(tournament, 8 + hour // 2) + datetime.timedelta(minutes=30 * (hour % 2)),
        )

    error = _error(_save(host_client, table, league))

    assert error.startswith("VIS still has 11 unplayed matches on this field: ")
    assert "and 1 more" in error


def _the_refusal_names_a_match_without_a_kickoff(host_client, tournament, league, vis):
    table = _shared_table(league, vis)
    match = pending_match(StageFactory(league=vis), field=table)

    assert f"{match.code} (no kickoff yet)" in _error(_save(host_client, table, league))


def _a_bye_does_not_block_removing_a_league(host_client, tournament, league, vis):
    table = _shared_table(league, vis)
    scheduled_match(StageFactory(league=vis), field=table, is_bye=True, away_team=None)

    assert _save(host_client, table, league).status_code == 302
    assert set(table.leagues.all()) == {league}


def _the_refusal_survives_a_corrupt_stored_timezone(tournament, league, vis, stored):
    """The match labels use the UTC fallback of ``tournament_tz``, not a 500."""
    table = _shared_table(league, vis)
    blocking = scheduled_match(StageFactory(league=vis), field=table, start=at(tournament, 9))
    with unlogged_writes("test data: a corrupt stored timezone"):
        Tournament.objects.filter(pk=tournament.pk).update(timezone=stored)
    table = Field.objects.get(pk=table.pk)

    form = FieldForm(
        {
            "name": table.name,
            "short_name": table.short_name,
            "scope": "listed",
            "leagues": [league.pk],
        },
        instance=table,
        tournament=table.tournament,
    )

    assert not form.is_valid()
    assert f"{blocking.code} (" in form.errors["leagues"][0]
    assert set(table.leagues.all()) == {league, vis}


def _narrowing_an_any_league_field_checks_every_league_it_drops(
    host_client, tournament, league, vis
):
    table = FieldFactory(tournament=tournament, name="Table 1")
    match = scheduled_match(StageFactory(league=vis), field=table)
    response = _save(host_client, table, league)
    assert response.status_code == 400
    assert match.code in _error(response)
    assert not table.leagues.exists()


def _removing_a_league_whose_matches_are_played_or_elsewhere_is_allowed(
    host_client, tournament, league, vis
):
    table = _shared_table(league, vis)
    other = FieldFactory(tournament=tournament, name="Table 2")
    stage = StageFactory(league=vis)
    _played(scheduled_match(stage, field=table))
    scheduled_match(stage, field=other)
    scheduled_match(StageFactory(league=league), field=table)  # IR stays ticked
    assert _save(host_client, table, league).status_code == 302
    assert list(table.leagues.all()) == [league]


def _league_changes_are_audit_logged_and_shown_in_activity(host_client, tournament, league, vis):
    table = _shared_table(league)
    LogEntry.objects.all().delete()

    assert _save(host_client, table, league, vis).status_code == 302
    assert _save(host_client, table).status_code == 302

    changes = [
        e.changes_dict["leagues"]
        for e in LogEntry.objects.get_for_object(table).order_by("pk")
        if "leagues" in e.changes_dict
    ]
    assert changes[0] == {"type": "m2m", "operation": "add", "objects": [str(vis)]}
    assert changes[-1]["operation"] == "delete"
    assert set(changes[-1]["objects"]) == {str(league), str(vis)}
    entry = LogEntry.objects.get_for_object(table).latest("pk")
    assert entry.actor is not None
    html = host_client.get(reverse("tournament:activity", kwargs={"slug": tournament.slug}))
    assert f"added {vis}" in html.content.decode()
    assert f"removed {league}" in html.content.decode()


def _only_field_managers_may_share_a_field(client_for, tournament, league, vis):
    table = _shared_table(league)
    url = _page(tournament)
    # Readers of the schedule reach the page, but their save is refused with a message.
    assert_access(
        client_for,
        url,
        method="post",
        data=_data(table, league, vis),
        anon="login",
        viewer=404,
        scorer=302,
    )
    assert list(table.leagues.all()) == [league]
    assert client_for("region_admin").post(url, _data(table, league, vis)).status_code == 302
    assert set(table.leagues.all()) == {league, vis}


def _an_archive_that_lands_after_dispatch_still_refuses_the_edit(
    host_client, tournament, league, vis, monkeypatch
):
    """The edit re-reads ``is_archived`` on the tournament row it locks (#213)."""
    table = _shared_table(league, vis)
    # Dispatch's check saw a live tournament; the archive commits before the edit locks.
    monkeypatch.setattr("core.mixins.archive_lock", lambda *args, **kwargs: None)
    tournament.is_archived = True
    tournament.save()

    response = _save(host_client, table, league, name="Moved 1")

    assert response.status_code == 423
    table.refresh_from_db()
    assert table.name == "Table 1"
    assert set(table.leagues.all()) == {league, vis}


def _a_soccer_field_takes_soccer_leagues_only(host_client, tournament, league, vis):
    rescue = LeagueFactory(tournament=tournament, abbrev="RSC", league_type="rescue")
    table = _shared_table(league)
    response = _save(host_client, table, league, rescue)
    assert response.status_code == 400
    assert "valid choice" in _error(response)
    assert list(table.leagues.all()) == [league]
    assert _save(host_client, table, league, vis).status_code == 302


def _removing_a_league_with_unplayed_runs_is_refused(host_client, tournament):
    """A rescue field keeps the league of its pending runs, as a soccer table keeps the league
    of its unplayed matches: the run mover would refuse those runs on it afterwards."""
    from rescue.models import RescueRun
    from rescue.tests.factories import RescueFieldFactory, RescueRunFactory
    from rescue.tests.views_helpers import _rescue_league, _run_stage

    stage = _run_stage(tournament)
    maze = _rescue_league(tournament, abbrev="RM", name="Rescue Maze")
    line = RescueFieldFactory(tournament=tournament, name="Line 1")
    line.leagues.set([stage.league, maze])
    run = RescueRunFactory(stage=stage, field=line, start_time=at(tournament, 10))
    done = RescueRunFactory(stage=stage, field=line, start_time=at(tournament, 9))
    with unlogged_writes("test data: a played run"):
        RescueRun.objects.filter(pk=done.pk).update(status=RescueRun.Status.SIGNED)

    response = _save(host_client, line, maze)

    assert response.status_code == 400
    assert _error(response).startswith(f"{stage.league.abbrev} still has 1 unplayed run")
    assert set(line.leagues.all()) == {stage.league, maze}
    elsewhere = RescueFieldFactory(tournament=tournament)
    with unlogged_writes("test data: the run moved away"):
        RescueRun.objects.filter(pk=run.pk).update(field=elsewhere)
    assert _save(host_client, line, maze).status_code == 302


def test_field_sharing(host_client, tournament, league, client_for, monkeypatch, host):
    """One world, each case a variant rolled back afterwards: building the world per test costs more than
    most cases spend checking."""
    run_variants(
        [
            _removing_a_league_with_unplayed_runs_is_refused,
            Group(
                "vis",
                [
                    _a_field_shared_from_the_panel_serves_both_leagues,
                    _no_league_picked_stores_an_empty_set,
                    _removing_a_league_with_unplayed_matches_is_refused,
                    _the_refusal_lists_ten_matches_then_counts_the_rest,
                    _the_refusal_names_a_match_without_a_kickoff,
                    _a_bye_does_not_block_removing_a_league,
                    (
                        _the_refusal_survives_a_corrupt_stored_timezone,
                        {"stored": "Not/A/Real_Zone"},
                    ),
                    (_the_refusal_survives_a_corrupt_stored_timezone, {"stored": ""}),
                    _narrowing_an_any_league_field_checks_every_league_it_drops,
                    _removing_a_league_whose_matches_are_played_or_elsewhere_is_allowed,
                    _league_changes_are_audit_logged_and_shown_in_activity,
                    _only_field_managers_may_share_a_field,
                    _an_archive_that_lands_after_dispatch_still_refuses_the_edit,
                    _a_soccer_field_takes_soccer_leagues_only,
                ],
            ),
        ],
        host_client=host_client,
        host=host,
        tournament=tournament,
        league=league,
        client_for=client_for,
        monkeypatch=monkeypatch,
        lazy={"vis": vis},
    )
