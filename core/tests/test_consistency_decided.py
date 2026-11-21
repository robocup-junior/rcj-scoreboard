"""Consistency fixes that carry out earlier decisions (2026-11-06): tournament time zone on every
tournament page, several Event categories, in-page confirmations that name their action."""

import datetime
import json
import re

import pytest
from django.urls import reverse

from core import audience as aud
from core.models import TeamEvent
from core.team_events import save_team_event
from tests.helpers import as_edit_event

pytestmark = pytest.mark.django_db


def test_mail_detail_shows_the_tournament_time_zone_not_utc(host_client, tournament):
    from core.tests.factories import OutboundEmailFactory

    tournament.timezone = "Asia/Tokyo"  # UTC+9, no daylight saving
    tournament.save(update_fields=["timezone"])
    row = OutboundEmailFactory(tournament=tournament)
    type(row).objects.filter(pk=row.pk).update(
        created_at=datetime.datetime(2027, 4, 9, 20, 30, tzinfo=datetime.UTC)
    )
    url = reverse("tournament:mail_detail", kwargs={"slug": tournament.slug, "pk": row.pk})
    html = host_client.get(url).content.decode()
    assert "2027-04-10 05:30" in html
    assert "2027-04-09 20:30" not in html


def test_event_form_offers_the_categories_as_a_pick_list(host_client, tournament):
    page = host_client.get(
        reverse("tournament:team_event_create", kwargs={"slug": tournament.slug})
    )
    html = page.content.decode()
    assert len(re.findall(r'type="checkbox"[^>]*name="categories"', html)) >= 2
    assert 'name="kind"' not in html


def test_an_event_keeps_several_categories(host_client, tournament):
    from core.tests.factories import LeagueFactory, TeamFactory

    league = LeagueFactory(tournament=tournament, league_type="soccer", abbrev="SE")
    TeamFactory(league=league)
    tz = datetime.UTC
    start = datetime.datetime.combine(tournament.start_date, datetime.time(8, 0), tzinfo=tz)
    event = save_team_event(
        tournament,
        {
            "name": "Opening",
            "kind": "briefing",
            "starts_at": start,
            "ends_at": start + datetime.timedelta(minutes=30),
            "place": "Hall",
            "audience": aud.from_values([f"l:teams:{league.pk}", "s:referees:soccer"], tournament),
        },
        confirm=True,
    )
    url = reverse("tournament:team_event_edit", kwargs={"slug": tournament.slug, "pk": event.pk})
    page = host_client.get(url)
    items = json.loads(page.context["form"]["items_json"].value())
    data = {
        "name": "Opening",
        "categories": ["briefing", "ceremony"],
        "place": "Hall",
        "audience": aud.to_values(TeamEvent.objects.get(pk=event.pk).audience),
        "public_present": "1",
        "scheduling": "",
        "starts_at": items[0]["start"],
        "ends_at": items[0]["end"],
    }
    response = host_client.post(url, as_edit_event(data))
    assert response.status_code == 302, response.context["form"].errors
    event.refresh_from_db()
    if response.status_code == 302:
        assert event.categories == ["briefing", "ceremony"]
        assert event.kind == "briefing"


def test_join_and_referee_forms_use_the_pick_list():
    from core.forms.join import VolunteerForm
    from core.forms.referee import RefereeForm
    from core.widgets import PickList

    assert isinstance(RefereeForm.base_fields["leagues"].widget, PickList)
    assert isinstance(RefereeForm.base_fields["wanted_leagues"].widget, PickList)
    assert isinstance(VolunteerForm.base_fields["wanted_leagues"].widget, PickList)
    assert isinstance(VolunteerForm.base_fields["days_available"].widget, PickList)


def test_confirm_buttons_name_their_action():
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    js = (root / "static/js/confirm_forms.js").read_text()
    assert "data-confirm-label" in js and "yesLabel" in js
    for rel in ("static/js", "templates"):
        for path in (root / rel).rglob("*"):
            if (
                "rescue" in path.name
                or "rescue" in path.parts
                or path.suffix not in (".js", ".html")
            ):
                continue
            text = path.read_text()
            assert "window.confirm(" not in text and "window.alert(" not in text, path
            assert 'onsubmit="return confirm(' not in text, path
            for m in re.finditer(r'<form[^>]*data-confirm="', text):
                assert "data-confirm-label" in text[max(0, m.start() - 400) : m.end() + 400], path


def test_one_join_link_editor_and_one_copy_button():
    from pathlib import Path

    root = Path(__file__).resolve().parents[2] / "templates"
    # Join links are edited on the People Join links page only; Referees links there.
    assert "join/_link_fields.html" not in (root / "referee/list.html").read_text()
    # The Join links page shows one link (QR code, copy button) per edit page.
    assert 'include "join/_join_link.html"' in (root / "people/join_link_edit.html").read_text()
    for path in root.rglob("*.html"):
        if "rescue" not in path.parts:
            assert 'onclick="navigator.clipboard' not in path.read_text(), path
