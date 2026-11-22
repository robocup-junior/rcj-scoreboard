import io

import pytest
from auditlog.models import LogEntry
from django.core.management import call_command
from django.core.management.base import CommandError

from core.models import Field, League, Stage, StageEntry, Team, TeamContact, Tournament
from soccer.models import Match, MatchReferee, Referee

pytestmark = pytest.mark.django_db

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


def test_refuses_when_debug_is_off(settings):
    with pytest.raises(CommandError, match="DEBUG"):
        _run(settings, debug=False)
    assert not Tournament.objects.exists()
    _run(settings, "--force", debug=False)
    assert Tournament.objects.filter(slug=SLUG).exists()


def test_reset_asks_first(settings, monkeypatch):
    _run(settings)
    monkeypatch.setattr("builtins.input", lambda prompt: "n")
    with pytest.raises(CommandError, match="Aborted"):
        _run(settings, "--reset")
    assert Tournament.objects.filter(slug=SLUG).exists()


def test_never_touches_a_tournament_it_did_not_create(settings):
    Tournament.objects.create(
        name="Real", slug=SLUG, region="global", start_date="2027-01-01",
        end_date="2027-01-02", timezone="Europe/Berlin",
    )  # fmt: skip
    with pytest.raises(CommandError, match="not created by seed_demo"):
        _run(settings, "--reset", "--yes")
    assert Tournament.objects.get(slug=SLUG).name == "Real"


@pytest.mark.parametrize("args", [(), ("--reset", "--yes")])
def test_refuses_an_archived_demo_tournament(settings, args):
    _run(settings)
    tournament = Tournament.objects.get(slug=SLUG)
    tournament.is_archived = True
    tournament.save()
    before = _counts()
    with pytest.raises(CommandError, match="archived"):
        _run(settings, *args)
    assert _counts() == before
