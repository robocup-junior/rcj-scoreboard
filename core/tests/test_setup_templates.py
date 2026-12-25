"""The setup template (#310 W1): applying its defaults to a new tournament."""

import datetime

import pytest
from auditlog.models import LogEntry

from core.setup.apply_template import apply_template
from core.tests.factories import TournamentFactory


@pytest.mark.django_db
class TestApply:
    @pytest.mark.sweep
    def test_sets_the_tournament_level_defaults_and_records_the_template(self):
        tournament = TournamentFactory()
        apply_template(tournament)
        tournament.refresh_from_db()
        assert tournament.setup_template == "rcj-standard@1"
        assert (tournament.day_starts_at, tournament.day_ends_at) == (
            datetime.time(9),
            datetime.time(17),
        )
        schedule = tournament.schedule_template
        schedule.refresh_from_db()
        assert schedule.default_match_duration == datetime.timedelta(minutes=40)
        assert (schedule.grid_anchor, schedule.referees_per_match) == (datetime.time(9), 1)

    @pytest.mark.sweep
    def test_hours_the_host_typed_are_kept(self):
        tournament = TournamentFactory(
            day_starts_at=datetime.time(8), day_ends_at=datetime.time(12)
        )
        apply_template(tournament, keep_hours=True)
        tournament.refresh_from_db()
        assert tournament.day_starts_at == datetime.time(8)
        assert tournament.setup_template == "rcj-standard@1"

    @pytest.mark.sweep
    def test_the_change_log_names_the_template(self):
        tournament = TournamentFactory()
        last = LogEntry.objects.latest("pk").pk
        apply_template(tournament)
        entries = LogEntry.objects.filter(pk__gt=last)
        assert entries
        assert {e.additional_data["template"] for e in entries} == {"rcj-standard@1"}
        assert all(e.additional_data["tournament_id"] == tournament.pk for e in entries)

    @pytest.mark.sweep
    def test_existing_tournaments_have_no_template(self):
        assert TournamentFactory().setup_template == ""
