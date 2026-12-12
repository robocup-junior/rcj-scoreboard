"""Calendar write regression using the ordinary scheduling paths."""

import pytest
from django.core import signing

from soccer.schedule import ripple
from soccer.tests.calendar_moves_helpers import api, post, shift_body
from soccer.tests.calendar_moves_helpers import w as w
from soccer.tests.scheduling_helpers import at, open_field, scheduled_match
from soccer.tests.team_event_scheduling_helpers import event

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    "disturbance",
    [
        "new_collision",
        "new_same_kind",
        "watched_version",
        "new_event",
        "renamed_event",
        "tampered_token",
        "legacy_token",
        "changed_minutes",
        "unchanged",
    ],
)
def test_selection_shift_only_accepts_the_original_confirmed_preview(host_client, w, disturbance):
    url = api("calendar_shift", w.t)
    payload = shift_body(w, [w.m], 50)
    if disturbance in ("new_event", "renamed_event"):
        original_event = event(
            w.t, (9, 50), (10, 15), teams=[w.m.home_team], name="First interview"
        )
    asked = post(host_client, url, payload)
    assert asked.status_code == 409 and asked.json()["strong"]
    if disturbance == "new_collision":
        scheduled_match(w.stage, sequence=4, code="new-clash", start=at(w.t, 9, 50), field=w.f2)
    elif disturbance == "new_same_kind":
        scheduled_match(
            w.stage,
            sequence=4,
            code="new-clash",
            start=at(w.t, 9, 50),
            field=open_field(w.t),
            home_team=w.m.home_team,
        )
    elif disturbance == "watched_version":
        w.x.version += 1
        w.x.save(update_fields=["version"])
    elif disturbance == "new_event":
        event(w.t, (9, 50), (10, 15), teams=[w.m.home_team], name="Second interview")
    elif disturbance == "renamed_event":
        original_event.name = "Renamed interview"
        original_event.save(update_fields=["name"])
    token = asked.json().get("token", "")
    if disturbance == "tampered_token":
        token += "not-the-original-token"
    elif disturbance == "legacy_token":
        legacy = ripple.load_token(token)
        legacy.pop("warnings", None)
        token = signing.dumps(legacy, salt=ripple.TOKEN_SALT)
    elif disturbance == "changed_minutes":
        payload["minutes"] = 75
    confirmed = post(
        host_client,
        url,
        {
            **payload,
            "confirm": {"shift": True, "strong": True, "published": True, "token": token},
        },
    )
    w.m.refresh_from_db()
    if disturbance == "unchanged":
        assert confirmed.status_code == 200 and w.m.scheduled_start == at(w.t, 9, 50)
    else:
        assert confirmed.status_code != 200, confirmed.content
        assert w.m.scheduled_start == at(w.t, 9)
