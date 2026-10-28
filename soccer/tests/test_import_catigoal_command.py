import io

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from core.models import Tournament
from core.tests.factories import RegionFactory, TournamentFactory, UserFactory
from soccer.catigoal.client import CatigoalError
from soccer.models import Match
from soccer.tests.catigoal_fixtures import fake_fetch

pytestmark = pytest.mark.django_db

FETCH = "soccer.management.commands.import_catigoal.fetch_feed"


@pytest.fixture(autouse=True)
def setup(monkeypatch):
    monkeypatch.setattr(FETCH, fake_fetch)
    RegionFactory(slug="europe")
    UserFactory(email="importer@example.test")


def _run(slug, **options):
    out = io.StringIO()
    options = {"region": "europe", "actor_email": "importer@example.test", **options}
    call_command("import_catigoal", slug, stdout=out, **options)
    return out.getvalue()


def test_dry_run_prints_the_plan_and_writes_nothing():
    assert "create" in _run("RCJE26", dry_run=True).lower()
    assert not Tournament.objects.exists()


def test_import_commits():
    _run("RCJE26")
    assert Match.objects.filter(stage__league__tournament__slug="rcje26").count() == 140


def _fail_fetch(slug, **kwargs):
    raise CatigoalError("upstream 503")


@pytest.mark.parametrize(
    "slug, options, message",
    [
        ("RCJI25", {}, "country"),
        ("RCJE2025", {"default_country": "IT"}, "timezone"),
        ("RCJE26", {"timezone": "Europe/Rme"}, "not a valid IANA timezone"),
        ("RCJE26", {"region": "nowhere"}, "does not exist"),
        ("RCJE26", {"actor_email": "nobody@example.test"}, "No user with email"),
    ],
)
def test_invalid_input_is_refused(slug, options, message):
    with pytest.raises(CommandError, match=message):
        _run(slug, **options)
    assert not Tournament.objects.exists()


def test_refusals_from_fetch_and_commit_become_command_errors(monkeypatch):
    TournamentFactory(slug="rcje26")
    with pytest.raises(CommandError, match="already exists"):
        _run("RCJE26")
    monkeypatch.setattr(FETCH, _fail_fetch)
    with pytest.raises(CommandError, match="Could not fetch"):
        _run("RCJE26")


def test_every_audit_entry_names_the_importer():
    from auditlog.models import LogEntry

    _run("RCJE26")
    entries = LogEntry.objects.filter(
        additional_data__tournament_id=Tournament.objects.get(slug="rcje26").pk
    )
    assert entries.exists()
    assert set(entries.values_list("actor__email", flat=True)) == {"importer@example.test"}
