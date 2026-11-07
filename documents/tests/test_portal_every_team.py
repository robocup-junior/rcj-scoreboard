"""Every team of a live tournament has a portal link from the moment it exists."""

import csv
import io
from unittest.mock import patch

import mongomock
import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.urls import reverse
from django.utils import timezone

from core.csv_import import COLUMNS
from core.models import Team
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory
from documents.models import TeamPortal

BLANK = {
    "contacts-TOTAL_FORMS": "0",
    "contacts-INITIAL_FORMS": "0",
    "start_number": "",
    "seed": "",
    "mentor_name": "",
    "mentor_email": "",
    "members": "",
}
BEFORE = [("documents", "0003_rename_audit_keys")]


def _url(name, league):
    return reverse(
        f"tournament:{name}", kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev}
    )


@pytest.mark.django_db
def test_team_created_by_form_has_portal(host_client, league):
    host_client.post(_url("team_create", league), {"name": "Robonauts", **BLANK})
    team = Team.objects.get(name="Robonauts")
    assert TeamPortal.objects.filter(team=team).exists()


@pytest.mark.django_db
def test_team_from_csv_import_has_portal(host_client, league):
    out = io.StringIO()
    writer = csv.DictWriter(out, COLUMNS, restval="")
    writer.writeheader()
    writer.writerow({"name": "Imported"})
    body = SimpleUploadedFile("t.csv", out.getvalue().encode(), content_type="text/csv")
    host_client.post(_url("team_import", league), {"csv_file": body})
    host_client.post(_url("team_import_confirm", league))
    assert TeamPortal.objects.filter(team__name="Imported").exists()


@pytest.mark.django_db
def test_team_from_import_cms_has_portal():
    from bson import ObjectId

    competition = ObjectId()
    client = mongomock.MongoClient("mongodb://localhost/x")
    db = client.get_default_database()
    db.competitions.insert_one(
        {"_id": competition, "name": "C", "leagues": [{"league": "Line", "num": 1}]}
    )
    db.teams.insert_one(
        {"_id": ObjectId(), "competition": competition, "league": "Line", "name": "Cms Team"}
    )
    tournament = TournamentFactory()
    with patch("rescue.management.commands.import_cms.get_mongo_client", return_value=client):
        call_command(
            "import_cms",
            mongo_uri="mongodb://localhost/x",
            competition_id=str(competition),
            tournament_slug=tournament.slug,
        )
    assert TeamPortal.objects.filter(team__name="Cms Team").exists()


@pytest.mark.django_db
def test_archived_tournament_team_gets_none():
    tournament = TournamentFactory(is_archived=True, archived_at=timezone.now())
    team = TeamFactory(league=LeagueFactory(tournament=tournament))
    assert not TeamPortal.objects.filter(team=team).exists()


def _migrate(targets):
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()
    leaves = [n for n in executor.loader.graph.leaf_nodes() if n[0] != "documents"]
    executor.migrate([*targets, *leaves])
    return executor.loader.project_state([*targets, *leaves]).apps


@pytest.mark.django_db(transaction=True)
def test_migration_backfills_live_teams_only():
    apps = _migrate(BEFORE)
    try:
        Tournament = apps.get_model("core", "Tournament")
        League = apps.get_model("core", "League")
        Team = apps.get_model("core", "Team")
        live = Tournament.objects.create(
            name="L", slug="live-bf", start_date="2026-01-01", end_date="2026-01-02"
        )
        old = Tournament.objects.create(
            name="O",
            slug="old-bf",
            start_date="2026-01-01",
            end_date="2026-01-02",
            is_archived=True,
            archived_at=timezone.now(),
        )
        mk = lambda t, a: League.objects.create(  # noqa: E731
            tournament=t, name=a, abbrev=a, league_type="rescue", order=0
        )
        live_team = Team.objects.create(league=mk(live, "LV"), name="A")
        old_team = Team.objects.create(league=mk(old, "OD"), name="B")

        apps = _migrate([("documents", "0004_portal_for_every_team")])
        Portal = apps.get_model("documents", "TeamPortal")
        assert Portal.objects.filter(team_id=live_team.pk).count() == 1
        assert not Portal.objects.filter(team_id=old_team.pk).exists()
        assert len(Portal.objects.get(team_id=live_team.pk).access_token) == 43
    finally:
        executor = MigrationExecutor(connection)
        _migrate([n for n in executor.loader.graph.leaf_nodes() if n[0] == "documents"])


@pytest.mark.django_db
def test_unarchive_gives_teams_made_while_archived_a_portal(host_client, tournament):
    tournament.is_archived = True
    tournament.archived_at = timezone.now()
    tournament.save()
    team = TeamFactory(league=LeagueFactory(tournament=tournament))
    assert not TeamPortal.objects.filter(team=team).exists()
    host_client.post(
        reverse("tournament:archive", kwargs={"slug": tournament.slug}), {"archive": "0"}
    )
    assert TeamPortal.objects.filter(team=team).exists()
    teams_url = reverse("documents:teams", kwargs={"slug": tournament.slug})
    assert host_client.get(teams_url).status_code == 200
