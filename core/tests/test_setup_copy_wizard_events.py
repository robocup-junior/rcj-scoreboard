"""Team-free ceremony, award and briefing setup survives a next-year copy."""

import datetime as dt
from zoneinfo import ZoneInfo

import pytest

from core.fields.locations import room
from core.setup import breaks as breaks_setup
from core.setup.copy_tournament import copy_setup
from core.team_events.writes import publish_events, save_team_event
from core.tests.factories import LeagueFactory, TournamentFactory
from tests.helpers import scope_audience

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


def test_real_setup_event_kinds_keep_their_edited_times_and_lengths():
    """Slow: the setup creates and publishes five kinds of event, then copies them all."""

    source = TournamentFactory(
        start_date=dt.date(2030, 6, 1), end_date=dt.date(2030, 6, 2), timezone="UTC"
    )
    target = TournamentFactory(
        start_date=dt.date(2031, 7, 8), end_date=dt.date(2031, 7, 9), timezone="Europe/Bratislava"
    )
    LeagueFactory(tournament=source, league_type="soccer")
    lines = ["opening", "award", "briefing-soccer", "lunch"]
    made, errors = breaks_setup.create(
        source, dict.fromkeys(lines, "10:15"), dict.fromkeys(lines, "45"), confirm=True
    )
    assert not errors and made
    # Older setup wizards created a separate closing ceremony; copies must retain it.
    starts = dt.datetime.combine(source.end_date, dt.time(10, 15), dt.UTC)
    made.append(
        save_team_event(
            source,
            {
                "name": "Closing ceremony",
                "kind": "ceremony",
                "starts_at": starts,
                "ends_at": starts + dt.timedelta(minutes=45),
                "audience": scope_audience(),
            },
            confirm=True,
        )
    )
    for event in made:
        event.fields.add(room(source, "Main hall"))
    publish_events(source, [e for e in made if e.kind != "lunch"])
    report = copy_setup(source, target)

    def key(event, tournament, tz):
        return (
            event.name,
            event.kind,
            (event.starts_at.astimezone(tz).date() - tournament.start_date).days,
        )

    copies = {
        key(c, target, ZoneInfo(target.timezone)): c
        for c in target.team_events.order_by("starts_at")
    }
    assert len(copies) == len(made)
    for old in made:
        new = copies[key(old, source, dt.UTC)]
        start = new.starts_at.astimezone(ZoneInfo(target.timezone))
        assert start.time() == dt.time(10, 15), old.name
        assert new.ends_at - new.starts_at == dt.timedelta(minutes=45), old.name
        assert new.is_draft and new.published_snapshot is None, old.name
        assert (
            not new.teams.exists()
            and not new.staff_referees.exists()
            and not new.staff_users.exists()
        ), old.name
    assert report.counts["Avoid calendar items"] == len(made)
