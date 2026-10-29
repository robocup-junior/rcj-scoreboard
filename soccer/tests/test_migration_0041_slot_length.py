"""The break data migration keeps every tournament's total slot (slot = duration + break)."""

import datetime

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

BEFORE = [
    ("core", "0034_tournament_default_roles"),
    ("soccer", "0040_robotphoto_slots"),
]
AFTER = [("soccer", "0041_slot_length")]

pytestmark = pytest.mark.django_db(transaction=True)


def minutes(n):
    return datetime.timedelta(minutes=n)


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
        for model in ("Match", "Stage", "LeagueScheduleOverrides", "ScheduleTemplate"):
            apps.get_model("soccer" if model != "Stage" else "core", model).objects.all().delete()
    _migrate(executor.loader.graph.leaf_nodes())


def _tournament(apps, slug, *, duration=25, brk=5, archived=False):
    tournament = apps.get_model("core", "Tournament").objects.create(
        name=slug, slug=slug, start_date="2026-01-01", end_date="2026-01-02"
    )
    apps.get_model("soccer", "ScheduleTemplate").objects.create(
        tournament=tournament,
        default_match_duration=minutes(duration),
        break_between_matches=minutes(brk),
    )
    if archived:
        tournament.is_archived = True
        tournament.archived_at = datetime.datetime(2026, 2, 1, tzinfo=datetime.UTC)
        tournament.save()
    return tournament


def _league(apps, tournament, abbrev, override=None, brk=None):
    league = apps.get_model("core", "League").objects.create(
        tournament=tournament, name=abbrev, abbrev=abbrev, league_type="soccer", order=ord(abbrev)
    )
    if override is not None or brk is not None:
        apps.get_model("soccer", "LeagueScheduleOverrides").objects.create(
            league=league,
            match_duration=None if override is None else minutes(override),
            break_between_matches=None if brk is None else minutes(brk),
        )
    return league


def Match_seq(apps):
    return apps.get_model("soccer", "Match").objects.count() + 1


def _match(apps, league, duration=None):
    Stage = apps.get_model("core", "Stage")
    stage = Stage.objects.filter(league=league).first() or Stage.objects.create(
        league=league, name="S", stage_type="round_robin", order=1
    )
    return apps.get_model("soccer", "Match").objects.create(
        stage=stage,
        sequence=Match_seq(apps),
        code=f"M{Match_seq(apps)}",
        duration=duration and minutes(duration),
    )


def test_total_slot_is_kept(old_apps):
    t = _tournament(old_apps, "t1")  # 25 + 5
    a = _league(old_apps, t, "A", override=None, brk=10)  # (null, 10) -> 35
    b = _league(old_apps, t, "B", override=None, brk=5)  # (null, 5) == new template -> null
    c = _league(old_apps, t, "C", override=20, brk=None)  # (20, null) -> 25
    d = _league(old_apps, t, "D")  # no override: inherits
    m_plain = _match(old_apps, d, duration=20)  # 20 + 5
    m_league = _match(old_apps, a, duration=20)  # 20 + 10
    m_unset = _match(old_apps, d)  # stays null
    m_imported = _match(old_apps, d, duration=30)
    old_apps.get_model("soccer", "Match").objects.filter(pk=m_imported.pk).update(
        external_ref={"catigoal": 1}
    )
    arch = _tournament(old_apps, "t2", duration=25, brk=0, archived=True)  # break 0: unchanged
    arch_league = _league(old_apps, arch, "E", override=15, brk=3)  # 18

    new_apps = _migrate(AFTER)

    Template = new_apps.get_model("soccer", "ScheduleTemplate")
    Override = new_apps.get_model("soccer", "LeagueScheduleOverrides")
    Match = new_apps.get_model("soccer", "Match")
    assert Template.objects.get(tournament_id=t.pk).default_match_duration == minutes(30)
    assert Template.objects.get(tournament_id=arch.pk).default_match_duration == minutes(25)
    assert Override.objects.get(league_id=a.pk).match_duration == minutes(35)
    assert Override.objects.get(league_id=b.pk).match_duration is None
    assert Override.objects.get(league_id=c.pk).match_duration == minutes(25)
    assert Override.objects.get(league_id=arch_league.pk).match_duration == minutes(18)
    assert not Override.objects.filter(league_id=d.pk).exists()
    assert Match.objects.get(pk=m_plain.pk).duration == minutes(25)
    assert Match.objects.get(pk=m_league.pk).duration == minutes(30)
    assert Match.objects.get(pk=m_unset.pk).duration is None
    assert Match.objects.get(pk=m_imported.pk).duration == minutes(
        30
    )  # CatiGoal: full slot already
    for model in (Template, Override):
        assert "break_between_matches" not in [f.name for f in model._meta.get_fields()]


def test_reverse_keeps_slot_lengths_and_zeroes_break(old_apps):
    t = _tournament(old_apps, "t3")
    _league(old_apps, t, "A", override=None, brk=10)
    _migrate(AFTER)

    reverted = _migrate(BEFORE)

    Template = reverted.get_model("soccer", "ScheduleTemplate")
    Override = reverted.get_model("soccer", "LeagueScheduleOverrides")
    template = Template.objects.get(tournament_id=t.pk)
    assert template.default_match_duration == minutes(30)
    assert template.break_between_matches == minutes(0)
    override = Override.objects.get()
    assert override.match_duration == minutes(35)
