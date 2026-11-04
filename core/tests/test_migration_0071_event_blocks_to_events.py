"""0070-0072: the old event blocks and team events become one kind of calendar event."""

import datetime
import zoneinfo

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

BEFORE = [("core", "0045_eventblock_leagues")]
AFTER = [("core", "0072_delete_eventblock")]

pytestmark = pytest.mark.django_db(transaction=True)

T = datetime.time
DAY = datetime.date(2026, 7, 10)  # summer: Berlin is UTC+2
BERLIN = zoneinfo.ZoneInfo("Europe/Berlin")


def _migrate(targets):
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()
    executor.migrate(targets)
    return executor.loader.project_state(targets).apps


@pytest.fixture
def old_apps():
    apps = _migrate(BEFORE)
    yield apps
    executor = MigrationExecutor(connection)
    if AFTER[0] not in executor.loader.applied_migrations:
        for model in ("EventBlock", "TeamEvent", "Team", "League", "Tournament"):
            apps.get_model("core", model).objects.all().delete()
    _migrate(executor.loader.graph.leaf_nodes())


def _world(apps):
    Tournament = apps.get_model("core", "Tournament")
    League = apps.get_model("core", "League")
    Team = apps.get_model("core", "Team")
    tournament = Tournament.objects.create(
        name="T",
        slug="t-evt",
        region="germany",
        start_date=DAY,
        end_date=DAY,
        timezone="Europe/Berlin",
    )
    soccer = League.objects.create(tournament=tournament, name="Soccer", abbrev="SOC", order=1)
    rescue = League.objects.create(
        tournament=tournament, name="Rescue", abbrev="RES", order=2, league_type="rescue"
    )
    team = Team.objects.create(league=soccer, name="Alpha")
    return tournament, soccer, rescue, team


def _event(apps, tournament, **kwargs):
    start = datetime.datetime.combine(DAY, T(10), tzinfo=BERLIN)
    return apps.get_model("core", "TeamEvent").objects.create(
        tournament=tournament,
        name=kwargs.pop("name", "Interview"),
        starts_at=start,
        ends_at=start + datetime.timedelta(minutes=15),
        **kwargs,
    )


def test_blocks_become_events_with_their_scope_and_times(old_apps):
    tournament, soccer, rescue, _team = _world(old_apps)
    EventBlock = old_apps.get_model("core", "EventBlock")
    everyone = EventBlock.objects.create(
        tournament=tournament,
        name="Photo",
        date=DAY,
        starts_at=T(11),
        ends_at=T(11, 15),
        kind="blocked",
        grid_after="custom",
        custom_start=T(11, 30),
    )
    lunch = EventBlock.objects.create(
        tournament=tournament,
        name="Lunch",
        date=DAY,
        starts_at=T(12),
        ends_at=T(13),
        kind="lunch",
        public=False,
    )
    lunch.leagues.set([soccer, rescue])
    note = EventBlock.objects.create(
        tournament=tournament,
        name="Awards",
        date=DAY,
        starts_at=T(15),
        ends_at=T(16),
        kind="info",
        public=True,
    )
    note.leagues.set([rescue])
    EventBlock.objects.create(
        tournament=tournament,
        name="Avoid",
        date=DAY,
        starts_at=T(9),
        ends_at=T(9, 30),
        kind="soft",
        public=True,
    )

    new_apps = _migrate(AFTER)

    TeamEvent = new_apps.get_model("core", "TeamEvent")
    assert TeamEvent.objects.count() == 4
    by_name = {e.name: e for e in TeamEvent.objects.prefetch_related("leagues")}
    photo = by_name["Photo"]
    # The wall-clock times are now aware: 11:00 in Berlin is 09:00 UTC in July.
    assert photo.starts_at == datetime.datetime(2026, 7, 10, 9, 0, tzinfo=datetime.UTC)
    assert photo.ends_at == datetime.datetime(2026, 7, 10, 9, 15, tzinfo=datetime.UTC)
    assert (photo.kind, photo.grid_after) == ("blocked", "custom")
    assert photo.custom_start == datetime.datetime(2026, 7, 10, 9, 30, tzinfo=datetime.UTC)
    assert photo.disciplines == "" and list(photo.leagues.all()) == []  # the whole competition
    assert photo.external_ref == {"event_block_id": everyone.pk}
    assert photo.visibility == "public" and not photo.info_only
    assert {lg.abbrev for lg in by_name["Lunch"].leagues.all()} == {"SOC", "RES"}
    assert by_name["Lunch"].visibility == "draft" and by_name["Lunch"].kind == "lunch"
    awards = by_name["Awards"]
    assert awards.info_only and awards.visibility == "public"
    assert [lg.abbrev for lg in awards.leagues.all()] == ["RES"]
    assert by_name["Avoid"].kind == "soft" and by_name["Avoid"].visibility == "draft"
    with pytest.raises(LookupError):
        new_apps.get_model("core", "EventBlock")


def test_team_events_keep_their_scope_and_an_event_for_nobody_stays_without_effect(old_apps):
    tournament, soccer, _rescue, team = _world(old_apps)
    league_event = _event(old_apps, tournament, name="Ceremony", kind="award", visibility="teams")
    league_event.leagues.set([soccer])
    team_event = _event(old_apps, tournament, name="Jury", place="Room 1")
    team_event.teams.set([team])
    nobody = _event(old_apps, tournament, name="Nobody yet")

    new_apps = _migrate(AFTER)

    TeamEvent = new_apps.get_model("core", "TeamEvent")
    by_name = {e.name: e for e in TeamEvent.objects.prefetch_related("leagues", "teams")}
    assert [lg.pk for lg in by_name["Ceremony"].leagues.all()] == [soccer.pk]
    assert by_name["Ceremony"].visibility == "teams" and not by_name["Ceremony"].info_only
    assert [t.pk for t in by_name["Jury"].teams.all()] == [team.pk]
    assert by_name["Jury"].place == "Room 1" and by_name["Jury"].disciplines == ""
    # With nothing selected the scope is now the whole competition: the old "for nobody"
    # event must not start warning everyone.
    assert by_name["Nobody yet"].info_only
    assert not by_name["Jury"].info_only
    assert nobody.pk == by_name["Nobody yet"].pk


def test_the_data_migration_runs_back(old_apps):
    tournament, soccer, _rescue, _team = _world(old_apps)
    old_apps.get_model("core", "EventBlock").objects.create(
        tournament=tournament,
        name="Photo",
        date=DAY,
        starts_at=T(11),
        ends_at=T(11, 15),
        kind="blocked",
        grid_after="keep",
    )
    new_apps = _migrate(AFTER)
    TeamEvent = new_apps.get_model("core", "TeamEvent")
    TeamEvent.objects.create(
        tournament_id=tournament.pk,
        name="Soccer photo",
        kind="lunch",
        disciplines="soccer",
        starts_at=datetime.datetime(2026, 7, 10, 10, 0, tzinfo=datetime.UTC),
        ends_at=datetime.datetime(2026, 7, 10, 11, 0, tzinfo=datetime.UTC),
    )
    back = _migrate(BEFORE)
    EventBlock = back.get_model("core", "EventBlock")
    rows = {b.name: b for b in EventBlock.objects.all()}
    assert set(rows) == {"Photo", "Soccer photo"}
    assert (rows["Photo"].date, rows["Photo"].starts_at) == (DAY, T(11))
    assert rows["Soccer photo"].starts_at == T(12)  # 10:00 UTC is 12:00 in Berlin
    assert [lg.pk for lg in rows["Soccer photo"].leagues.all()] == [soccer.pk]
