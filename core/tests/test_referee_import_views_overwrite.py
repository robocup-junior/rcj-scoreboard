"""Referee import views: overwrite scope, rollback, audit trail, access and preview details."""

import pytest
from auditlog.models import LogEntry
from django.db import IntegrityError

from core.models import PersonAvailability
from core.tests.factories import TeamFactory
from core.tests.referee_import_views_helpers import (
    _confirm,
    _day,
    _flash,
    _upload,
)
from core.tests.referee_import_views_helpers import vis as vis
from soccer.models import Referee, RefereeTeamConflict
from soccer.referees import assignments as assignments_module
from soccer.tests.factories import (
    RefereeFactory,
)

pytestmark = pytest.mark.django_db


# --- overwrite scope, rollback, local time, audit trail ---------------------------------


def test_failure_while_writing_commits_no_row(host_client, tournament, league, monkeypatch):
    """All or nothing at confirm too: a write that fails half way rolls back the rest."""
    TeamFactory(league=league, name="Robonauts")
    calls = []

    class FlakyConflict:
        class objects:  # stands in for the model manager
            @staticmethod
            def get_or_create(**kwargs):
                calls.append(kwargs)
                if len(calls) == 2:
                    raise IntegrityError("simulated")
                return RefereeTeamConflict.objects.get_or_create(**kwargs)

    day = _day(tournament)
    _upload(
        host_client,
        tournament,
        f'Mia,Schulz,yes,1,IR,"{day} 09:00-12:00",Robonauts',
        f'Tim,Roth,yes,2,IR,"{day} 13:00-17:00",Robonauts',
    )
    before = LogEntry.objects.count()
    monkeypatch.setattr(assignments_module, "RefereeTeamConflict", FlakyConflict)

    response = _confirm(host_client, tournament)

    assert len(calls) == 2  # Mia was written in full before Tim failed
    assert any("No rows were committed" in m for m in _flash(response)), _flash(response)
    assert not Referee.objects.filter(tournament=tournament).exists()
    assert not PersonAvailability.objects.exists()
    assert LogEntry.objects.count() == before


def test_the_preview_shows_what_each_row_will_do(host_client, tournament, league):
    RefereeFactory(
        tournament=tournament,
        person__first_name="Eva",
        person__last_name="Berg",
        experience_level=2,
    )
    response = _upload(
        host_client,
        tournament,
        "Mia,Schulz,no,2,IR,,",
        "Tim,Roth,,,IR,,",
        "Eva,Berg,no,3,IR,,",
    )
    assert response.status_code == 200
    rows = {row["name"]: row for row in response.context["rows"]}
    assert (rows["Mia Schulz"]["active"], rows["Mia Schulz"]["experience"]) == (False, "2.0")
    assert (rows["Tim Roth"]["active"], rows["Tim Roth"]["experience"]) == (True, None)
    assert rows["Eva Berg"]["active_change"] == "yes → no"
    assert rows["Eva Berg"]["experience_change"] == "2.0 → 3.0"
    html = response.content.decode()
    assert '<th scope="col">Active</th>' in html
    assert '<th scope="col">Experience</th>' in html
    assert "2 will be inactive" in html
    assert html.count('<span class="badge bg-secondary">Inactive</span>') == 2
    assert "yes → no" in html.split("<tbody>", 1)[1]  # in the table, not only the box
    assert "2.0 → 3.0" in html.split("<tbody>", 1)[1]
