"""The archive lock against real writes, and the public pages' own write check."""

from __future__ import annotations

import json
from io import BytesIO

import pytest
from django.contrib.auth import get_user
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from PIL import Image

from core.ical.models import CalendarExportLink
from core.mail.models import Mailing
from core.models import NotificationOptIn, NotificationSettings, OutboundEmail, TodoDismissal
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
from core.tests.factories import LeagueFactory, TeamFactory
from soccer.models import Referee
from soccer.tests.factories import RefereeFactory
from tests.audit_guard import unlogged_writes
from tests.helpers import stage_entry_tokens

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
    return {
        "audience": [f"t:{team.pk}"],
        "teams": [team.pk],
        "subject": "Hello",
        "html_body": "<p>Hi</p>",
        "plain_body": "",
    }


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


def _field_for_any_league(world):
    # The Fields & rooms panel (#377) also sets the field's leagues: from SO only to any league.
    field = world.field
    return {
        "action": "save",
        "pk": field.pk,
        "name": field.name,
        "short_name": field.short_name,
        "table_type": field.table_type,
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
    opened = stage_entry_tokens(entries)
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
        body[f"form-{i}-token"] = opened[entry]
    return body


def _reset_to_source(world):
    """The world's first stage has no fixtures and misses one league team: Reset adds it."""
    from core.models import StageEntry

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
    from soccer.fixtures.generate import review_fixtures

    return {"fingerprint": review_fixtures(stage).proposal.fingerprint()}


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
    "tournament:locations": (_field_for_any_league, {}),
    "tournament:locations_add": (
        lambda w: {"group": "soccer", "table_type": "1v1", "prefix": "Late", "count": "1"},
        {},
    ),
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


def test_a_view_with_its_own_post_refuses_an_archive_after_dispatchs_check(
    host_client, tournament, monkeypatch
):
    """The archive commits between dispatch's check and the write. ``TournamentLockedPostMixin``
    sees it on the locked row, but only for a view that calls its method ``locked_post``."""
    user = get_user(host_client)
    leagues = [LeagueFactory(tournament=tournament, abbrev=f"L{n}") for n in range(3)]
    drafts = Mailing.objects.filter(tournament=tournament)
    draft = drafts.create(tournament=tournament, subject="Draft", status="draft")
    mails = OutboundEmail.objects.filter(tournament=tournament)
    waiting = mails.create(tournament=tournament, to_email="w@example.test", status="queued")
    NotificationSettings.objects.update_or_create(tournament=tournament, defaults={"enabled": True})
    optins = NotificationOptIn.objects.filter(tournament=tournament)
    optins.create(tournament=tournament, email="new@example.test", source="host")
    TeamFactory(league=leagues[0]).contacts.create(email=user.email, kind="mentor")
    links = CalendarExportLink.objects.filter(tournament=tournament)
    rotated, revoked = (
        links.create(tournament=tournament, scope="league", league=league) for league in leagues[:2]
    )
    referees = Referee.objects.filter(tournament=tournament)
    referee = RefereeFactory(tournament=tournament, person__user=user)
    dismissals = TodoDismissal.objects.filter(tournament=tournament)
    dismissed, open_item = (f"league:{league.pk}:teams" for league in leagues[1:])
    dismissals.create(tournament=tournament, key=dismissed)
    drop = {"row": f"mail-{waiting.pk}", "do": "dont_send"}
    writes = [  # route, its pk, the POST, the rows it would change
        ("mail_draft_delete", draft.pk, {}, drafts),
        ("mail_outgoing_action", None, drop, mails),
        ("notification_welcome", None, {"confirm": "1"}, mails),
        ("my_notifications", None, {"action": "on"}, optins),
        ("ical_link_create", None, {"scope": "event"}, links),
        ("ical_link_rotate", rotated.pk, {}, links),
        ("ical_link_revoke", revoked.pk, {}, links),
        ("my_matches_calendar", None, {"action": "create"}, links),
        ("referee_past_events", referee.pk, {"past_events": "4"}, referees),
        ("todo_dismiss", None, {"key": open_item}, dismissals),
        ("todo_restore", None, {"key": dismissed}, dismissals),
    ]
    monkeypatch.setattr("core.mixins.archive_lock", lambda *args, **kwargs: None)
    set_archived(tournament, True)
    for name, pk, data, rows in writes:
        kwargs = {"slug": tournament.slug, **({"pk": pk} if pk else {})}
        before = list(rows.order_by("pk").values())
        response = host_client.post(reverse(f"tournament:{name}", kwargs=kwargs), data)
        assert response.status_code == 423, name
        assert list(rows.order_by("pk").values()) == before, name


def test_team_badges_still_print_on_an_archived_tournament(settings, tmp_path):
    """The one POST of a public page that the lock lets through: it changes no data."""
    settings.MEDIA_ROOT = tmp_path
    world = build_world(True)
    url = reverse("tournament:team_badges_pdf", kwargs={"slug": world.tournament.slug})
    writer = new_client("host", world)
    set_archived(world.tournament, True)
    snapshot = Snapshot(tmp_path)
    size = {"badge_width": "90", "badge_height": "55", "one_per_page": "on"}
    response = request(writer, "post", url, {"picks": f"t{world.team['soccer'].pk}", **size})
    assert response.status_code == 200
    assert response["Content-Type"] == "application/pdf"
    assert snapshot.changes() == []
