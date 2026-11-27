import io

import pytest
from auditlog.models import LogEntry
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import transaction
from django.test import override_settings

from core.models import Field, League, Stage, StageEntry, Team, TeamContact, Tournament
from soccer.models import Match, MatchReferee, Referee

# One xdist worker (and one CI shard, tests/ci_shard.py) runs this file, so the demo is seeded once.
pytestmark = [pytest.mark.django_db, pytest.mark.xdist_group("seed_demo")]

SLUG = "demo-open-2027"


def _run(settings, *args, debug=True):
    settings.DEBUG = debug
    out = io.StringIO()
    call_command("seed_demo", *args, stdout=out)
    return out.getvalue()


def _counts():
    return {
        model.__name__: model.objects.count()
        for model in (
            Tournament,
            League,
            Team,
            TeamContact,
            Field,
            Referee,
            Stage,
            StageEntry,
            Match,
            MatchReferee,
            LogEntry,
        )
    }


@pytest.fixture(scope="class")
def demo(django_db_setup, django_db_blocker):
    """The demo, seeded once for the class (~8 s). Each test's own transaction rolls back what
    the test changes; this one rolls the demo back after the class's last test."""
    with django_db_blocker.unblock(), transaction.atomic():
        out = io.StringIO()
        with override_settings(DEBUG=True):
            call_command("seed_demo", stdout=out)
        yield out.getvalue()
        transaction.set_rollback(True)


class TestOnTheSeededDemo:
    def test_builds_the_demo_tournament(self, demo):
        tournament = Tournament.objects.get(slug=SLUG)
        assert tournament.timezone == "Europe/Berlin"
        assert (tournament.end_date - tournament.start_date).days == 2
        assert sorted(League.objects.values_list("abbrev", flat=True)) == [
            "SEIR",
            "SESK",
            "SIR",
            "SV",
        ]
        assert Field.objects.filter(tournament=tournament).count() == 8
        assert Referee.objects.filter(tournament=tournament, active=False).count() == 1
        assert Stage.objects.filter(league__tournament=tournament, stage_type="swiss").count() == 4
        assert Match.objects.filter(stage__league__tournament=tournament).exists()
        assert "demo-host@example.org" in demo
        for team in Team.objects.filter(league__tournament=tournament):
            assert 1 <= team.contacts.count() <= 3
            assert all(c.email.endswith("@example.org") for c in team.contacts.all())

    def test_audit_entries_carry_the_tournament(self, demo):
        tournament = Tournament.objects.get(slug=SLUG)
        entries = LogEntry.objects.all()
        assert entries.exists()
        # The host account is audited site-wide (#400): it belongs to no tournament.
        site = [e for e in entries if e.additional_data.get("scope") == "site"]
        assert [e.content_type.model for e in site] == ["user"]
        assert all(
            e.additional_data.get("tournament_id") == tournament.pk
            for e in entries
            if e not in site
        )
        assert LogEntry.objects.filter(object_repr__contains="Berlin Bolts").exists()

    def test_second_run_duplicates_nothing(self, demo, settings):
        first = _counts()
        _run(settings)
        assert _counts() == first

    def test_reset_rebuilds_only_the_demo_tournament(self, demo, settings):
        other = Tournament.objects.create(
            name="Other", slug="other", region="global", start_date="2027-01-01",
            end_date="2027-01-02", timezone="Europe/Berlin",
        )  # fmt: skip
        old_pk = Tournament.objects.get(slug=SLUG).pk
        _run(settings, "--reset", "--yes")
        assert Tournament.objects.get(slug=SLUG).pk != old_pk
        assert Tournament.objects.filter(pk=other.pk).exists()
        assert Team.objects.filter(league__tournament__slug=SLUG).count() == 27

    def test_reset_asks_first(self, demo, settings, monkeypatch):
        monkeypatch.setattr("builtins.input", lambda prompt: "n")
        with pytest.raises(CommandError, match="Aborted"):
            _run(settings, "--reset")
        assert Tournament.objects.filter(slug=SLUG).exists()

    @pytest.mark.parametrize("args", [(), ("--reset", "--yes")])
    def test_refuses_an_archived_demo_tournament(self, demo, settings, args):
        tournament = Tournament.objects.get(slug=SLUG)
        tournament.is_archived = True
        tournament.save()
        before = _counts()
        with pytest.raises(CommandError, match="archived"):
            _run(settings, *args)
        assert _counts() == before


def test_refuses_when_debug_is_off(settings):
    with pytest.raises(CommandError, match="DEBUG"):
        _run(settings, debug=False)
    assert not Tournament.objects.exists()
    _run(settings, "--force", debug=False)
    assert Tournament.objects.filter(slug=SLUG).exists()


def test_never_touches_a_tournament_it_did_not_create(settings):
    Tournament.objects.create(
        name="Real", slug=SLUG, region="global", start_date="2027-01-01",
        end_date="2027-01-02", timezone="Europe/Berlin",
    )  # fmt: skip
    with pytest.raises(CommandError, match="not created by seed_demo"):
        _run(settings, "--reset", "--yes")
    assert Tournament.objects.get(slug=SLUG).name == "Real"
