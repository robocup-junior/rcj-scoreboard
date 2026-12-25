"""Shared rows, header and fixtures for the referee import parser tests."""

import datetime
import io
import zoneinfo

import pytest

from core.tests.factories import LeagueFactory
from soccer.referees.csv_import import (
    COLUMNS,
    parse_referee_file,
)

# The layout most tests write their rows in; the newer columns have tests of their own.
LATER_COLUMNS = ("past_events", "organizations", "regions", "login_email", "notify_consent")
HEADER = ",".join(c for c in COLUMNS if c not in LATER_COLUMNS)


def _csv(*rows: str, header: str = HEADER) -> io.BytesIO:
    return io.BytesIO((header + "\n" + "".join(f"{row}\n" for row in rows)).encode())


def _parse(tournament, *rows: str, header: str = HEADER, filename: str = "refs.csv"):
    return parse_referee_file(_csv(*rows, header=header), filename, tournament)


def _day(tournament, offset=0) -> str:
    return (tournament.start_date + datetime.timedelta(days=offset)).isoformat()


def _tz(tournament):
    return zoneinfo.ZoneInfo(tournament.timezone)


@pytest.fixture
def vis(tournament):
    return LeagueFactory(tournament=tournament, abbrev="VIS", name="Vision")
