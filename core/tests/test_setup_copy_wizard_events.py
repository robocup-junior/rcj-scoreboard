"""Team-free ceremony, award and briefing setup survives a next-year copy."""

import datetime as dt
from zoneinfo import ZoneInfo

import pytest

from core.fields.locations import room
from core.setup import breaks as breaks_setup
from core.setup.copy_tournament import copy_setup
from core.team_events.service import publish_events, save_team_event
from core.tests.factories import LeagueFactory, TournamentFactory

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("line", ["opening", "closing", "award", "briefing-soccer", "lunch"])
def test_real_setup_event_kinds_keep_their_edited_times_and_lengths(line):
    source = TournamentFactory(
        start_date=dt.date(2030, 6, 1), end_date=dt.date(2030, 6, 2), timezone="UTC"
    )
    target = TournamentFactory(
        start_date=dt.date(2031, 7, 8), end_date=dt.date(2031, 7, 9), timezone="Europe/Bratislava"
    )
    LeagueFactory(tournament=source, league_type="soccer")
    if line == "closing":
        # Older setup wizards created a separate closing ceremony; copies must retain it.
        starts = dt.datetime.combine(source.end_date, dt.time(10, 15), dt.UTC)
        made = [
            save_team_event(
                source,
                {
                    "name": "Closing ceremony",
                    "kind": "ceremony",
                    "starts_at": starts,
                    "ends_at": starts + dt.timedelta(minutes=45),
                },
                confirm=True,
            )
        ]
    else:
        made, errors = breaks_setup.create(source, {line: "10:15"}, {line: "45"}, confirm=True)
        assert not errors and made
    for event in made:
        event.fields.add(room(source, "Main hall"))
    if line != "lunch":
        publish_events(source, made)
    report = copy_setup(source, target)
    copied = list(target.team_events.order_by("starts_at"))
    assert len(copied) == len(made)
    for old, new in zip(made, copied, strict=True):
        start = new.starts_at.astimezone(ZoneInfo(target.timezone))
        assert (new.name, new.kind) == (old.name, old.kind)
        assert (start.date() - target.start_date).days == (
            old.starts_at.date() - source.start_date
        ).days
        assert start.time() == dt.time(10, 15)
        assert new.ends_at - new.starts_at == dt.timedelta(minutes=45)
        assert new.is_draft and new.published_snapshot is None
        assert (
            not new.teams.exists()
            and not new.staff_referees.exists()
            and not new.staff_users.exists()
        )
    assert report.counts["Avoid calendar items"] == len(made)
