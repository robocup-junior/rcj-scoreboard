"""Referee bulk import: upload + preview, then the transactional confirm."""

import datetime
import io
import zoneinfo

import pytest
from auditlog.models import LogEntry

from core.forms.referee import RefereeImportUploadForm
from core.models import PersonAvailability
from core.people.availability import save_days
from core.referees.csv_import import parse_referee_file
from core.tests.factories import PersonFactory, TeamFactory, UserFactory
from core.tests.referee_import_commit import _commit
from core.tests.referee_import_views_helpers import (
    _confirm,
    _day,
    _existing_mia,
    _file,
    _flash,
    _stash_key,
    _upload,
    _url,
)
from core.tests.referee_import_views_helpers import vis as vis
from soccer.models import Match, Referee
from soccer.referees.assignments import CONFLICT_UNASSIGN_EVENT, assign_referee
from soccer.tests.factories import (
    MatchFactory,
    MatchRefereeFactory,
    RefereeFactory,
    RefereeTeamConflictFactory,
)

pytestmark = pytest.mark.django_db


def _windows(person, tournament):
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    return [
        (a.starts_at.astimezone(tz).strftime("%H:%M"), a.ends_at.astimezone(tz).strftime("%H:%M"))
        for a in person.availability.order_by("starts_at")
    ]


def _at(tournament, hour):
    return datetime.datetime.combine(
        tournament.start_date, datetime.time(hour, 0), tzinfo=zoneinfo.ZoneInfo(tournament.timezone)
    )


def test_a_refused_file_never_reaches_the_confirm(host_client, tournament, league):
    # The upload form's refusals (the view shows them like a file error); the parser's refusals
    # are in test_referee_import_parser.
    for kwargs, expected in (
        ({"body": b"x" * (1024 * 1024 + 1)}, "File too large"),
        ({"name": "refs.txt", "body": b"first_name,last_name\n"}, "CSV or JSON"),
    ):
        form = RefereeImportUploadForm(data={}, files={"file": _file(**kwargs)})
        assert expected in str(form.errors), expected
    header_only = parse_referee_file(io.BytesIO(_file().read()), "refs.csv", tournament)
    assert header_only.file_errors == ["The file has no referee rows."]

    response = _upload(host_client, tournament, body=b"first_name\nMia\n")
    assert response.status_code == 400 and b"Missing columns" in response.content
    assert _stash_key(tournament) not in host_client.session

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


def test_a_preview_goes_stale_when_the_tournament_changes(host_client, tournament, league):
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

    _upload(host_client, tournament, f'Jonas,Weber,yes,,IR,"{_day(tournament)} 09:00-17:00",')
    tournament.timezone = "America/New_York"
    tournament.save(update_fields=["timezone"])
    response = _confirm(host_client, tournament)
    assert any("time zone changed" in m for m in _flash(response))
    assert not Referee.objects.filter(tournament=tournament).exists()


def test_an_overwrite_needs_the_tick_and_keeps_what_the_file_does_not_say(
    host_client, tournament, league, vis
):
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
    assert 'data-enables="#import-go"' in html
    assert html.index("js/rcj-behaviors.js") > button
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
    assert _windows(mia.person, tournament) == [("14:00", "16:00")]

    # Only names + experience in the file: leagues, windows, conflicts and the account are not in
    # it. Hand edits between preview and confirm, on fields the file never had, survive too.
    mia.person.user = UserFactory()
    mia.person.save()
    RefereeTeamConflictFactory(referee=mia, team=TeamFactory(league=league, name="Kickbots 2"))
    _upload(host_client, tournament, "Mia,Schulz,5", header="first_name,last_name,experience")
    assert host_client.session[_stash_key(tournament)]["columns"] == [
        "experience",
        "first_name",
        "last_name",
    ]
    extra = _at(tournament, 18)
    mia.person.availability.create(starts_at=extra, ends_at=extra + datetime.timedelta(hours=1))
    mia.league_eligibilities.all().delete()
    mia.active = False
    mia.save()
    _commit(host_client, tournament, confirm_overwrite="on")
    mia.refresh_from_db()
    assert mia.experience_level == 5
    assert mia.active is False
    assert mia.person.availability.count() == 2
    assert not mia.league_eligibilities.exists()
    assert mia.conflicts.count() == 1
    mia.person.refresh_from_db()
    assert mia.person.user is not None


def test_a_conflict_in_the_file_unassigns_only_upcoming_matches(host_client, tournament, stage):
    day = _day(tournament)

    def referee_with_match(first):
        referee = RefereeFactory(
            tournament=tournament, person__first_name=first, person__last_name="Schulz"
        )
        match = MatchFactory(
            stage=stage,
            scheduled_start=_at(tournament, 10),
            duration=datetime.timedelta(minutes=30),
        )
        MatchRefereeFactory(match=match, referee=referee)
        row = (
            f'{first},Schulz,yes,,{stage.league.abbrev},"{day} 09:00-12:00",{match.home_team.name}'
        )
        return referee, match, row

    # An upcoming match is listed and unassigned at confirm.
    mia, match, row = referee_with_match("Mia")
    response = _upload(host_client, tournament, row)
    assert f"{match.code}" in response.content.decode()
    assert "when imported" in response.content.decode()
    version = Match.objects.get(pk=match.pk).version
    _commit(host_client, tournament, confirm_overwrite="on", confirm_unassign="on")
    assert list(mia.conflicts.values_list("team_id", flat=True)) == [match.home_team_id]
    assert not match.match_referees.exists()
    assert Match.objects.get(pk=match.pk).version == version + 1
    entry = LogEntry.objects.filter(
        action=LogEntry.Action.DELETE, additional_data__event=CONFLICT_UNASSIGN_EVENT
    )
    assert entry.count() == 1

    # (A played match stays assigned: test_referee_conflicts, the same rule on the person page.)
    # An assignment added after the preview aborts the confirm.
    ann, match, row = referee_with_match("Ann")
    match.match_referees.all().delete()
    _upload(host_client, tournament, row)  # preview lists nothing to unassign
    MatchRefereeFactory(match=match, referee=ann)
    response = _confirm(host_client, tournament, confirm_overwrite="on")
    assert any("re-upload" in m.lower() for m in _flash(response)), _flash(response)
    assert ann.conflicts.count() == 0
    assert match.match_referees.count() == 1

    # A match assigned outside the uploaded window is detected at confirm.
    joe = RefereeFactory(
        tournament=tournament, person__first_name="Joe", person__last_name="Schulz"
    )
    _upload(host_client, tournament, f'Joe,Schulz,yes,,IR,"{day} 09:00-12:00",')
    assert host_client.session[_stash_key(tournament)]["summary"]["update"] == 1
    late = MatchFactory(
        stage=stage, scheduled_start=_at(tournament, 14), duration=datetime.timedelta(minutes=30)
    )
    MatchRefereeFactory(match=late, referee=joe)
    availability_before = joe.person.availability.count()
    response = _confirm(host_client, tournament, confirm_overwrite="on")
    assert any("Joe Schulz is assigned to" in m for m in _flash(response)), _flash(response)
    assert joe.person.availability.count() == availability_before
    assert _stash_key(tournament) not in host_client.session

    # An assignment that was already invalid before the import does not block it.
    zed = RefereeFactory(
        tournament=tournament, person__first_name="Zed", person__last_name="Schulz"
    )
    start_match = MatchFactory(
        stage=stage, scheduled_start=_at(tournament, 14), duration=datetime.timedelta(minutes=30)
    )
    assign_referee(start_match, zed)  # no window, no eligibility: invalid before the import
    response = _upload(
        host_client,
        tournament,
        "Zed,Schulz,,4",
        header="first_name,last_name,cannot_host,experience",
    )
    assert b"Match assignments" not in response.content
    response = _confirm(host_client, tournament, confirm_overwrite="on")
    assert "Import complete: 0 created, 1 overwritten." in _flash(response), _flash(response)


def test_a_new_row_for_a_person_who_already_gave_availability(host_client, tournament, league):
    day = _day(tournament)
    header = "first_name,last_name,eligible_leagues,available_windows"

    def person_with_days(first, **extra):
        person = PersonFactory(
            tournament=tournament, first_name=first, last_name="Schulz", email="", **extra
        )
        save_days(person, {tournament.start_date: None})
        return person

    # Without the availability column the person's windows are kept.
    # (Ann, Bo and Cy go in one file below: one preview and one confirm for all three.)
    mia = person_with_days("Mia")
    kept = list(mia.availability.values_list("pk", flat=True))
    assert kept
    _upload(
        host_client, tournament, "Mia,Schulz,IR", header="first_name,last_name,eligible_leagues"
    )
    _commit(host_client, tournament)
    assert Referee.objects.filter(tournament=tournament, person=mia).exists()
    assert list(mia.availability.values_list("pk", flat=True)) == kept

    # With it, the preview says they are replaced; a blank cell removes them all; and the confirm
    # joins a new referee to the person on the file's login account, so the preview says that
    # person's availability is replaced too.
    ann, bo = person_with_days("Ann"), person_with_days("Bo")
    account = UserFactory(email="cy@example.org")
    person_with_days("Other", user=account)
    response = _upload(
        host_client,
        tournament,
        f'Ann,Schulz,IR,"{day} 09:00-10:00",',
        "Bo,Schulz,IR,,",
        f'Cy,Schulz,IR,"{day} 09:00-10:00",cy@example.org',
        header=f"{header},login_email",
    )
    html = response.content.decode()
    assert html.count("already gave availability") == 3
    assert "all their windows are removed" in html
    assert "availability that replaces what the person gave" in html
    _commit(host_client, tournament)
    window = ann.availability.get()
    assert window.ends_at - window.starts_at == datetime.timedelta(hours=1)
    assert not bo.availability.exists()
