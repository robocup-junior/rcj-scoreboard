import zoneinfo
from io import StringIO

import pytest
from django.core.management import CommandError, call_command

from core.models import OrganizerRequest, Tournament, User
from core.models_people import Person
from soccer.models import Referee, RefereeAvailability

pytestmark = pytest.mark.django_db


def _seed():
    out = StringIO()
    call_command("seed_onboarding_demo", stdout=out)
    return out.getvalue()


def test_refuses_without_debug(settings):
    settings.DEBUG = False
    with pytest.raises(CommandError, match="DEBUG"):
        _seed()
    assert not User.objects.exists()


def test_seeds_every_flow(settings):
    settings.DEBUG = True
    out = _seed()

    a = Tournament.objects.get(slug="rcj-demo-open-2026")
    link = a.join_links.get()
    assert link.code in out and not link.auto_approve
    assert a.leagues.count() == 2
    assert a.fields.count() == 4
    # Four seeded referees; the former editor is on the Soccer committee, not a referee.
    assert Referee.objects.filter(tournament=a).count() == 4
    assert RefereeAvailability.objects.filter(referee__tournament=a).exists()
    ana = RefereeAvailability.objects.filter(referee__person__last_name="Silva")
    tz = zoneinfo.ZoneInfo(a.timezone)
    assert {(w.starts_at.astimezone(tz).hour, w.ends_at.astimezone(tz).hour) for w in ana} == {
        (10, 16)
    }  # Lightweight's own window, not the tournament's 9-17
    assert a.people.filter(status=Person.Status.APPLIED).count() == 2
    assert Referee.objects.filter(tournament=a, person__user__email="ref@example.com").exists()
    assert Tournament.objects.get(slug="setup-in-progress-cup").leagues.count() == 0
    assert OrganizerRequest.objects.filter(status="pending").count() == 1
    assert User.objects.get(email="test@example.com").check_password("demo-pass-221")


def test_rerun_rebuilds_instead_of_duplicating(settings):
    settings.DEBUG = True
    _seed()
    _seed()
    assert Tournament.objects.filter(slug="rcj-demo-open-2026").count() == 1
    assert User.objects.filter(email="test@example.com").count() == 1
    assert OrganizerRequest.objects.count() == 1
