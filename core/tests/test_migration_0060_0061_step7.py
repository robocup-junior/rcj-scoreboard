"""Step 7 migrations: the join code becomes a join link, Team.country becomes a region,
and an existing referee league preference becomes both "can" and "want"."""

import logging

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

BEFORE = [("core", "0059_referees_may_decide_requests"), ("soccer", "0060_referee_login_roles")]
AFTER = [("core", "0061_team_country_to_regions"), ("soccer", "0061_referee_wants_and_preference")]

pytestmark = pytest.mark.django_db(transaction=True)


def _migrate(targets):
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()
    executor.migrate(targets)
    return executor.loader.project_state(targets).apps


@pytest.fixture
def old_apps():
    apps = _migrate(BEFORE)
    yield apps
    _migrate(MigrationExecutor(connection).loader.graph.leaf_nodes())


def _tournament(apps, slug, **extra):
    return apps.get_model("core", "Tournament").objects.create(
        name=slug,
        slug=slug,
        region="germany",
        start_date="2026-01-01",
        end_date="2026-01-02",
        **extra,
    )


def test_the_single_join_code_becomes_one_link_with_the_same_code(old_apps):
    on = _tournament(old_apps, "on", join_code="ABCD2345")
    _tournament(old_apps, "off")

    new_apps = _migrate(AFTER)

    JoinLink = new_apps.get_model("core", "JoinLink")
    link = JoinLink.objects.get()  # the tournament without a code gets none
    assert (link.tournament_id, link.code, link.active) == (on.pk, "ABCD2345", True)
    # Exactly what the code did before: join at once, no roles.
    assert (link.auto_approve, link.role_keys, link.label) == (True, [], "Referees")


def test_the_join_link_migration_reverses_to_the_code(old_apps):
    on = _tournament(old_apps, "on", join_code="ABCD2345")
    new_apps = _migrate(AFTER)
    new_apps.get_model("core", "JoinLink").objects.create(
        tournament_id=on.pk, label="Later", code="ZZZZ2222", active=True
    )

    back = _migrate(BEFORE)

    assert back.get_model("core", "Tournament").objects.get(pk=on.pk).join_code == "ABCD2345"


def _team(apps, tournament, name, country, regions=None):
    League = apps.get_model("core", "League")
    league, _ = League.objects.get_or_create(
        tournament_id=tournament.pk, abbrev="SO", defaults={"name": "Soccer", "order": 1}
    )
    return apps.get_model("core", "Team").objects.create(
        league=league, name=name, country=country, regions=regions or []
    )


def test_team_country_is_mapped_to_a_region_only_where_there_are_none(old_apps, caplog):
    t = _tournament(old_apps, "t")
    plain = _team(old_apps, t, "Plain", "DE")
    has_regions = _team(old_apps, t, "Has regions", "DE", ["austria"])
    unmapped = _team(old_apps, t, "Unmapped", "CZ")
    unmapped_two = _team(old_apps, t, "Unmapped two", "CZ")
    korea = _team(old_apps, t, "Korea", "KR")
    blank = _team(old_apps, t, "Blank", "")

    with caplog.at_level(logging.WARNING):
        new_apps = _migrate(AFTER)

    Team = new_apps.get_model("core", "Team")
    got = {
        pk: Team.objects.get(pk=pk).regions
        for pk in (plain.pk, has_regions.pk, unmapped.pk, unmapped_two.pk, korea.pk, blank.pk)
    }
    assert got == {
        plain.pk: ["germany"],
        has_regions.pk: ["austria"],  # existing regions win
        unmapped.pk: [],
        unmapped_two.pk: [],
        korea.pk: ["republic-of-korea"],
        blank.pk: [],
    }
    assert "CZ x2" in caplog.text  # the countries that could not be mapped are named
    assert not hasattr(Team, "country") or "country" not in {f.name for f in Team._meta.fields}


def test_existing_referee_league_rows_become_both_can_and_want(old_apps):
    t = _tournament(old_apps, "t")
    League = old_apps.get_model("core", "League")
    league = League.objects.create(tournament_id=t.pk, name="Soccer", abbrev="SO", order=1)
    Referee = old_apps.get_model("soccer", "Referee")
    referee = Referee.objects.create(tournament_id=t.pk, first_name="A", last_name="B")
    old_apps.get_model("soccer", "RefereeLeagueEligibility").objects.create(
        referee=referee, league=league
    )

    new_apps = _migrate(AFTER)

    row = new_apps.get_model("soccer", "RefereeLeagueEligibility").objects.get()
    assert row.wants is True
    settings = new_apps.get_model("soccer", "RefereePlanSettings")
    assert settings._meta.get_field("w_preference").default == 100
