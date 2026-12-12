"""Layout of the public venue screen on a 16:9 TV and a phone."""

import datetime

from django.urls import reverse

from core.models import TeamEvent, tournament_tz
from core.tests.factories import FieldFactory


def test_group_interviews_leave_the_schedule_qr_in_view(page, public_tournament):
    """A real browser measures wrapping of long group titles at the two viewport sizes."""
    t = public_tournament
    start = datetime.datetime.combine(t.start_date, datetime.time(10), tzinfo=tournament_tz(t))
    for n in range(5):
        interview = TeamEvent.objects.create(
            tournament=t,
            kind="interview",
            name=f"Group {n}: Solar Racing, Lightning Bolts, Jumping Jacks, Circuit Breakers, Atlas",
            starts_at=start,
            ends_at=start + datetime.timedelta(minutes=20),
            public=True,
            published_at=start,
        )
        interview.fields.add(FieldFactory(tournament=t, group="room", name=f"Room {n}"))
    page.set_viewport_size({"width": 1280, "height": 720})
    page.goto(reverse("tournament:venue_screen", args=[t.slug]))
    page.locator("ol li").first.wait_for()
    qr = page.locator("footer svg").bounding_box()
    assert qr["y"] + qr["height"] <= 720
    page.set_viewport_size({"width": 375, "height": 812})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
