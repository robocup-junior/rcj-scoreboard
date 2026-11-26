"""The migrations that made one location list (#553): core 0075/0076 (groups), rescue 0019
(rescue fields become locations) and core 0077 (places become locations) run in that order."""

import datetime

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

DAY = datetime.date(2030, 3, 14)
START = datetime.datetime(2030, 3, 14, 10, tzinfo=datetime.UTC)


def _migrate(targets):
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()
    executor.migrate(targets)
    return executor.loader.project_state(targets).apps


@pytest.fixture
def at_leaf():
    yield
    executor = MigrationExecutor(connection)
    _migrate(executor.loader.graph.leaf_nodes())


def _tournament(apps, slug):
    return apps.get_model("core", "Tournament").objects.create(
        name="T", slug=slug, region="germany", start_date=DAY, end_date=DAY
    )


def _league(apps, tournament, abbrev, league_type):
    League = apps.get_model("core", "League")
    order = League.objects.filter(tournament=tournament).count() + 1
    return League.objects.create(
        tournament=tournament, name=abbrev, abbrev=abbrev, order=order, league_type=league_type
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("at_leaf")
def test_fields_get_the_group_of_their_leagues_and_keep_only_those_links():
    old = _migrate([("core", "0074_system_mail_template_drop_surveys")])
    Field = old.get_model("core", "Field")
    tournament = _tournament(old, "t-groups")
    soc, res, ons = (
        _league(old, tournament, a, k)
        for a, k in (("SOC", "soccer"), ("RES", "rescue"), ("ONS", "onstage"))
    )
    rows = {}
    for name, leagues in {
        "Pitch": [soc],
        "Line": [res],
        "Stage": [ons],
        "Mixed": [soc, res],
        "Rescue and stage": [res, ons],
        "Anyone": [],
    }.items():
        rows[name] = Field.objects.create(tournament=tournament, name=name, short_name=name[:20])
        rows[name].leagues.set(leagues)

    new = _migrate([("core", "0076_field_leagues_in_group")])

    after = {
        f.name: (f.group, sorted(lg.abbrev for lg in f.leagues.all()))
        for f in new.get_model("core", "Field").objects.filter(tournament_id=tournament.pk)
    }
    assert after == {
        "Pitch": ("soccer", ["SOC"]),
        "Line": ("rescue", ["RES"]),
        "Stage": ("other", ["ONS"]),
        "Mixed": ("soccer", ["SOC"]),
        "Rescue and stage": ("rescue", ["RES"]),
        "Anyone": ("soccer", []),
    }
    back = _migrate([("core", "0074_system_mail_template_drop_surveys")])
    names = set(
        back.get_model("core", "Field")
        .objects.filter(tournament_id=tournament.pk)
        .values_list("name", flat=True)
    )
    assert names == set(rows)


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("at_leaf")
def test_rescue_fields_become_locations_before_places_map_to_them():
    old = _migrate(
        [("core", "0076_field_leagues_in_group"), ("rescue", "0018_ranking_run_counting")]
    )
    Field = old.get_model("core", "Field")
    RescueField = old.get_model("rescue", "RescueField")
    RescueRun = old.get_model("rescue", "RescueRun")
    Stage = old.get_model("core", "Stage")
    TeamEvent = old.get_model("core", "TeamEvent")
    tournament = _tournament(old, "t-rescue-loc")
    league = _league(old, tournament, "RL", "rescue")
    stage = Stage.objects.create(
        league=league, name="Main", order=1, league_app="rescue", stage_type="line"
    )
    Field.objects.create(tournament=tournament, name="Line 1", short_name="Line 1")
    clash = RescueField.objects.create(tournament=tournament, name="Line 1")
    f2 = RescueField.objects.create(tournament=tournament, name="F2")
    runs = [
        RescueRun.objects.create(stage=stage, field=f, start_time=START) for f in (clash, f2, f2)
    ]
    item = TeamEvent.objects.create(
        tournament=tournament,
        name="Practice",
        starts_at=START,
        ends_at=START + datetime.timedelta(minutes=30),
        place=" f2 ",
    )

    new = _migrate([("core", "0077_teamevent_place_rooms")])

    Field_ = new.get_model("core", "Field")
    locations = {
        f.name: (f.group, f.short_name) for f in Field_.objects.filter(tournament_id=tournament.pk)
    }
    # The rescue field named like a soccer field is marked; F2 keeps its name: no room "F2".
    assert locations == {
        "Line 1": ("soccer", "Line 1"),
        "Line 1 (Rescue)": ("rescue", "Line 1 2"),
        "F2": ("rescue", "F2"),
    }
    by_run = dict(
        new.get_model("rescue", "RescueRun")
        .objects.filter(pk__in=[r.pk for r in runs])
        .values_list("pk", "field__name")
    )
    assert by_run == {runs[0].pk: "Line 1 (Rescue)", runs[1].pk: "F2", runs[2].pk: "F2"}
    held = new.get_model("core", "TeamEvent").objects.get(pk=item.pk).fields.all()
    assert [(f.name, f.group) for f in held] == [("F2", "rescue")]
    # Added by a host afterwards, ticked for the rescue league, no runs yet.
    Field_.objects.create(
        tournament_id=tournament.pk, group="rescue", name="Line C", short_name="Line C"
    ).leagues.set([league.pk])

    back = _migrate(
        [("core", "0076_field_leagues_in_group"), ("rescue", "0018_ranking_run_counting")]
    )
    old_fields = dict(
        back.get_model("rescue", "RescueRun")
        .objects.filter(pk__in=[r.pk for r in runs])
        .values_list("pk", "field__name")
    )
    assert old_fields == {runs[0].pk: "Line 1", runs[1].pk: "F2", runs[2].pk: "F2"}
    rescue_fields = back.get_model("rescue", "RescueField").objects.filter(
        tournament_id=tournament.pk
    )
    assert sorted(rescue_fields.values_list("name", flat=True)) == ["F2", "Line 1", "Line C"]
    # The league-less rescue locations go; the one listing the rescue league stays a field too.
    core_fields = back.get_model("core", "Field").objects.filter(tournament_id=tournament.pk)
    assert sorted(core_fields.values_list("name", "group")) == [
        ("Line 1", "soccer"),
        ("Line C", "rescue"),
    ]
    audit = (
        back.get_model("auditlog", "LogEntry")
        .objects.filter(
            object_pk=str(tournament.pk),
            additional_data__migration="rescue.0020_rescue_fields_become_locations",
        )
        .latest("pk")
    )
    assert audit.changes["locations kept as fields (they list rescue leagues)"] == ["", "Line C"]


MAIN = [
    ("core", "0074_system_mail_template_drop_surveys"),
    ("rescue", "0018_ranking_run_counting"),
    ("soccer", "0069_drop_inspection_models"),
]


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("at_leaf")
def test_a_field_of_a_rescue_league_from_before_survives_the_rollback_with_its_hours():
    old = _migrate(MAIN)
    tournament = _tournament(old, "t-rescue-keep")
    league = _league(old, tournament, "RL", "rescue")
    field = old.get_model("core", "Field").objects.create(
        tournament=tournament, name="Line A", short_name="Line A"
    )
    field.leagues.set([league])
    old.get_model("soccer", "FieldAvailability").objects.create(
        field=field, date=DAY, starts_at=datetime.time(9), ends_at=datetime.time(17)
    )

    new = _migrate([("core", "0077_teamevent_place_rooms")])
    assert new.get_model("core", "Field").objects.get(pk=field.pk).group == "rescue"

    back = _migrate(MAIN)

    kept = back.get_model("core", "Field").objects.get(pk=field.pk)
    assert (kept.name, [lg.abbrev for lg in kept.leagues.all()]) == ("Line A", ["RL"])
    hours = back.get_model("soccer", "FieldAvailability").objects.filter(field_id=field.pk)
    assert list(hours.values_list("starts_at", "ends_at")) == [
        (datetime.time(9), datetime.time(17))
    ]
    rescue = back.get_model("rescue", "RescueField").objects.filter(tournament_id=tournament.pk)
    assert list(rescue.values_list("name", flat=True)) == ["Line A"]
