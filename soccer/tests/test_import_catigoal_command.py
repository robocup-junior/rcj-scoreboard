import io

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from core.models import Tournament
from core.tests.factories import TournamentFactory, UserFactory
from soccer.catigoal.client import CatigoalError
from soccer.models import Match
from soccer.tests.catigoal_fixtures import fake_fetch, raw_feed
from tests.audit_guard import unlogged_writes

pytestmark = pytest.mark.django_db

FETCH = "soccer.management.commands.import_catigoal.fetch_feed"


@pytest.fixture(autouse=True)
def setup(monkeypatch):
    monkeypatch.setattr(FETCH, fake_fetch)
    UserFactory(email="importer@example.test")


def _run(slug, **options):
    out = io.StringIO()
    options = {"region": "germany", "actor_email": "importer@example.test", **options}
    call_command("import_catigoal", slug, stdout=out, **options)
    return out.getvalue()


def test_dry_run_prints_the_plan_and_writes_nothing():
    assert "create" in _run("RCJE26", dry_run=True).lower()
    assert not Tournament.objects.exists()


def test_import_commits(monkeypatch):
    """The full-size smoke import: every row of the RCJE26 feed."""
    monkeypatch.setattr(FETCH, lambda slug, **kwargs: raw_feed(slug, full=True))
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

    # #399: an import is a source of its own, for the Activity filters. A command-line run is
    # source cli, with its import kind; the categories every new tournament starts with are a
    # seed of source system (the import's kind still names where they came from). The built-in
    # roles are marked a seed only for the audit guard: they keep the run's source, as ever.
    def system_seed(entry):
        return entry.additional_data.get("seed") not in (None, "builtin_roles")

    assert {
        (e.additional_data.get("source"), e.additional_data.get("import"))
        for e in entries
        if not system_seed(e)
    } == {("cli", "catigoal")}
    seeds = [e for e in entries if system_seed(e)]
    assert seeds and {e.additional_data["source"] for e in seeds} == {"system"}


def test_archived_tournament_is_not_reimported():
    _run("RCJE26")
    with unlogged_writes("test data: archive the imported tournament"):
        Tournament.objects.filter(slug="rcje26").update(
            is_archived=True, archived_at="2026-06-01T00:00Z"
        )
    with pytest.raises(CommandError, match="archived"):
        _run("RCJE26")
