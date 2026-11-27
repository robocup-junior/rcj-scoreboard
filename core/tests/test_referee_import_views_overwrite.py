"""Referee import views: overwrite scope, rollback, audit trail, access and preview details."""

import datetime
import zoneinfo
from decimal import Decimal

import pytest
from auditlog.models import LogEntry

from core.referees.csv_import import LEGACY_POSITION_WARNING
from core.tests.factories import TeamFactory
from core.tests.referee_import_views_helpers import (
    _confirm,
    _day,
    _existing_mia,
    _flash,
    _logged_since,
    _stash_key,
    _upload,
    _url,
)
from core.tests.referee_import_views_helpers import client_as as client_as
from core.tests.referee_import_views_helpers import vis as vis
from soccer.models import Referee, RefereeAvailability
from soccer.tests.factories import (
    RefereeAvailabilityFactory,
    RefereeFactory,
    RefereeLeagueEligibilityFactory,
    RefereeTeamConflictFactory,
)
from tests.helpers import assert_access

pytestmark = pytest.mark.django_db


# --- overwrite scope, rollback, local time, audit trail, access ---------------------------


def _berlin(tournament):
    """The demo tournament's zone and dates (no clock change inside them)."""
    tournament.timezone = "Europe/Berlin"
    tournament.start_date = datetime.date(2027, 3, 3)
    tournament.end_date = datetime.date(2027, 3, 7)
    tournament.save()


def _state(referee):
    """Everything an import may touch on one referee, as plain values."""
    referee.refresh_from_db()
    referee.person.refresh_from_db()
    return (
        referee.person.first_name,
        referee.person.last_name,
        referee.active,
        referee.experience_level,
        referee.past_events,
        referee.person.notes,
        sorted(referee.league_eligibilities.values_list("pk", "league_id")),
        sorted(referee.availability.values_list("pk", "starts_at", "ends_at")),
        sorted(referee.conflicts.values_list("pk", "team_id")),
    )


def test_overwrite_changes_only_the_confirmed_referee(host_client, tournament, league, vis):
    mia = _existing_mia(tournament, league, vis)
    tim = RefereeFactory(
        tournament=tournament,
        person__first_name="Tim",
        person__last_name="Roth",
        experience_level=2,
    )
    RefereeLeagueEligibilityFactory(referee=tim, league=league)
    RefereeAvailabilityFactory(referee=tim)
    RefereeTeamConflictFactory(referee=tim, team=TeamFactory(league=league, name="Robonauts"))
    ana = RefereeFactory(
        tournament=tournament,
        person__first_name="Ana",
        person__last_name="Lang",
        experience_level=4,
    )
    RefereeLeagueEligibilityFactory(referee=ana, league=league)
    tim_before, ana_before = _state(tim), _state(ana)
    before = LogEntry.objects.order_by("-pk").values_list("pk", flat=True).first()

    # Mia is overwritten, Ana is in the file unchanged, Tim is not in the file at all.
    day = _day(tournament)
    _upload(
        host_client,
        tournament,
        f'Mia,Schulz,no,3,IR,"{day} 14:00-16:00",',
        "Ana,Lang,yes,4,IR,,",
        "Neu,Ling,yes,,VIS,,",
    )
    response = _confirm(host_client, tournament, confirm_overwrite="on")
    assert "Import complete: 1 created, 1 overwritten, 1 unchanged." in _flash(response)

    assert _state(tim) == tim_before
    assert _state(ana) == ana_before
    mia.refresh_from_db()
    mia.person.refresh_from_db()
    assert (mia.active, mia.experience_level, mia.person.notes) == (False, 3, "keep me")
    # Child rows log as "<referee> ...", so this also covers Tim's and Ana's windows etc.
    logged = [e.object_repr for e in _logged_since(before)]
    assert logged
    assert not [r for r in logged if "Roth, Tim" in r or "Lang, Ana" in r]
    assert Referee.objects.filter(tournament=tournament).count() == 4


def test_failure_while_writing_commits_no_row(host_client, tournament, league, monkeypatch):
    """All or nothing at confirm too: a write that fails half way rolls back the rest."""
    from django.db import IntegrityError

    from soccer.models import RefereeTeamConflict
    from soccer.referees import assignments as assignments_module

    TeamFactory(league=league, name="Robonauts")
    calls = []

    class FlakyConflict:
        class objects:  # stands in for the model manager
            @staticmethod
            def get_or_create(**kwargs):
                calls.append(kwargs)
                if len(calls) == 2:
                    raise IntegrityError("simulated")
                return RefereeTeamConflict.objects.get_or_create(**kwargs)

    day = _day(tournament)
    _upload(
        host_client,
        tournament,
        f'Mia,Schulz,yes,1,IR,"{day} 09:00-12:00",Robonauts',
        f'Tim,Roth,yes,2,IR,"{day} 13:00-17:00",Robonauts',
    )
    before = LogEntry.objects.count()
    monkeypatch.setattr(assignments_module, "RefereeTeamConflict", FlakyConflict)

    response = _confirm(host_client, tournament)

    assert len(calls) == 2  # Mia was written in full before Tim failed
    assert any("No rows were committed" in m for m in _flash(response)), _flash(response)
    assert not Referee.objects.filter(tournament=tournament).exists()
    assert not RefereeAvailability.objects.exists()
    assert LogEntry.objects.count() == before


def test_windows_are_stored_as_the_tournaments_local_time(host_client, tournament, league):
    _berlin(tournament)
    response = _upload(
        host_client,
        tournament,
        'Mia,Schulz,yes,,IR,"2027-03-03 09:00-17:00; 2027-03-05 20:00 - 2027-03-06 02:00",',
    )
    assert "2027-03-03 09:00-17:00" in response.content.decode()
    _confirm(host_client, tournament)

    mia = Referee.objects.get(tournament=tournament, person__first_name="Mia")
    utc = datetime.UTC
    assert list(mia.availability.order_by("starts_at").values_list("starts_at", "ends_at")) == [
        (
            datetime.datetime(2027, 3, 3, 8, tzinfo=utc),
            datetime.datetime(2027, 3, 3, 16, tzinfo=utc),
        ),
        (
            datetime.datetime(2027, 3, 5, 19, tzinfo=utc),
            datetime.datetime(2027, 3, 6, 1, tzinfo=utc),
        ),
    ]
    # Read back, the same file is a no-op: the stored instants round-trip to local time.
    response = _upload(
        host_client,
        tournament,
        'Mia,Schulz,yes,,IR,"2027-03-03 09:00-17:00; 2027-03-05 20:00 - 2027-03-06 02:00",',
    )
    assert b"1 unchanged" in response.content


def test_every_written_row_is_logged_once_with_the_host_as_actor(
    host_client, host, tournament, league, vis
):
    TeamFactory(league=league, name="Robonauts")
    TeamFactory(league=vis, name="Seekers")
    eva = RefereeFactory(
        tournament=tournament,
        person__first_name="Eva",
        person__last_name="Berg",
        person__league_type="soccer",
        experience_level=2,
    )
    RefereeLeagueEligibilityFactory(referee=eva, league=league)
    before = LogEntry.objects.order_by("-pk").values_list("pk", flat=True).first()
    day = _day(tournament)
    _upload(
        host_client,
        tournament,
        # 1 referee, 2 eligibility rows, 2 windows, 2 conflicts
        f'Mia,Schulz,yes,1,"IR, VIS","{day} 09:00-12:00; {day} 13:00-17:00","Robonauts; Seekers"',
        # 1 referee, nothing else
        "Tim,Roth,no,,,,",
        # overwrite: experience 2 -> 3 and one new window; eligibility stays
        f'Eva,Berg,yes,3,IR,"{day} 10:00-11:00",',
    )
    _confirm(host_client, tournament, confirm_overwrite="on")

    entries = _logged_since(before)
    counts = {}
    for entry in entries:
        key = (entry.content_type.model, entry.action)
        counts[key] = counts.get(key, 0) + 1
    create, update = LogEntry.Action.CREATE, LogEntry.Action.UPDATE
    assert counts == {
        ("person", create): 2,
        ("referee", create): 2,
        ("referee", update): 1,
        ("refereeleagueeligibility", create): 2,
        ("refereeavailability", create): 3,
        ("refereeteamconflict", create): 2,
        # The active referees (Mia, Eva) hold the referee role; Tim is inactive.
        ("roleassignment", create): 2,
    }
    assert {e.actor_id for e in entries} == {host.pk}
    assert {e.additional_data["tournament_id"] for e in entries} == {tournament.pk}

    response = host_client.get(_url("activity", tournament))
    shown = [e.pk for e in response.context["page_obj"]]
    assert set(shown) >= {e.pk for e in entries}
    html = response.content.decode()
    for name in ("Schulz, Mia", "Roth, Tim", "Berg, Eva"):
        assert name in html


# Roles beyond the host and the committees: who else may use the import.
_MORE_IMPORT_ACCESS = {
    "viewer": 404,
    "region_admin": 200,
    "foreign_admin": 404,
    "superuser": 200,
    "inactive_host": "login",
    "soccer.inspector": 403,
    "rescue.judge": 403,
    "referee": 403,
}


@pytest.mark.parametrize("route", ["referee_import", "referee_import_template"])
def test_import_access_for_every_other_kind_of_caller(client_as, tournament, route):
    assert_access(client_as, _url(route, tournament), **_MORE_IMPORT_ACCESS)


def test_confirm_by_a_caller_without_referees_manage_writes_nothing(
    client_as, host_client, tournament, league
):
    _upload(host_client, tournament, "Mia,Schulz,yes,,IR,,")
    for role in ("viewer", "foreign_admin", "soccer.inspector", "referee"):
        client = client_as(role)
        response = client.post(_url("referee_import_confirm", tournament), {"preview_id": "x"})
        assert response.status_code == _MORE_IMPORT_ACCESS[role], role
    assert not Referee.objects.filter(tournament=tournament, person__first_name="Mia").exists()


def test_preview_shows_active_and_experience_for_every_row(host_client, tournament, league):
    RefereeFactory(
        tournament=tournament,
        person__first_name="Eva",
        person__last_name="Berg",
        experience_level=2,
    )
    response = _upload(
        host_client,
        tournament,
        "Mia,Schulz,no,2,IR,,",
        "Tim,Roth,,,IR,,",
        "Eva,Berg,no,3,IR,,",
    )
    assert response.status_code == 200
    rows = {row["name"]: row for row in response.context["rows"]}
    assert (rows["Mia Schulz"]["active"], rows["Mia Schulz"]["experience"]) == (False, "2.0")
    assert (rows["Tim Roth"]["active"], rows["Tim Roth"]["experience"]) == (True, None)
    assert rows["Eva Berg"]["active_change"] == "yes → no"
    assert rows["Eva Berg"]["experience_change"] == "2.0 → 3.0"
    html = response.content.decode()
    assert '<th scope="col">Active</th>' in html
    assert '<th scope="col">Experience</th>' in html
    assert "2 will be inactive" in html
    assert html.count('<span class="badge bg-secondary">Inactive</span>') == 2
    assert "yes → no" in html.split("<tbody>", 1)[1]  # in the table, not only the box
    assert "2.0 → 3.0" in html.split("<tbody>", 1)[1]


def test_preview_has_no_inactive_badge_when_everyone_is_active(host_client, tournament, league):
    html = _upload(host_client, tournament, "Mia,Schulz,yes,,IR,,").content.decode()
    assert "will be inactive" not in html
    assert "Inactive</span>" not in html


def test_long_names_wrap_inside_their_cell(host_client, tournament, league):
    long_name = "X" * 100
    TeamFactory(league=league, name="Y" * 90)
    html = _upload(
        host_client, tournament, f"Mia,{long_name},maybe,,IR,,{'Y' * 90}"
    ).content.decode()
    assert f'<span class="ri-wrap" title="Mia {long_name}">Mia {long_name}</span>' in html
    assert f'<div class="ri-wrap" title="{"Y" * 90}">' in html
    assert html.count('class="ri-note"') == 1  # the error line can wrap too
    assert 'class="table table-sm referee-import-table"' in html


def test_preview_styles_keep_long_text_inside_the_table():
    from core.tests.theme_css import theme_css

    css = theme_css()
    rules = css.split(".referee-import-table .ri-wrap {", 1)[1].split("}", 1)[0]
    assert "overflow-wrap: break-word" in rules  # "anywhere" would squeeze short names
    assert "max-width" in rules
    assert "white-space: normal" in rules  # beats the phone-width nowrap rule
    assert ".table-wrap .table.referee-import-table td.ri-note { white-space: normal;" in css
    assert ".referee-import-table .ri-note-text { max-width: calc(100vw" in css


def test_24_00_error_names_the_overnight_spelling(host_client, tournament, league):
    day = tournament.start_date
    cell = f"{day} 22:00-24:00"
    html = _upload(host_client, tournament, f'Mia,Schulz,,,IR,"{cell}",').content.decode()
    hint = f"{day} 22:00 - {day + datetime.timedelta(days=1)} 00:00"
    assert "Write midnight as 00:00 of the next day: &quot;" + hint + "&quot;." in html
    assert _stash_key(tournament) not in host_client.session


def test_overlapping_windows_warn_and_import_as_written(host_client, tournament, league):
    day = tournament.start_date.isoformat()
    response = _upload(
        host_client,
        tournament,
        f'Mia,Schulz,yes,,IR,"{day} 09:00-13:00; {day} 12:00-16:00",',
        "Tim,Roth,yes,,IR,,",
    )
    html = response.content.decode()
    assert "1 warning" in html
    assert "alert-warning" in html
    assert "Mia Schulz: " in html
    assert f"{day} 09:00-13:00 and {day} 12:00-16:00 overlap" in html
    assert "This does not stop the import" in html
    assert 'id="import-go"' in html  # a warning does not block
    stash = host_client.session[_stash_key(tournament)]
    assert stash["summary"]["error"] == 0

    assert "Import complete: 2 created" in _flash(_confirm(host_client, tournament))[0]
    mia = Referee.objects.get(tournament=tournament, person__first_name="Mia")
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    assert [
        (a.starts_at.astimezone(tz).strftime("%H:%M"), a.ends_at.astimezone(tz).strftime("%H:%M"))
        for a in mia.availability.order_by("starts_at")
    ] == [("09:00", "13:00"), ("12:00", "16:00")]


def test_warnings_survive_the_missing_tick_rerender(host_client, tournament, league):
    RefereeFactory(tournament=tournament, person__first_name="Mia", person__last_name="Schulz")
    day = tournament.start_date.isoformat()
    _upload(host_client, tournament, f'Mia,Schulz,no,,IR,"{day} 09:00-12:00; {day} 12:00-14:00",')
    response = _confirm(host_client, tournament)  # no tick
    html = response.content.decode()
    assert "confirm the overwrite" in html
    assert f"{day} 09:00-12:00 and {day} 12:00-14:00 meet" in html
    assert "1 will be inactive" in html


def test_upload_guide_explains_midnight_and_unmerged_windows(host_client, tournament):
    html = host_client.get(_url("referee_import", tournament)).content.decode()
    day = tournament.start_date
    assert f"<code>{day} 20:00 - {day + datetime.timedelta(days=1)} 00:00</code>" in html
    assert "Windows are kept as written, not merged" in html


def test_experience_and_past_events_import_round_trip(host_client, tournament, league):
    _upload(
        host_client,
        tournament,
        'Mia,Schulz,"2,5",4',
        "Tim,Roth,,",
        header="first_name,last_name,experience,past_events",
    )
    _confirm(host_client, tournament)
    mia = Referee.objects.get(tournament=tournament, person__first_name="Mia")
    tim = Referee.objects.get(tournament=tournament, person__first_name="Tim")
    assert (mia.experience_level, mia.past_events) == (Decimal("2.5"), 4)
    assert (tim.experience_level, tim.past_events) == (None, None)

    # The same file again changes nothing; a new value overwrites and shows before -> after.
    response = _upload(
        host_client,
        tournament,
        'Mia,Schulz,"2,5",4',
        "Tim,Roth,,",
        header="first_name,last_name,experience,past_events",
    )
    assert b"Nothing to import" in response.content
    response = _upload(
        host_client,
        tournament,
        "Mia,Schulz,3.5,6",
        header="first_name,last_name,experience,past_events",
    )
    html = response.content.decode()
    assert "experience 2.5 → 3.5" in html
    assert "past tournaments 4 → 6" in html
    assert "data-past-events-choice" in html  # a stored number is asked about, not replaced
    _confirm(host_client, tournament, confirm_overwrite="on", past_events_choice_2="file")
    mia.refresh_from_db()
    assert (mia.experience_level, mia.past_events) == (Decimal("3.5"), 6)


def test_position_column_warns_on_the_preview_and_is_ignored(host_client, tournament):
    response = _upload(
        host_client, tournament, "Mia,Schulz,4", header="first_name,last_name,position"
    )
    assert response.status_code == 200
    assert LEGACY_POSITION_WARNING in response.content.decode()
    _confirm(host_client, tournament)
    mia = Referee.objects.get(tournament=tournament, person__first_name="Mia")
    assert mia.experience_level is None


def test_template_has_experience_and_no_position_column(host_client, tournament):
    response = host_client.get(_url("referee_import_template", tournament))
    header = response.content.decode().splitlines()[0].split(",")
    assert "experience" in header and "past_events" in header
    assert "position" not in header
