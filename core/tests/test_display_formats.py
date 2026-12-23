"""Dates and times a template prints without an explicit format: month names, a 24-hour clock,
and the zone after the time (#369)."""

import datetime
from zoneinfo import ZoneInfo

import pytest
from django.template import Context, Template
from django.utils import timezone

pytestmark = pytest.mark.sweep


def _render(source, **context):
    return Template(source).render(Context(context))


def test_a_bare_datetime_shows_a_24_hour_clock_and_its_zone():
    moment = datetime.datetime(2026, 10, 23, 18, 49, tzinfo=datetime.UTC)
    with timezone.override(ZoneInfo("Europe/Berlin")):
        assert _render("{{ moment }}", moment=moment) == "23 Oct 2026 20:49 CEST"
        assert _render('{{ moment|date:"SHORT_DATETIME_FORMAT" }}', moment=moment) == (
            "23 Oct 2026 20:49 CEST"
        )
    assert _render("{{ moment }}", moment=moment) == "23 Oct 2026 18:49 UTC"


def test_a_bare_date_and_time_keep_month_names_and_the_24_hour_clock():
    assert _render("{{ day }}", day=datetime.date(2026, 10, 23)) == "23 Oct 2026"
    assert _render("{{ at }}", at=datetime.time(18, 49)) == "18:49"
