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
from core.tests.referee_import_views_helpers import vis as vis
from soccer.models import Match, Referee
from soccer.referees.assignments import CONFLICT_UNASSIGN_EVENT, assign_referee
from soccer.tests.factories import (
    MatchFactory,
    MatchRefereeFactory,
    RefereeFactory,
    RefereeLeagueEligibilityFactory,
    RefereeTeamConflictFactory,
)
from tests.audit_guard import unlogged_writes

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
    for kwargs, expected in (
        ({"body": b"first_name\nMia\n"}, b"Missing columns"),
        ({"body": b"x" * (1024 * 1024 + 1)}, b"File too large"),
        ({"name": "refs.txt", "body": b"first_name,last_name\n"}, b"CSV or JSON"),
        ({}, b"The file has no referee rows."),  # a header only
    ):
        response = _upload(host_client, tournament, **kwargs)
        assert response.status_code == 400, expected
        assert expected in response.content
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


def test_a_new_file_previews_confirms_and_is_audited(host_client, tournament, league, vis):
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
    assert stash["summary"] == {"create": 2, "update": 0, "unchanged": 0, "error": 0}
    preview_id = stash["preview_id"]

    response = _confirm(host_client, tournament)
    assert response.redirect_chain == [(_url("referee_list", tournament), 302)]
    assert "Import complete: 2 created, 0 overwritten." in _flash(response)
    mia = Referee.objects.get(tournament=tournament, person__first_name="Mia")
    assert (mia.person.last_name, mia.active, mia.experience_level) == ("Schulz", True, 2)
    assert set(mia.league_eligibilities.values_list("league__abbrev", flat=True)) == {"IR", "VIS"}
    assert _windows(mia.person, tournament) == [("09:00", "12:00"), ("13:00", "17:00")]
    assert list(mia.conflicts.values_list("team_id", flat=True)) == [team.pk]
    assert Referee.objects.filter(tournament=tournament, person__first_name="Tim").exists()
    assert _stash_key(tournament) not in host_client.session

    # Back + click again: not an error.
    response = _confirm(host_client, tournament, preview_id=preview_id)
    assert _flash(response) == [
        "Nothing to import — this file was already imported or the preview expired."
    ]
    assert [m.level_tag for m in response.context["messages"]] == ["info"]
    assert Referee.objects.filter(tournament=tournament).count() == 2

    # The import is audited, with its source and tournament.
    entries = LogEntry.objects.get_for_object(mia)
    assert entries.filter(action=LogEntry.Action.CREATE).exists()
    assert all(e.additional_data["tournament_id"] == tournament.pk for e in entries)
    eligibility = LogEntry.objects.filter(content_type__model="refereeleagueeligibility")
    assert eligibility.exists()
    assert {e.additional_data["tournament_id"] for e in eligibility} == {tournament.pk}
    assert {e.additional_data["source"] for e in [*entries, *eligibility]} == {"import"}

    # A JSON file works; confirming an older preview is refused, the newer one still goes.
    _upload(host_client, tournament, "Sophie,Lang,yes,,IR,,")
    first_id = host_client.session[_stash_key(tournament)]["preview_id"]
    body = json.dumps([{"first_name": "Jonas", "last_name": "Weber", "eligible_leagues": "IR"}])
    response = host_client.post(
        _url("referee_import", tournament),
        {"file": _file(name="refs.json", body=body.encode())},
    )
    assert b"1 new" in response.content
    response = _confirm(host_client, tournament, preview_id=first_id)
    assert any("out of date" in m for m in _flash(response))
    assert not Referee.objects.filter(person__first_name__in=["Sophie", "Jonas"]).exists()
    assert _stash_key(tournament) in host_client.session  # the newer preview can still be confirmed
    response = _confirm(host_client, tournament)
    assert "Import complete: 1 created, 0 overwritten." in _flash(response)
    jonas = Referee.objects.get(tournament=tournament, person__first_name="Jonas")
    assert list(jonas.league_eligibilities.values_list("league__abbrev", flat=True)) == ["IR"]
    assert not Referee.objects.filter(person__first_name="Sophie").exists()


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


def test_the_template_uploads_unchanged_and_its_league_codes_are_inert(host_client, tournament):
    # No leagues yet: the template still previews cleanly.
    body = host_client.get(_url("referee_import_template", tournament)).content
    _upload(host_client, tournament, body=body)
    assert host_client.session[_stash_key(tournament)]["summary"]["error"] == 0

    # The model form only allows A-Z0-9 codes; a code saved around it must still be inert.
    odd = LeagueFactory(tournament=tournament, abbrev="-2+3", name="Odd")
    response = host_client.get(_url("referee_import_template", tournament))
    rows = list(csv.reader(io.StringIO(response.content.decode())))
    leagues = COLUMNS.index("eligible_leagues")
    assert [row[leagues] for row in rows[1:]] == ["'-2+3", "'-2+3"]
    _upload(host_client, tournament, body=response.content)
    summary = host_client.session[_stash_key(tournament)]["summary"]
    assert (summary["error"], summary["create"]) == (0, 2)
    odd.delete()

    LeagueFactory(tournament=tournament, abbrev="IR", name="Infrared")
    LeagueFactory(tournament=tournament, abbrev="VIS", name="Vision")
    response = host_client.get(_url("referee_import_template", tournament))
    assert response.status_code == 200
    assert response["Content-Type"].startswith("text/csv")
    assert "attachment" in response["Content-Disposition"]
    text = response.content.decode()
    rows = list(csv.reader(io.StringIO(text)))
    assert tuple(rows[0]) == COLUMNS
    assert len(rows) == 3
    assert all(len(row) == len(COLUMNS) for row in rows)
    assert _day(tournament) in text and "IR" in text and "VIS" in text

    # Uploaded unchanged, the template previews cleanly and imports.
    _upload(host_client, tournament, body=response.content)
    stash = host_client.session[_stash_key(tournament)]
    assert stash["summary"]["error"] == 0
    assert stash["summary"]["create"] == 2
    assert "Import complete: 2 created" in _flash(_confirm(host_client, tournament))[0]

    # The example on the upload page is accepted too.
    _upload(host_client, tournament, 'Mia,Schulz,,,"IR, VIS",,')
    assert host_client.session[_stash_key(tournament)]["summary"]["error"] == 0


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
    assert _windows(mia.person, tournament) == [("14:00", "16:00")]

    # The box names a change of active and of experience.
    response = _upload(
        host_client, tournament, "Mia,Schulz,no,", header="first_name,last_name,active,experience"
    )
    assert "active yes → no" in response.content.decode()
    assert "experience 3.0 → (none)" in response.content.decode()

    # Only names + experience in the file: leagues, windows and conflicts are not in it.
    mia.person.user = UserFactory()
    mia.person.save()
    RefereeTeamConflictFactory(referee=mia, team=TeamFactory(league=league, name="Kickbots 2"))
    _upload(host_client, tournament, "Mia,Schulz,2", header="first_name,last_name,experience")
    _confirm(host_client, tournament, confirm_overwrite="on")
    mia.refresh_from_db()
    assert mia.experience_level == 2
    mia.person.refresh_from_db()
    assert mia.person.user is not None
    assert mia.league_eligibilities.count() == 1
    assert mia.person.availability.count() == 1
    assert mia.conflicts.count() == 1

    # Hand edits between preview and confirm, on fields the file never had, survive.
    _upload(host_client, tournament, "Mia,Schulz,5", header="first_name,last_name,experience")
    assert host_client.session[_stash_key(tournament)]["columns"] == [
        "experience",
        "first_name",
        "last_name",
    ]
    extra = _at(tournament, 18)
    mia.person.availability.create(starts_at=extra, ends_at=extra + datetime.timedelta(hours=1))
    mia.league_eligibilities.all().delete()
    mia.conflicts.all().delete()
    mia.active = False
    mia.save()
    _confirm(host_client, tournament, confirm_overwrite="on")
    mia.refresh_from_db()
    assert mia.experience_level == 5
    assert mia.active is False
    assert mia.person.availability.count() == 2
    assert not mia.league_eligibilities.exists()
    assert mia.conflicts.count() == 0
    mia.person.refresh_from_db()
    assert mia.person.user is not None


def test_unchanged_rows_need_no_tick_and_only_a_change_is_logged(host_client, tournament, league):
    TeamFactory(league=league, name="Robonauts")
    day = _day(tournament)

    def file(last_window="13:00-17:00"):
        return [
            f'Mia,Schulz,yes,2,IR,"{day} 09:00-12:00; {day} 13:00-17:00",Robonauts',
            f'Tim,Roth,yes,3,IR,"{day} 09:00-12:00; {day} 13:00-17:00",Robonauts',
            f'Zoe,Weber,yes,4,IR,"{day} 09:00-12:00; {day} {last_window}",Robonauts',
        ]

    _upload(host_client, tournament, *file())
    assert "3 created" in _flash(_confirm(host_client, tournament))[0]
    zoe = Referee.objects.get(tournament=tournament, person__first_name="Zoe")
    kept = set(zoe.person.availability.values_list("pk", flat=True))

    before = LogEntry.objects.order_by("-pk").values_list("pk", flat=True).first()
    html = _upload(host_client, tournament, *file()).content.decode()
    assert "3 unchanged" in html
    assert "Yes, overwrite" not in html
    assert "confirm-box" not in html
    assert 'id="import-go"' not in html
    assert "Nothing to import: everyone in the file is already up to date." in html
    assert _stash_key(tournament) not in host_client.session
    _confirm(host_client, tournament, confirm_overwrite="on")
    assert _logged_since(before) == []

    # One changed window: only that referee is overwritten, and only that window is logged.
    html = _upload(host_client, tournament, *file(last_window="14:00-18:00")).content.decode()
    assert "2 unchanged" in html and "1 will be overwritten" in html
    assert "Zoe Weber" in html.split("confirm-box", 1)[1].split("</div>", 1)[0]
    assert "Mia Schulz" not in html.split("confirm-box", 1)[1].split("</div>", 1)[0]
    response = _confirm(host_client, tournament, confirm_overwrite="on")
    assert "Import complete: 0 created, 1 overwritten, 2 unchanged." in _flash(response)
    assert [(e.content_type.model, e.action) for e in _logged_since(before)] == [
        ("personavailability", LogEntry.Action.DELETE),
        ("personavailability", LogEntry.Action.CREATE),
    ]
    assert _windows(zoe.person, tournament) == [("09:00", "12:00"), ("14:00", "18:00")]
    assert len(kept & set(zoe.person.availability.values_list("pk", flat=True))) == 1

    # A stored window entered twice by hand counts as a change.
    nina = RefereeFactory(
        tournament=tournament, person__first_name="Nina", person__last_name="Hahn"
    )
    RefereeLeagueEligibilityFactory(referee=nina, league=league)
    start = _at(tournament, 9)
    for _ in range(2):
        PersonAvailability.objects.create(
            person=nina.person, starts_at=start, ends_at=start + datetime.timedelta(hours=8)
        )
    response = _upload(host_client, tournament, f'Nina,Hahn,yes,,IR,"{day} 09:00-17:00",')
    assert "1 will be overwritten" in response.content.decode()
    _confirm(host_client, tournament, confirm_overwrite="on")
    assert nina.person.availability.count() == 1


def test_a_conflict_in_the_file_unassigns_only_upcoming_matches(host_client, tournament, stage):
    day = _day(tournament)

    def referee_with_match(first, *, played=False):
        referee = RefereeFactory(
            tournament=tournament, person__first_name=first, person__last_name="Schulz"
        )
        match = MatchFactory(
            stage=stage,
            scheduled_start=_at(tournament, 10),
            duration=datetime.timedelta(minutes=30),
        )
        MatchRefereeFactory(match=match, referee=referee)
        if played:
            with unlogged_writes("test data: a completed match"):
                Match.objects.filter(pk=match.pk).update(status=Match.Status.COMPLETED)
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
    _confirm(host_client, tournament, confirm_overwrite="on", confirm_unassign="on")
    assert list(mia.conflicts.values_list("team_id", flat=True)) == [match.home_team_id]
    assert not match.match_referees.exists()
    assert Match.objects.get(pk=match.pk).version == version + 1
    entry = LogEntry.objects.filter(
        action=LogEntry.Action.DELETE, additional_data__event=CONFLICT_UNASSIGN_EVENT
    )
    assert entry.count() == 1

    # A played match stays assigned.
    tim, match, row = referee_with_match("Tim", played=True)
    _upload(host_client, tournament, row)
    _confirm(host_client, tournament, confirm_overwrite="on")
    assert tim.conflicts.count() == 1
    assert match.match_referees.count() == 1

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
    mia = person_with_days("Mia")
    kept = list(mia.availability.values_list("pk", flat=True))
    assert kept
    _upload(
        host_client, tournament, "Mia,Schulz,IR", header="first_name,last_name,eligible_leagues"
    )
    _confirm(host_client, tournament)
    assert Referee.objects.filter(tournament=tournament, person=mia).exists()
    assert list(mia.availability.values_list("pk", flat=True)) == kept

    # With it, the preview says they are replaced.
    ann = person_with_days("Ann")
    response = _upload(host_client, tournament, f'Ann,Schulz,IR,"{day} 09:00-10:00"', header=header)
    assert response.status_code == 200
    assert b"already gave availability" in response.content
    _confirm(host_client, tournament)
    window = ann.availability.get()
    assert window.ends_at - window.starts_at == datetime.timedelta(hours=1)

    # A blank cell removes them all.
    bo = person_with_days("Bo")
    response = _upload(host_client, tournament, "Bo,Schulz,IR,", header=header)
    assert b"already gave availability" in response.content
    assert b"all their windows are removed" in response.content
    assert b"windows replace it" not in response.content
    _confirm(host_client, tournament)
    assert not bo.availability.exists()

    # The confirm joins a new referee to the person on the file's login account, so the preview
    # says that person's availability is replaced too.
    account = UserFactory(email="cy@example.org")
    person_with_days("Other", user=account)
    response = _upload(
        host_client,
        tournament,
        f'Cy,Schulz,IR,"{day} 09:00-10:00",cy@example.org',
        header=f"{header},login_email",
    )
    assert b"already gave availability" in response.content
    assert b"availability that replaces what the person gave" in response.content
