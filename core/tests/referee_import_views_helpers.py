"""Shared upload, confirm and access helpers for the referee import view tests."""

import pytest
from auditlog.models import LogEntry
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.urls import reverse

from core.models import StaffGrant
from core.referees.csv_import import COLUMNS
from core.tests.factories import LeagueFactory, TeamFactory, UserFactory
from soccer.tests.factories import (
    RefereeAvailabilityFactory,
    RefereeFactory,
    RefereeLeagueEligibilityFactory,
    RefereeTeamConflictFactory,
)

# The layout most tests write their rows in; the newer columns have tests of their own.
LATER_COLUMNS = ("past_events", "organizations", "regions", "login_email", "notify_consent")
HEADER = ",".join(c for c in COLUMNS if c not in LATER_COLUMNS)


def _url(name, tournament):
    return reverse(f"tournament:{name}", kwargs={"slug": tournament.slug})


def _day(tournament) -> str:
    return tournament.start_date.isoformat()


def _file(*rows: str, header: str = HEADER, name: str = "refs.csv", body: bytes | None = None):
    if body is None:
        body = (header + "\n" + "".join(f"{row}\n" for row in rows)).encode()
    return SimpleUploadedFile(name, body)


def _upload(client, tournament, *rows, **kwargs):
    return client.post(_url("referee_import", tournament), {"file": _file(*rows, **kwargs)})


def _confirm(client, tournament, **data):
    # Confirm the preview the client saw last, like the page's hidden field does.
    stash = client.session.get(_stash_key(tournament)) or {}
    data.setdefault("preview_id", stash.get("preview_id", ""))
    return client.post(_url("referee_import_confirm", tournament), data, follow=True)


def _flash(response):
    return [m.message for m in response.context["messages"]]


def _stash_key(tournament):
    return f"referee_import:{tournament.pk}"


@pytest.fixture
def vis(tournament):
    return LeagueFactory(tournament=tournament, abbrev="VIS", name="Vision")


def _existing_mia(tournament, league, vis):
    mia = RefereeFactory(
        tournament=tournament,
        first_name="Mia",
        last_name="Schulz",
        notes="keep me",
        experience_level=4,
    )
    RefereeLeagueEligibilityFactory(referee=mia, league=league)
    RefereeLeagueEligibilityFactory(referee=mia, league=vis)
    RefereeAvailabilityFactory(referee=mia)
    RefereeTeamConflictFactory(referee=mia, team=TeamFactory(league=league, name="Kickbots"))
    return mia


@pytest.fixture
def client_as(client_for, tournament):
    """``client_for`` plus staff role keys (``"soccer.committee"``) as granted roles."""

    def make(role):
        if "." not in role:
            return client_for(role)
        user = UserFactory()
        StaffGrant.objects.create(user=user, tournament=tournament, role=role)
        new_client = Client()
        new_client.force_login(user)
        return new_client

    return make


def _logged_since(before_pk):
    return list(LogEntry.objects.filter(pk__gt=before_pk).order_by("pk"))
