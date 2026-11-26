"""The archive lock against real writes, and the public pages' own write check."""

from __future__ import annotations

import json
from io import BytesIO

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from PIL import Image

from core.mixins import PublicOrMemberMixin
from core.tests.access_matrix_declarations import PUBLIC
from core.tests.access_matrix_helpers import (
    TOURNAMENT_ROUTES,
    build_world,
    crash_note,
    new_client,
    route_kwargs,
    url_for,
)
from core.tests.archive_lock_helpers import (  # noqa: F401  (_fresh_rate_limits: autouse fixture)
    Snapshot,
    _fresh_rate_limits,
    request,
    set_archived,
    unsafe_methods,
)
from core.tests.factories import TeamFactory
from tests.audit_guard import unlogged_writes

pytestmark = pytest.mark.django_db

# ---------------------------------------------------------------------------
# Real writes: an empty POST proves the lock answers, a valid one that it guards
# ---------------------------------------------------------------------------


def _png(name="photo.png"):
    image = BytesIO()
    Image.new("RGB", (2, 2), "red").save(image, format="PNG")
    return SimpleUploadedFile(name, image.getvalue(), content_type="image/png")


def _mail_to_a_mentor(world):
    # Mail goes to the team's contacts (#359), not to its legacy mentor_email.
    team = world.team["soccer"]
    team.contacts.get_or_create(email="mentor@example.test", defaults={"kind": "mentor"})
    return {"teams": [team.pk], "subject": "Hello", "html_body": "<p>Hi</p>", "plain_body": ""}


def _host_is_a_contact(world):
    # The route is for a team's contacts and linked referees; make the writing host one.
    from core.models import TournamentMembership

    for membership in TournamentMembership.objects.filter(tournament=world.tournament, role="host"):
        world.team["soccer"].contacts.get_or_create(
            email=membership.user.email, defaults={"kind": "mentor"}
        )
    return {"action": "on"}


def _follow_a_team(world):
    from core.models import NotificationSettings

    NotificationSettings.objects.update_or_create(
        tournament=world.tournament,
        defaults={"enabled": True, "public_follow_enabled": True},
    )
    return {"email": "visitor@example.test"}


def _team_with_a_contact(world):
    # The team form saves its contact formset (#359) in the same request.
    return {
        "name": "Late Entry",
        "contacts-TOTAL_FORMS": "1",
        "contacts-INITIAL_FORMS": "0",
        "contacts-MIN_NUM_FORMS": "0",
        "contacts-MAX_NUM_FORMS": "100",
        "contacts-0-kind": "mentor",
        "contacts-0-name": "Late Mentor",
        "contacts-0-email": "late.mentor@example.test",
    }


def _field_for_soccer_only(world):
    # The field form (#377) also sets the field's leagues: drop RL, keep SO.
    field = world.field
    return {
        "name": field.name,
        "short_name": field.short_name,
        "scope": "listed",
        "leagues": [world.league["soccer"].pk],
    }


def _referees_needed(world):
    # "Place without referees" (#376) sets the stage's referees per match to 0.
    from soccer.models import SoccerStageConfig

    SoccerStageConfig.objects.filter(stage__league__tournament=world.tournament).update(
        referees_per_match=None
    )
    return {"action": "without_referees"}


def _seed_one_entry(world):
    """The inline group / seed form of the soccer stage, with the first team's seed changed."""
    from core.models import StageEntry

    stage = world.stage["soccer"]
    with unlogged_writes("test data: unfrozen, unseeded entries"):
        StageEntry.objects.filter(stage=stage).update(frozen_at=None, seed=None, group=None)
    entries = list(stage.entries.order_by("pk"))
    body = {
        "form-TOTAL_FORMS": str(len(entries)),
        "form-INITIAL_FORMS": str(len(entries)),
        "form-MIN_NUM_FORMS": "0",
        "form-MAX_NUM_FORMS": "1000",
    }
    for i, entry in enumerate(entries):
        body[f"form-{i}-id"] = str(entry.pk)
        body[f"form-{i}-group"] = ""
        body[f"form-{i}-seed"] = "1" if i == 0 else ""
        body[f"form-{i}-orig_group"] = ""
        body[f"form-{i}-orig_seed"] = ""
    return body


def _reset_to_source(world):
    """The world's first stage has no fixtures and misses one league team: Reset adds it."""
    from core.models import StageEntry
    from core.tests.factories import TeamFactory

    stage = world.stage["soccer"]
    with unlogged_writes("test data: an unfrozen stage without fixtures"):
        stage.matches.all().delete()
        StageEntry.objects.filter(stage=stage).update(frozen_at=None)
    TeamFactory(league=stage.league)
    return {}


def _generate_fixtures(world):
    """The world's soccer stage without fixtures: Generate commits the previewed plan."""
    from core.models import StageEntry

    stage = world.stage["soccer"]
    with unlogged_writes("test data: an unfrozen stage without fixtures"):
        stage.matches.all().delete()
        StageEntry.objects.filter(stage=stage).update(frozen_at=None)
    from soccer.fixtures import plan_fixtures

    return {"fingerprint": plan_fixtures(stage).fingerprint()}


# route -> (body for the world, built before the snapshot; extra client kwargs)
def _a_painted_range(world):
    from core.calendar.availability import digest

    return {
        "fields": [world.field.pk],
        "mode": "available",
        "dates": [world.tournament.start_date.isoformat()],
        "start": "20:00",
        "end": "21:00",
        "digests": json.dumps({str(world.field.pk): digest(world.field.availability.all())}),
    }


VALID_WRITES = {
    "tournament:stage_generate_fixtures_confirm": (_generate_fixtures, {}),
    "tournament:entry_populate_from_source": (_reset_to_source, {}),
    "tournament:calendar_paint": (_a_painted_range, {}),
    "tournament:entry_bulk_update": (_seed_one_entry, {}),
    "tournament:stage_autoplace_confirm": (_referees_needed, {}),
    "tournament:team_create": (_team_with_a_contact, {}),
    "tournament:field_edit": (_field_for_soccer_only, {}),
    "tournament:field_edit_all": (_field_for_soccer_only, {}),
    "tournament:mail_compose": (lambda w: _mail_to_a_mentor(w), {}),
    "tournament:team_follow": (_follow_a_team, {}),
    "tournament:my_notifications": (lambda w: _host_is_a_contact(w), {}),
    "tournament:notification_settings": (
        lambda w: {"reminders_enabled": "on", "batch_minutes": "10"},
        {},
    ),
    "soccer:match_result_json": (
        lambda w: {"home_goals": 1, "away_goals": 0, "version": w.match.version},
        {"content_type": "application/json"},
    ),
    "inspection:photo_upload": (lambda w: {"image": _png()}, {}),
    "soccer:robot_module_register": (
        lambda w: {"mac_address": "11:22:33:44:55:66"},
        {},
    ),
    # A fresh team: the world's referee is assigned against the world's match teams.
    "tournament:referee_conflict_create": (
        lambda w: {
            "teams": [TeamFactory(league=w.referee_conflict.team.league).pk],
            "reason": "Coaches this team",
        },
        {},
    ),
}


@pytest.mark.parametrize("name", list(VALID_WRITES))
def test_a_valid_write_is_refused_when_archived_and_lands_when_live(name, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    world = build_world(False)
    route = next(r for r in TOURNAMENT_ROUTES if r.name == name)
    url = url_for(route, route_kwargs(route, world, route.sports[0]))
    body, extra = VALID_WRITES[name]
    client = new_client("host", world)

    set_archived(world.tournament, True)
    data = body(world)
    snapshot = Snapshot(tmp_path)
    response = request(client, "post", url, data, **extra)
    assert response.status_code == 423
    assert snapshot.changes() == []

    set_archived(world.tournament, False)
    data = body(world)
    snapshot = Snapshot(tmp_path)
    response = request(client, "post", url, data, **extra)
    assert response.status_code < 400, crash_note(client, response) or response.status_code
    assert snapshot.changes(), f"the live {name} POST wrote nothing; the 423 above proves nothing"


# ---------------------------------------------------------------------------
# Public pages with a write: the view's own permission check comes before the lock
# ---------------------------------------------------------------------------

# Writes open to every visitor on purpose: following a team is the feature. Their archived
# answer (423, nothing written) is tested in test_notifications_follow.py.
_OPEN_TO_VISITORS = {"tournament:team_follow"}
# A page that is a form for its writer: an empty POST is a validation error, not a redirect.
_FORM_PAGES = {"tournament:referee_detail"}

# An empty POST to these answers with the form's own 400 instead of a redirect: the page is the
# edit form of the field (DET-1).
_EMPTY_POST_OK = {"tournament:field_detail": 400, "tournament:field_detail_all": 400}

_PUBLIC_WRITES = sorted(
    r.name
    for r in TOURNAMENT_ROUTES
    if issubclass(r.view, PublicOrMemberMixin)
    and unsafe_methods(r.view)
    and r.name not in _OPEN_TO_VISITORS
)


@pytest.mark.parametrize("name", _PUBLIC_WRITES)
@pytest.mark.parametrize("public", [True, False], ids=["public", "private"])
def test_a_public_write_keeps_its_403_when_archived(name, public, settings, tmp_path):
    """A visitor (or a member) without the role gets the page's 403, archived or not; the
    authorised writer gets 423 only when archived. Pages closed to the public answer a visitor
    with a 404 before any of this, so a member without the role is the one refused there."""
    settings.MEDIA_ROOT = tmp_path
    world = build_world(public)
    route = next(r for r in TOURNAMENT_ROUTES if r.name == name)
    url = url_for(route, route_kwargs(route, world, route.sports[0]))
    # A member without the role, of the route's own sport where it has one: another sport's
    # staff are the public on league pages (404), so they could not reach the page's own 403.
    member = {"soccer": "soccer.inspector", "onstage": "onstage.judge"}.get(
        route.sports[0], "rescue.judge"
    )
    visitor = new_client("anon" if public and name in PUBLIC else member, world)
    writer = new_client("host", world)

    for archived in (False, True):
        set_archived(world.tournament, archived)
        snapshot = Snapshot(tmp_path)
        assert request(visitor, "post", url).status_code == 403
        assert snapshot.changes() == []
        expected = 400 if name in _FORM_PAGES else _EMPTY_POST_OK.get(name, 302)
        assert request(writer, "post", url).status_code == (423 if archived else expected)
