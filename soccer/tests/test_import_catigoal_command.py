import io

import pytest

from core.models import Tournament
from core.tests.factories import RegionFactory, UserFactory
from soccer.catigoal.client import RawFeed
from soccer.models import Match
from soccer.tests.catigoal_fixtures import load_payload


@pytest.fixture
def patched_fetch(monkeypatch):
    """Make the command read fixtures instead of hitting the network."""

    def fake_fetch(slug, **kwargs):
        return RawFeed(
            slug=slug,
            base_url="https://catigoal.com",
            matches_payload=load_payload(slug, "matches"),
            leagues_payload=load_payload(slug, "leagues"),
        )

    monkeypatch.setattr("soccer.management.commands.import_catigoal.fetch_feed", fake_fetch)


@pytest.mark.django_db
def test_dry_run_writes_nothing(patched_fetch):
    RegionFactory(slug="europe")
    out = io.StringIO()
    from django.core.management import call_command

    call_command("import_catigoal", "RCJE26", region="europe", dry_run=True, stdout=out)
    assert "create" in out.getvalue().lower()
    assert Tournament.objects.count() == 0  # nothing committed


@pytest.mark.django_db
def test_real_import_commits(patched_fetch):
    RegionFactory(slug="europe")
    UserFactory(email="importer@example.test")
    from django.core.management import call_command

    call_command("import_catigoal", "RCJE26", region="europe", actor_email="importer@example.test")
    t = Tournament.objects.get(slug="rcje26")
    assert Match.objects.filter(stage__league__tournament=t).count() == 140


@pytest.mark.django_db
def test_requires_default_country_when_teams_unresolved(patched_fetch):
    RegionFactory(slug="europe")
    UserFactory(email="importer@example.test")
    from django.core.management import call_command
    from django.core.management.base import CommandError

    with pytest.raises(CommandError, match="country"):
        call_command(
            "import_catigoal", "RCJI25", region="europe", actor_email="importer@example.test"
        )


@pytest.mark.django_db
def test_command_refuses_foreign_slug_collision(patched_fetch):
    from core.tests.factories import TournamentFactory

    RegionFactory(slug="europe")
    UserFactory(email="importer@example.test")
    TournamentFactory(slug="rcje26")  # foreign tournament owns the slug
    from django.core.management import call_command
    from django.core.management.base import CommandError

    with pytest.raises(CommandError, match="already exists"):
        call_command(
            "import_catigoal", "RCJE26", region="europe", actor_email="importer@example.test"
        )


@pytest.mark.django_db
def test_command_requires_timezone_when_feed_omits_it(patched_fetch):
    RegionFactory(slug="europe")
    UserFactory(email="importer@example.test")
    from django.core.management import call_command
    from django.core.management.base import CommandError

    with pytest.raises(CommandError, match="timezone"):
        call_command(
            "import_catigoal",
            "RCJE2025",
            region="europe",
            default_country="IT",
            actor_email="importer@example.test",
        )


@pytest.mark.django_db
def test_command_converts_fetch_error_to_commanderror(monkeypatch):
    from soccer.catigoal.client import CatigoalError

    RegionFactory(slug="europe")
    UserFactory(email="importer@example.test")

    def boom(slug, **kwargs):
        raise CatigoalError("upstream 503")

    monkeypatch.setattr("soccer.management.commands.import_catigoal.fetch_feed", boom)
    from django.core.management import call_command
    from django.core.management.base import CommandError

    with pytest.raises(CommandError, match="Could not fetch"):
        call_command(
            "import_catigoal", "RCJE26", region="europe", actor_email="importer@example.test"
        )


@pytest.mark.django_db
def test_command_rejects_invalid_timezone(patched_fetch):
    RegionFactory(slug="europe")
    UserFactory(email="importer@example.test")
    from django.core.management import call_command
    from django.core.management.base import CommandError

    with pytest.raises(CommandError, match="not a valid IANA timezone"):
        call_command(
            "import_catigoal",
            "RCJE26",
            region="europe",
            timezone="Europe/Rme",
            actor_email="importer@example.test",
        )
