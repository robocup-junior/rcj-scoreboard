"""Referee bulk import: upload + preview, then the transactional confirm."""

import csv
import datetime
import io
import json
import zoneinfo

import pytest
from auditlog.models import LogEntry

from core.models import PersonAvailability
from core.people.availability import save_days
from core.referees.csv_import import COLUMNS
from core.tests.factories import LeagueFactory, PersonFactory, TeamFactory, UserFactory
from core.tests.referee_import_views_helpers import (
    _confirm,
    _day,
    _existing_mia,
    _file,
    _flash,
    _logged_since,
    _stash_key,
    _upload,
    _url,
)
from core.tests.referee_import_views_helpers import client_as as client_as
from core.tests.referee_import_views_helpers import vis as vis
from soccer.models import Match, Referee
from soccer.tests.factories import (
    MatchFactory,
    MatchRefereeFactory,
    RefereeFactory,
    RefereeLeagueEligibilityFactory,
)
from tests.audit_guard import unlogged_writes

pytestmark = pytest.mark.django_db


def test_upload_preview_and_confirm_creates(host_client, tournament, league, vis):
    team = TeamFactory(league=league, name="Robonauts")
    day = _day(tournament)
    response = _upload(
        host_client,
        tournament,
        f'Mia,Schulz,yes,2,IR; VIS,"{day} 09:00-12:00; {day} 13:00-17:00",Robonauts',
        "Tim,Roth,,,IR,,",
    )
    assert response.status_code == 200
    assert b"2 new" in response.content
    assert b"Yes, overwrite" not in response.content
    stash = host_client.session[_stash_key(tournament)]
    assert stash["summary"]["update"] == 0
    assert stash["summary"] == {"create": 2, "update": 0, "unchanged": 0, "error": 0}

    response = _confirm(host_client, tournament)
    assert response.redirect_chain == [(_url("referee_list", tournament), 302)]
    assert "Import complete: 2 created, 0 overwritten." in _flash(response)
    mia = Referee.objects.get(tournament=tournament, person__first_name="Mia")
    assert (mia.person.last_name, mia.active, mia.experience_level) == ("Schulz", True, 2)
    assert set(mia.league_eligibilities.values_list("league__abbrev", flat=True)) == {"IR", "VIS"}
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    assert [
        (a.starts_at.astimezone(tz).strftime("%H:%M"), a.ends_at.astimezone(tz).strftime("%H:%M"))
        for a in mia.person.availability.order_by("starts_at")
    ] == [("09:00", "12:00"), ("13:00", "17:00")]
    assert list(mia.conflicts.values_list("team_id", flat=True)) == [team.pk]
    assert Referee.objects.filter(tournament=tournament, person__first_name="Tim").exists()
    assert _stash_key(tournament) not in host_client.session


def test_json_upload_creates(host_client, tournament, league):
    body = json.dumps([{"first_name": "Mia", "last_name": "Schulz", "eligible_leagues": "IR"}])
    response = host_client.post(
        _url("referee_import", tournament),
        {"file": _file(name="refs.json", body=body.encode())},
    )
    assert b"1 new" in response.content
    _confirm(host_client, tournament)
    mia = Referee.objects.get(tournament=tournament, person__first_name="Mia")
    assert list(mia.league_eligibilities.values_list("league__abbrev", flat=True)) == ["IR"]


@pytest.mark.parametrize(
    "kwargs, expected",
    [
        ({"body": b"first_name\nMia\n"}, b"Missing columns"),
        ({"body": b"x" * (1024 * 1024 + 1)}, b"File too large"),
        ({"name": "refs.txt", "body": b"first_name,last_name\n"}, b"CSV or JSON"),
    ],
)
def test_upload_file_errors_rerender_form(host_client, tournament, kwargs, expected):
    response = _upload(host_client, tournament, **kwargs)
    assert response.status_code == 400
    assert expected in response.content
    assert _stash_key(tournament) not in host_client.session


def test_errors_block_confirm(host_client, tournament, league):
    response = _upload(host_client, tournament, "Mia,Schulz,,,NOPE,,", "Tim,Roth,,,IR,,")
    assert b"1 error" in response.content
    assert b"unknown league" in response.content
    assert b"<strong>Leagues:</strong>" in response.content
    assert b"eligible_leagues" not in response.content
    assert b"Import 2 referees" not in response.content
    assert _stash_key(tournament) not in host_client.session

    response = _confirm(host_client, tournament)
    assert response.redirect_chain == [(_url("referee_import", tournament), 302)]
    assert any("expired" in m for m in _flash(response))
    assert not Referee.objects.filter(tournament=tournament).exists()


def test_overwrite_requires_tick(host_client, tournament, league, vis):
    mia = _existing_mia(tournament, league, vis)
    day = _day(tournament)
    row = f'Mia,Schulz,yes,3,IR,"{day} 14:00-16:00",'
    response = _upload(host_client, tournament, row)
    html = response.content.decode()
    assert "1 will be overwritten" in html
    assert "confirm-box" in html
    assert "Yes, overwrite this referee" in html
    assert "Kickbots" in html  # the diff shows what is lost
    assert "Columns not in the file are left unchanged" in html
    button = html.index('id="import-go"')
    # The sticky bar renders after the content block, so the script that enables the button on
    # tick must come later or it finds no button and the overwrite can never be confirmed.
    assert html.index('getElementById("import-go")') > button
    assert 'form="import-form"' in html[button - 200 : button + 200]

    response = _confirm(host_client, tournament)
    assert response.status_code == 200
    assert b"confirm the overwrite" in response.content
    assert _stash_key(tournament) in host_client.session  # still there to tick and retry
    mia.refresh_from_db()
    assert mia.experience_level == 4
    assert mia.league_eligibilities.count() == 2
    assert mia.conflicts.count() == 1

    response = _confirm(host_client, tournament, confirm_overwrite="on")
    assert "Import complete: 0 created, 1 overwritten." in _flash(response)
    mia.refresh_from_db()
    mia.person.refresh_from_db()
    assert (mia.experience_level, mia.person.notes) == (3, "keep me")
    assert list(mia.league_eligibilities.values_list("league__abbrev", flat=True)) == ["IR"]
    assert mia.conflicts.count() == 0
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    assert [
        (a.starts_at.astimezone(tz).strftime("%H:%M"), a.ends_at.astimezone(tz).strftime("%H:%M"))
        for a in mia.person.availability.all()
    ] == [("14:00", "16:00")]


def test_overwrite_keeps_user_link_and_absent_columns(host_client, tournament, league, vis):
    mia = _existing_mia(tournament, league, vis)
    mia.person.user = UserFactory()
    mia.person.save()
    # Only names + experience: leagues, windows and conflicts are not in the file.
    _upload(host_client, tournament, "Mia,Schulz,2", header="first_name,last_name,experience")
    _confirm(host_client, tournament, confirm_overwrite="on")
    mia.refresh_from_db()
    assert mia.experience_level == 2
    mia.person.refresh_from_db()
    assert mia.person.user is not None
    assert mia.league_eligibilities.count() == 2
    assert mia.person.availability.count() == 1
    assert mia.conflicts.count() == 1


def test_hand_edits_to_absent_columns_survive_confirm(host_client, tournament, league, vis):
    mia = _existing_mia(tournament, league, vis)
    mia.person.user = UserFactory()
    mia.person.save()
    # The file has no active, leagues, windows or cannot_host columns.
    _upload(host_client, tournament, "Mia,Schulz,2", header="first_name,last_name,experience")
    assert host_client.session[_stash_key(tournament)]["columns"] == [
        "experience",
        "first_name",
        "last_name",
    ]

    # Hand edits between preview and confirm, on fields the file never had.
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    extra = datetime.datetime.combine(tournament.start_date, datetime.time(18, 0), tzinfo=tz)
    mia.person.availability.create(starts_at=extra, ends_at=extra + datetime.timedelta(hours=1))
    mia.league_eligibilities.filter(league=vis).delete()
    mia.conflicts.all().delete()
    mia.active = False
    mia.save()

    _confirm(host_client, tournament, confirm_overwrite="on")
    mia.refresh_from_db()
    assert mia.experience_level == 2
    assert mia.active is False
    assert mia.person.availability.count() == 2
    assert list(mia.league_eligibilities.values_list("league__abbrev", flat=True)) == ["IR"]
    assert mia.conflicts.count() == 0
    mia.person.refresh_from_db()
    assert mia.person.user is not None


def test_assignment_conflict_detected_at_confirm(host_client, tournament, league, stage):
    mia = RefereeFactory(
        tournament=tournament, person__first_name="Mia", person__last_name="Schulz"
    )
    day = _day(tournament)
    _upload(host_client, tournament, f'Mia,Schulz,yes,,IR,"{day} 09:00-12:00",')
    assert host_client.session[_stash_key(tournament)]["summary"]["update"] == 1

    start = datetime.datetime.combine(
        tournament.start_date, datetime.time(14, 0), tzinfo=zoneinfo.ZoneInfo(tournament.timezone)
    )
    match = MatchFactory(
        stage=stage, scheduled_start=start, duration=datetime.timedelta(minutes=30)
    )
    MatchRefereeFactory(match=match, referee=mia)  # outside the uploaded 09:00-12:00 window

    availability_before = mia.person.availability.count()
    response = _confirm(host_client, tournament, confirm_overwrite="on")
    assert any("Mia Schulz is assigned to" in m for m in _flash(response)), _flash(response)
    assert mia.person.availability.count() == availability_before
    assert _stash_key(tournament) not in host_client.session


def _conflict_setup(host_client, tournament, stage, *, played=False):
    mia = RefereeFactory(
        tournament=tournament, person__first_name="Mia", person__last_name="Schulz"
    )
    day = _day(tournament)
    start = datetime.datetime.combine(
        tournament.start_date, datetime.time(10, 0), tzinfo=zoneinfo.ZoneInfo(tournament.timezone)
    )
    match = MatchFactory(
        stage=stage, scheduled_start=start, duration=datetime.timedelta(minutes=30)
    )
    MatchRefereeFactory(match=match, referee=mia)
    if played:
        with unlogged_writes("test data: a completed match"):
            Match.objects.filter(pk=match.pk).update(status=Match.Status.COMPLETED)
    league_abbrev = stage.league.abbrev
    row = f'Mia,Schulz,yes,,{league_abbrev},"{day} 09:00-12:00",{match.home_team.name}'
    return mia, match, row


def test_conflict_import_lists_and_unassigns_upcoming_match(host_client, tournament, stage):
    from soccer.referees.assignments import CONFLICT_UNASSIGN_EVENT

    mia, match, row = _conflict_setup(host_client, tournament, stage)
    response = _upload(host_client, tournament, row)
    assert f"{match.code}" in response.content.decode()
    assert "when imported" in response.content.decode()
    version = Match.objects.get(pk=match.pk).version

    _confirm(host_client, tournament, confirm_overwrite="on", confirm_unassign="on")
    assert list(mia.conflicts.values_list("team_id", flat=True)) == [match.home_team_id]
    assert not match.match_referees.exists()
    assert Match.objects.get(pk=match.pk).version == version + 1
    entry = LogEntry.objects.filter(
        action=LogEntry.Action.DELETE, additional_data__event=CONFLICT_UNASSIGN_EVENT
    )
    assert entry.count() == 1


def test_conflict_import_leaves_played_match_assigned(host_client, tournament, stage):
    mia, match, row = _conflict_setup(host_client, tournament, stage, played=True)
    _upload(host_client, tournament, row)
    _confirm(host_client, tournament, confirm_overwrite="on")
    assert mia.conflicts.count() == 1
    assert match.match_referees.count() == 1


def test_conflict_import_aborts_on_assignment_added_after_preview(host_client, tournament, stage):
    mia, match, row = _conflict_setup(host_client, tournament, stage)
    match.match_referees.all().delete()
    _upload(host_client, tournament, row)  # preview lists nothing to unassign
    MatchRefereeFactory(match=match, referee=mia)
    response = _confirm(host_client, tournament, confirm_overwrite="on")
    assert any("re-upload" in m.lower() for m in _flash(response)), _flash(response)
    assert mia.conflicts.count() == 0
    assert match.match_referees.count() == 1


def test_confirm_rechecks_windows_against_current_tournament_dates(host_client, tournament, league):
    day = _day(tournament)
    _upload(host_client, tournament, f'Mia,Schulz,yes,,IR,"{day} 09:00-12:00",')
    assert _stash_key(tournament) in host_client.session

    # The tournament moves a month on between preview and confirm.
    shift = datetime.timedelta(days=30)
    tournament.start_date += shift
    tournament.end_date += shift
    tournament.save()

    response = _confirm(host_client, tournament)
    assert any(
        "Tournament dates changed since preview" in m and "re-upload" in m for m in _flash(response)
    ), _flash(response)
    assert not Referee.objects.filter(tournament=tournament).exists()
    assert not PersonAvailability.objects.exists()
    assert _stash_key(tournament) not in host_client.session


def test_import_is_audited(host_client, tournament, league):
    _upload(host_client, tournament, "Mia,Schulz,,,IR,,")
    _confirm(host_client, tournament)
    mia = Referee.objects.get(tournament=tournament, person__first_name="Mia")
    entries = LogEntry.objects.get_for_object(mia)
    assert entries.filter(action=LogEntry.Action.CREATE).exists()
    assert all(e.additional_data["tournament_id"] == tournament.pk for e in entries)
    eligibility = LogEntry.objects.filter(content_type__model="refereeleagueeligibility")
    assert eligibility.exists()
    assert {e.additional_data["tournament_id"] for e in eligibility} == {tournament.pk}
    assert {e.additional_data["source"] for e in [*entries, *eligibility]} == {"import"}


def test_list_shows_import_button_to_referee_managers_only(client_as, tournament):
    url = _url("referee_list", tournament)
    for role in ("host", "soccer.committee"):
        assert b"Import CSV" in client_as(role).get(url).content, role
    for role in ("referee", "rescue.committee"):
        assert b"Import CSV" not in client_as(role).get(url).content, role


def test_template_download_uses_this_tournaments_leagues_and_dates(host_client, tournament, vis):
    LeagueFactory(tournament=tournament, abbrev="IR", name="Infrared")
    response = host_client.get(_url("referee_import_template", tournament))
    assert response.status_code == 200
    assert response["Content-Type"].startswith("text/csv")
    assert "attachment" in response["Content-Disposition"]
    rows = list(csv.reader(io.StringIO(response.content.decode())))
    assert tuple(rows[0]) == COLUMNS
    assert len(rows) == 3
    assert all(len(row) == len(COLUMNS) for row in rows)
    body = response.content.decode()
    assert _day(tournament) in body
    assert "IR" in body and "VIS" in body

    # Uploaded unchanged, the template previews cleanly and imports.
    _upload(host_client, tournament, body=response.content)
    stash = host_client.session[_stash_key(tournament)]
    assert stash["summary"]["error"] == 0
    assert stash["summary"]["create"] == 2
    assert "Import complete: 2 created" in _flash(_confirm(host_client, tournament))[0]


def test_template_league_codes_cannot_start_a_formula(host_client, tournament):
    # The model form only allows A-Z0-9 codes; a code saved around it must still be inert.
    LeagueFactory(tournament=tournament, abbrev="-2+3", name="Odd")
    response = host_client.get(_url("referee_import_template", tournament))
    rows = list(csv.reader(io.StringIO(response.content.decode())))
    leagues = COLUMNS.index("eligible_leagues")
    assert [row[leagues] for row in rows[1:]] == ["'-2+3", "'-2+3"]
    _upload(host_client, tournament, body=response.content)
    summary = host_client.session[_stash_key(tournament)]["summary"]
    assert summary["error"] == 0
    assert summary["create"] == 2


def test_template_without_leagues_still_previews(host_client, tournament):
    body = host_client.get(_url("referee_import_template", tournament)).content
    _upload(host_client, tournament, body=body)
    assert host_client.session[_stash_key(tournament)]["summary"]["error"] == 0


def test_upload_page_guides_links_the_template_and_its_example_is_accepted(
    host_client, tournament, league, vis
):
    html = host_client.get(_url("referee_import", tournament)).content.decode()
    assert "Download a ready-made template" in html
    assert "What goes in each column" in html
    assert "<details" in html
    assert "eligible_leagues" not in html
    assert "available_windows" not in html
    assert _url("referee_import_template", tournament) in html
    assert "referee_import_template.csv" not in html
    assert "<code>IR, VIS</code>" in html
    _upload(host_client, tournament, 'Mia,Schulz,,,"IR, VIS",,')
    assert host_client.session[_stash_key(tournament)]["summary"]["error"] == 0


def test_header_only_file_shows_a_file_error(host_client, tournament):
    response = _upload(host_client, tournament)
    assert response.status_code == 400
    assert b"The file has no referee rows." in response.content
    assert _stash_key(tournament) not in host_client.session


def test_unchanged_referees_need_no_tick(host_client, tournament, league):
    _upload(host_client, tournament, "Mia,Schulz,yes,,IR,,", "Tim,Roth,yes,,IR,,")
    _confirm(host_client, tournament)

    before = LogEntry.objects.order_by("-pk").values_list("pk", flat=True).first()
    response = _upload(host_client, tournament, "Mia,Schulz,yes,,IR,,", "Tim,Roth,no,,IR,,")
    html = response.content.decode()
    assert "Unchanged" in html
    assert "1 unchanged" in html
    assert "1 will be overwritten" in html
    assert "Yes, overwrite this referee" in html
    assert "Mia Schulz" not in html.split("confirm-box", 1)[1].split("</div>", 1)[0]
    assert host_client.session[_stash_key(tournament)]["summary"]["update"] == 1
    response = _confirm(host_client, tournament, confirm_overwrite="on")
    assert "Import complete: 0 created, 1 overwritten, 1 unchanged." in _flash(response)
    assert [(e.content_type.model, e.object_repr) for e in _logged_since(before)] == [
        ("referee", "Roth, Tim"),  # set inactive: still the referee role's holder
    ]


def test_resubmitting_a_confirmed_import_is_not_an_error(host_client, tournament, league):
    _upload(host_client, tournament, "Mia,Schulz,yes,,IR,,")
    preview_id = host_client.session[_stash_key(tournament)]["preview_id"]
    _confirm(host_client, tournament)
    response = _confirm(host_client, tournament, preview_id=preview_id)  # Back + click again
    levels = [m.level_tag for m in response.context["messages"]]
    assert _flash(response) == [
        "Nothing to import — this file was already imported or the preview expired."
    ]
    assert levels == ["info"]
    assert Referee.objects.filter(tournament=tournament).count() == 1


def test_preexisting_assignment_problem_does_not_block_confirm(host_client, tournament, stage):
    from soccer.referees.assignments import assign_referee

    mia = RefereeFactory(
        tournament=tournament, person__first_name="Mia", person__last_name="Schulz"
    )
    start = datetime.datetime.combine(
        tournament.start_date, datetime.time(14, 0), tzinfo=zoneinfo.ZoneInfo(tournament.timezone)
    )
    match = MatchFactory(
        stage=stage, scheduled_start=start, duration=datetime.timedelta(minutes=30)
    )
    assign_referee(match, mia)  # no window, no eligibility: invalid before the import

    response = _upload(
        host_client,
        tournament,
        "Mia,Schulz,,4",
        header="first_name,last_name,cannot_host,experience",
    )
    assert b"Match assignments" not in response.content
    response = _confirm(host_client, tournament, confirm_overwrite="on")
    assert "Import complete: 0 created, 1 overwritten." in _flash(response), _flash(response)


def _ten_referee_file(tournament, *, last_window="13:00-17:00"):
    day = _day(tournament)
    rows = [
        f'Ref{i},Same,yes,{i % 6},IR,"{day} 09:00-12:00; {day} 13:00-17:00",Robonauts'
        for i in range(9)
    ]
    rows.append(f'Ref9,Same,yes,4,IR,"{day} 09:00-12:00; {day} {last_window}",Robonauts')
    return rows


def test_reimporting_the_same_file_logs_nothing_and_one_changed_window_logs_only_it(
    host_client, tournament, league
):
    TeamFactory(league=league, name="Robonauts")
    rows = _ten_referee_file(tournament)
    _upload(host_client, tournament, *rows)
    assert "10 created" in _flash(_confirm(host_client, tournament))[0]
    ref9 = Referee.objects.get(tournament=tournament, person__first_name="Ref9")
    kept = set(ref9.person.availability.values_list("pk", flat=True))

    before = LogEntry.objects.order_by("-pk").values_list("pk", flat=True).first()
    html = _upload(host_client, tournament, *rows).content.decode()
    assert "10 unchanged" in html
    assert "Yes, overwrite" not in html
    assert "confirm-box" not in html
    assert 'id="import-go"' not in html
    assert "Nothing to import: everyone in the file is already up to date." in html
    assert _stash_key(tournament) not in host_client.session
    _confirm(host_client, tournament, confirm_overwrite="on")
    assert _logged_since(before) == []

    _upload(host_client, tournament, *_ten_referee_file(tournament, last_window="14:00-18:00"))
    _confirm(host_client, tournament, confirm_overwrite="on")
    entries = _logged_since(before)
    assert [(e.content_type.model, e.action) for e in entries] == [
        ("personavailability", LogEntry.Action.DELETE),
        ("personavailability", LogEntry.Action.CREATE),
    ]
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    windows = sorted(
        (a.starts_at.astimezone(tz).strftime("%H:%M"), a.ends_at.astimezone(tz).strftime("%H:%M"))
        for a in ref9.person.availability.all()
    )
    assert windows == [("09:00", "12:00"), ("14:00", "18:00")]
    assert len(kept & set(ref9.person.availability.values_list("pk", flat=True))) == 1


def test_overwrite_box_shows_active_and_experience_changes(host_client, tournament):
    RefereeFactory(
        tournament=tournament,
        person__first_name="Mia",
        person__last_name="Schulz",
        experience_level=3,
    )
    response = _upload(
        host_client, tournament, "Mia,Schulz,no,", header="first_name,last_name,active,experience"
    )
    html = response.content.decode()
    assert "active yes → no" in html
    assert "experience 3.0 → (none)" in html


def test_confirm_from_an_older_preview_is_refused(host_client, tournament, league):
    _upload(host_client, tournament, "Jonas,Weber,yes,,IR,,")
    first_id = host_client.session[_stash_key(tournament)]["preview_id"]
    _upload(host_client, tournament, "Sophie,Lang,yes,,IR,,")

    response = _confirm(host_client, tournament, preview_id=first_id)
    assert any("out of date" in m for m in _flash(response))
    assert not Referee.objects.filter(tournament=tournament).exists()
    assert _stash_key(tournament) in host_client.session  # the newer preview can still be confirmed

    response = _confirm(host_client, tournament)
    assert "Import complete: 1 created, 0 overwritten." in _flash(response)
    assert list(Referee.objects.values_list("person__first_name", flat=True)) == ["Sophie"]


def test_duplicate_stored_windows_count_as_a_change(host_client, tournament, league):
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    start = datetime.datetime.combine(tournament.start_date, datetime.time(9), tzinfo=tz)
    mia = RefereeFactory(
        tournament=tournament, person__first_name="Mia", person__last_name="Schulz"
    )
    RefereeLeagueEligibilityFactory(referee=mia, league=league)
    for _ in range(2):  # the same window entered twice by hand
        PersonAvailability.objects.create(
            person=mia.person, starts_at=start, ends_at=start + datetime.timedelta(hours=8)
        )
    row = f'Mia,Schulz,yes,,IR,"{_day(tournament)} 09:00-17:00",'
    response = _upload(host_client, tournament, row)
    assert "1 will be overwritten" in response.content.decode()

    _confirm(host_client, tournament, confirm_overwrite="on")
    assert mia.person.availability.count() == 1


def test_confirm_refused_when_the_time_zone_changed_after_preview(host_client, tournament, league):
    _upload(host_client, tournament, f'Jonas,Weber,yes,,IR,"{_day(tournament)} 09:00-17:00",')
    tournament.timezone = "America/New_York"
    tournament.save(update_fields=["timezone"])

    response = _confirm(host_client, tournament)
    assert any("time zone changed" in m for m in _flash(response))
    assert not Referee.objects.filter(tournament=tournament).exists()


def test_a_create_row_without_the_availability_column_keeps_the_persons_windows(
    host_client, tournament, league
):
    """A new referee who joins a person already on the tournament (their application's days)
    must not lose those days to a file that has no ``available_windows`` column."""
    person = PersonFactory(tournament=tournament, first_name="Mia", last_name="Schulz", email="")
    save_days(person, {tournament.start_date: None})
    kept = list(person.availability.values_list("pk", flat=True))
    assert kept
    _upload(
        host_client,
        tournament,
        "Mia,Schulz,IR",
        header="first_name,last_name,eligible_leagues",
    )
    _confirm(host_client, tournament)
    assert Referee.objects.filter(tournament=tournament, person=person).exists()
    assert list(person.availability.values_list("pk", flat=True)) == kept


def test_a_create_row_with_the_availability_column_says_it_replaces_the_persons_windows(
    host_client, tournament, league
):
    person = PersonFactory(tournament=tournament, first_name="Mia", last_name="Schulz", email="")
    save_days(person, {tournament.start_date: None})
    day = _day(tournament)
    header = "first_name,last_name,eligible_leagues,available_windows"
    response = _upload(host_client, tournament, f'Mia,Schulz,IR,"{day} 09:00-10:00"', header=header)
    assert response.status_code == 200
    assert b"already gave availability" in response.content  # the preview says so
    _confirm(host_client, tournament)
    assert person.availability.count() == 1
    assert person.availability.get().ends_at - person.availability.get().starts_at == (
        datetime.timedelta(hours=1)
    )


def test_a_create_row_with_a_blank_availability_cell_says_the_persons_windows_are_removed(
    host_client, tournament, league
):
    person = PersonFactory(tournament=tournament, first_name="Mia", last_name="Schulz", email="")
    save_days(person, {tournament.start_date: None})
    header = "first_name,last_name,eligible_leagues,available_windows"
    response = _upload(host_client, tournament, "Mia,Schulz,IR,", header=header)
    assert response.status_code == 200
    assert b"already gave availability" in response.content
    assert b"all their windows are removed" in response.content
    assert b"windows replace it" not in response.content
    _confirm(host_client, tournament)
    assert not person.availability.exists()


def test_the_preview_finds_a_person_joined_through_their_sign_in_account(
    host_client, tournament, league
):
    """The confirm joins a new referee to the person on the file's login account, so the
    preview says that person's availability is replaced too."""
    account = UserFactory(email="mia@example.org")
    person = PersonFactory(
        tournament=tournament, first_name="Other", last_name="Name", user=account, email=""
    )
    save_days(person, {tournament.start_date: None})
    day = _day(tournament)
    header = "first_name,last_name,eligible_leagues,available_windows,login_email"
    response = _upload(
        host_client,
        tournament,
        f'Mia,Schulz,IR,"{day} 09:00-10:00",mia@example.org',
        header=header,
    )
    assert b"already gave availability" in response.content
    assert b"availability that replaces what the person gave" in response.content
