"""Public tournament-wide schedule: filters, day grouping, privacy and query count."""

import datetime as dt
import re
import zoneinfo

import pytest
from django.urls import reverse

from core.tests.factories import FieldFactory, LeagueFactory, StageFactory
from soccer.tests.factories import (
    MatchFactory,
)

pytestmark = pytest.mark.django_db

AUCKLAND = zoneinfo.ZoneInfo("Pacific/Auckland")


def schedule_url(tournament, **params):
    url = reverse("soccer:schedule", kwargs={"slug": tournament.slug})
    if params:
        url += "?" + "&".join(f"{k}={v}" for k, v in params.items())
    return url


def get_html(client, url):
    response = client.get(url)
    assert response.status_code == 200
    return response.content.decode()


def local(day, hour, minute=0):
    return dt.datetime(2026, 6, day, hour, minute, tzinfo=AUCKLAND)


def _auckland(public_tournament):
    public_tournament.timezone = "Pacific/Auckland"
    public_tournament.save(update_fields=["timezone"])
    return public_tournament


@pytest.fixture
def auckland(public_tournament):
    return _auckland(public_tournament)


@pytest.mark.audit_unlogged("test setup: an invalid zone the form would reject")
def test_invalid_tournament_timezone_falls_back_to_utc(client, public_tournament, stage):
    type(public_tournament).objects.filter(pk=public_tournament.pk).update(
        timezone="Not/A/Real/Zone"
    )
    MatchFactory(
        stage=stage, code="IR-UTC", scheduled_start=dt.datetime(2026, 6, 12, 9, tzinfo=dt.UTC)
    )
    html = get_html(client, schedule_url(public_tournament))
    assert "IR-UTC" in html and "09:00" in html


def test_schedule_filters(client, client_for, auckland, stage):
    """One world of four matches in two leagues and two fields; each filter is a request."""
    vis = StageFactory(league=LeagueFactory(tournament=auckland, abbrev="VIS"))
    f1 = FieldFactory(tournament=auckland, name="Field 01", short_name="F01")
    f2 = FieldFactory(tournament=auckland, name="Field 02", short_name="F02")
    MatchFactory(stage=stage, code="IR-D1", scheduled_start=local(12, 9), field=f1)
    MatchFactory(stage=stage, code="IR-D2", scheduled_start=local(13, 9), field=f2)
    MatchFactory(stage=vis, code="VIS-D1", scheduled_start=local(12, 10), field=f2)
    MatchFactory(stage=vis, code="VIS-TBD", scheduled_start=None)
    codes = ("IR-D1", "IR-D2", "VIS-D1", "VIS-TBD")

    def shown(client, url):
        html = get_html(client, url)
        return {code for code in codes if code in html}

    assert shown(client, schedule_url(auckland, league="VIS")) == {"VIS-D1", "VIS-TBD"}
    assert shown(client, schedule_url(auckland, field=f2.pk)) == {"IR-D2", "VIS-D1"}
    # The day follows the tournament's time zone.
    assert shown(client, schedule_url(auckland, date="2026-06-12")) == {"IR-D1", "VIS-D1"}
    url = schedule_url(auckland, league="IR", date="2026-06-13", field=f2.pk)
    assert shown(client, url) == {"IR-D2"}
    for params in [{"date": "junk"}, {"field": "x"}, {"date": "all"}, {"date": "9999-12-31"}]:
        assert shown(client, schedule_url(auckland, **params)) == set(codes), params
    html = get_html(client, schedule_url(auckland, league="VIS", date="2026-06-13"))
    assert "No matches match these filters." in html
    # The bar counts, and remembers a member's choice only.
    html = get_html(client, schedule_url(auckland, league="VIS"))
    assert "2 of 4 matches" in html and "Clear filters" in html
    assert shown(client, schedule_url(auckland)) == set(codes)
    viewer = client_for("viewer")
    get_html(viewer, schedule_url(auckland, league="VIS"))
    html = get_html(viewer, schedule_url(auckland))
    assert "Showing your saved filter" in html
    assert {code for code in codes if code in html} == {"VIS-D1", "VIS-TBD"}
    # The pick lists tick the active options.
    html = get_html(client, schedule_url(auckland, league="VIS", date="2026-06-13", field=f1.pk))

    def ticked(name, value):
        tag = re.search(rf'<input[^>]*name="{name}"[^>]*value="{value}"[^>]*>', html)
        assert tag, (name, value)
        return " checked" in tag.group(0)

    assert ticked("league", "VIS") and not ticked("league", auckland.leagues.first().abbrev)
    assert ticked("field", f1.pk) and not ticked("field", f2.pk)
    assert re.search(r'<input[^>]*name="date"[^>]*value="2026-06-13"', html)
    # Several leagues and fields combine.
    assert shown(client, schedule_url(auckland) + f"?field={f1.pk}&field={f2.pk}&league=VIS") == {
        "VIS-D1"
    }
    ir = auckland.leagues.exclude(abbrev="VIS").get().abbrev
    assert shown(client, schedule_url(auckland) + f"?league={ir}&league=VIS&field={f2.pk}") == {
        "IR-D2",
        "VIS-D1",
    }


# --- Publishing (soccer.publish.snapshot): the public sees published matches, as published ----------
