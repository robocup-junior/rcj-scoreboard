"""Referee bulk import: upload + preview, then the transactional confirm."""

import csv
import datetime
import io
import json
import zoneinfo
from decimal import Decimal

import pytest
from auditlog.models import LogEntry
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.urls import reverse

from core.models import Person
from core.referees.csv_import import COLUMNS, LEGACY_POSITION_WARNING
from core.tests.factories import LeagueFactory, TeamFactory, UserFactory
from soccer.models import Match, Referee, RefereeAvailability
from soccer.tests.factories import (
    MatchFactory,
    MatchRefereeFactory,
    RefereeAvailabilityFactory,
    RefereeFactory,
    RefereeLeagueEligibilityFactory,
    RefereeTeamConflictFactory,
)
from tests.audit_guard import unlogged_writes
from tests.helpers import assert_access, give_permission

pytestmark = pytest.mark.django_db

# The layout most tests write their rows in; the newer columns have tests of their own.
LATER_COLUMNS = ("past_events", "organizations", "regions", "login_email", "notify_consent")
HEADER = ",".join(c for c in COLUMNS if c not in LATER_COLUMNS)


def _url(name, tournament):
    return reverse(f"tournament:{name}", kwargs={"slug": tournament.slug})


def _day(tournament) -> str:
    return tournament.start_date.isoformat()


def _file(*rows: str, header: str = HEADER, name: str = "refs.csv", body: bytes | None = None):
    if body is None:
        body = (header + "\n" + "".join(f"{row}\n" for row in rows)).encode()
    return SimpleUploadedFile(name, body)


def _upload(client, tournament, *rows, **kwargs):
    return client.post(_url("referee_import", tournament), {"file": _file(*rows, **kwargs)})


def _confirm(client, tournament, **data):
    # Confirm the preview the client saw last, like the page's hidden field does.
    stash = client.session.get(_stash_key(tournament)) or {}
    data.setdefault("preview_id", stash.get("preview_id", ""))
    return client.post(_url("referee_import_confirm", tournament), data, follow=True)


def _flash(response):
    return [m.message for m in response.context["messages"]]


def _stash_key(tournament):
    return f"referee_import:{tournament.pk}"


@pytest.fixture
def vis(tournament):
    return LeagueFactory(tournament=tournament, abbrev="VIS", name="Vision")


def test_upload_page_guides_without_raw_columns(host_client, tournament):
    response = host_client.get(_url("referee_import", tournament))
    assert response.status_code == 200
    html = response.content.decode()
    assert "Download a ready-made template" in html
    assert "What goes in each column" in html
    assert "<details" in html
    assert "eligible_leagues" not in html
    assert "available_windows" not in html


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
        for a in mia.availability.order_by("starts_at")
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


def _existing_mia(tournament, league, vis):
    mia = RefereeFactory(
        tournament=tournament,
        person__first_name="Mia",
        person__last_name="Schulz",
        person__notes="keep me",
        experience_level=4,
    )
    RefereeLeagueEligibilityFactory(referee=mia, league=league)
    RefereeLeagueEligibilityFactory(referee=mia, league=vis)
    RefereeAvailabilityFactory(referee=mia)
    RefereeTeamConflictFactory(referee=mia, team=TeamFactory(league=league, name="Kickbots"))
    return mia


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
        for a in mia.availability.all()
    ] == [("14:00", "16:00")]


def test_overwrite_tick_script_runs_after_the_import_button(host_client, tournament, league, vis):
    # The button lives in the sticky bar, which renders after the content block. The
    # script that enables it on tick must come later, or it finds no button and the
    # overwrite can never be confirmed.
    _existing_mia(tournament, league, vis)
    day = _day(tournament)
    html = _upload(
        host_client, tournament, f'Mia,Schulz,yes,3,IR,"{day} 14:00-16:00",'
    ).content.decode()
    button = html.index('id="import-go"')
    assert html.index('getElementById("import-go")') > button
    assert 'form="import-form"' in html[button - 200 : button + 200]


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
    assert mia.availability.count() == 1
    assert mia.conflicts.count() == 1


def test_hand_edits_to_absent_columns_survive_confirm(host_client, tournament, league, vis):
    mia = _existing_mia(tournament, league, vis)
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
    mia.availability.create(starts_at=extra, ends_at=extra + datetime.timedelta(hours=1))
    mia.league_eligibilities.filter(league=vis).delete()
    mia.conflicts.all().delete()
    mia.active = False
    mia.save()

    _confirm(host_client, tournament, confirm_overwrite="on")
    mia.refresh_from_db()
    assert mia.experience_level == 2
    assert mia.active is False
    assert mia.availability.count() == 2
    assert list(mia.league_eligibilities.values_list("league__abbrev", flat=True)) == ["IR"]
    assert mia.conflicts.count() == 0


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

    availability_before = mia.availability.count()
    response = _confirm(host_client, tournament, confirm_overwrite="on")
    assert any("Mia Schulz is assigned to" in m for m in _flash(response)), _flash(response)
    assert mia.availability.count() == availability_before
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
    from soccer.assignments import CONFLICT_UNASSIGN_EVENT

    mia, match, row = _conflict_setup(host_client, tournament, stage)
    response = _upload(host_client, tournament, row)
    assert f"{match.code}" in response.content.decode()
    assert "when imported" in response.content.decode()
    version = Match.objects.get(pk=match.pk).version

    _confirm(host_client, tournament, confirm_overwrite="on")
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
    assert not RefereeAvailability.objects.exists()
    assert _stash_key(tournament) not in host_client.session


@pytest.fixture
def client_as(client_for, tournament):
    """``client_for`` plus staff role keys (``"soccer.committee"``) as granted roles."""

    def make(role):
        if "." not in role:
            return client_for(role)
        user = UserFactory()
        give_permission(user, tournament, role)
        new_client = Client()
        new_client.force_login(user)
        return new_client

    return make


# Same gate as the referee roster: ``referees.manage`` in soccer.
_IMPORT_ACCESS = {
    "anon": 404,
    "referee": 403,
    "rescue.committee": 403,
    "soccer.committee": 200,
    "host": 200,
}


def test_needs_referees_manage(client_as, tournament):
    assert_access(client_as, _url("referee_import", tournament), **_IMPORT_ACCESS)
    assert_access(
        client_as,
        _url("referee_import_confirm", tournament),
        method="post",
        referee=403,
        **{"rescue.committee": 403},
    )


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


def test_template_league_codes_cannot_start_a_formula(host_client, tournament):
    # The model form only allows A-Z0-9 codes; a code saved around it must still be inert.
    LeagueFactory(tournament=tournament, abbrev="-2+3", name="Odd")
    response = host_client.get(_url("referee_import_template", tournament))
    rows = list(csv.reader(io.StringIO(response.content.decode())))
    leagues = COLUMNS.index("eligible_leagues")
    assert [row[leagues] for row in rows[1:]] == ["'-2+3", "'-2+3"]


def test_template_uploaded_unchanged_previews_without_errors(host_client, tournament, vis):
    LeagueFactory(tournament=tournament, abbrev="IR", name="Infrared")
    body = host_client.get(_url("referee_import_template", tournament)).content
    response = _upload(host_client, tournament, body=body)
    assert response.status_code == 200
    stash = host_client.session[_stash_key(tournament)]
    assert stash["summary"]["error"] == 0
    assert stash["summary"]["create"] == 2
    assert "Import complete: 2 created" in _flash(_confirm(host_client, tournament))[0]


def test_template_with_a_formula_like_league_code_previews_without_errors(host_client, tournament):
    LeagueFactory(tournament=tournament, abbrev="-2+3", name="Odd")
    body = host_client.get(_url("referee_import_template", tournament)).content
    _upload(host_client, tournament, body=body)
    summary = host_client.session[_stash_key(tournament)]["summary"]
    assert summary["error"] == 0
    assert summary["create"] == 2


def test_template_without_leagues_still_previews(host_client, tournament):
    body = host_client.get(_url("referee_import_template", tournament)).content
    _upload(host_client, tournament, body=body)
    assert host_client.session[_stash_key(tournament)]["summary"]["error"] == 0


def test_template_needs_referees_manage(client_as, tournament):
    assert_access(client_as, _url("referee_import_template", tournament), **_IMPORT_ACCESS)


def test_upload_page_links_to_the_tournament_template(host_client, tournament):
    html = host_client.get(_url("referee_import", tournament)).content.decode()
    assert _url("referee_import_template", tournament) in html
    assert "referee_import_template.csv" not in html


def test_upload_guide_example_is_accepted(host_client, tournament, league, vis):
    html = host_client.get(_url("referee_import", tournament)).content.decode()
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
        ("referee", "Roth, Tim"),
        # Set inactive, Tim loses the referee role (Ruling AU).
        ("roleassignment", "Roth, Tim -> Referee"),
    ]


def test_all_unchanged_file_has_nothing_to_import(host_client, tournament, league):
    _upload(host_client, tournament, "Mia,Schulz,yes,,IR,,")
    _confirm(host_client, tournament)
    response = _upload(host_client, tournament, "Mia,Schulz,yes,,IR,,")
    html = response.content.decode()
    assert "confirm-box" not in html
    assert 'id="import-go"' not in html
    assert "Nothing to import: everyone in the file is already up to date." in html
    assert _stash_key(tournament) not in host_client.session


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
    from soccer.assignments import assign_referee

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


def _logged_since(before_pk):
    return list(LogEntry.objects.filter(pk__gt=before_pk).order_by("pk"))


def test_reimporting_the_same_file_logs_nothing(host_client, tournament, league):
    TeamFactory(league=league, name="Robonauts")
    rows = _ten_referee_file(tournament)
    _upload(host_client, tournament, *rows)
    assert "10 created" in _flash(_confirm(host_client, tournament))[0]

    before = LogEntry.objects.order_by("-pk").values_list("pk", flat=True).first()
    response = _upload(host_client, tournament, *rows)
    assert b"10 unchanged" in response.content
    assert b"Yes, overwrite" not in response.content
    response = _confirm(host_client, tournament, confirm_overwrite="on")
    assert _logged_since(before) == []


def test_reimport_with_one_window_changed_logs_only_that_window(host_client, tournament, league):
    TeamFactory(league=league, name="Robonauts")
    _upload(host_client, tournament, *_ten_referee_file(tournament))
    _confirm(host_client, tournament)
    ref9 = Referee.objects.get(tournament=tournament, person__first_name="Ref9")
    kept = set(ref9.availability.values_list("pk", flat=True))

    before = LogEntry.objects.order_by("-pk").values_list("pk", flat=True).first()
    _upload(host_client, tournament, *_ten_referee_file(tournament, last_window="14:00-18:00"))
    _confirm(host_client, tournament, confirm_overwrite="on")

    entries = _logged_since(before)
    assert [(e.content_type.model, e.action) for e in entries] == [
        ("refereeavailability", LogEntry.Action.DELETE),
        ("refereeavailability", LogEntry.Action.CREATE),
    ]
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    windows = sorted(
        (a.starts_at.astimezone(tz).strftime("%H:%M"), a.ends_at.astimezone(tz).strftime("%H:%M"))
        for a in ref9.availability.all()
    )
    assert windows == [("09:00", "12:00"), ("14:00", "18:00")]
    assert len(kept & set(ref9.availability.values_list("pk", flat=True))) == 1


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
        RefereeAvailability.objects.create(
            referee=mia, starts_at=start, ends_at=start + datetime.timedelta(hours=8)
        )
    row = f'Mia,Schulz,yes,,IR,"{_day(tournament)} 09:00-17:00",'
    response = _upload(host_client, tournament, row)
    assert "1 will be overwritten" in response.content.decode()

    _confirm(host_client, tournament, confirm_overwrite="on")
    assert mia.availability.count() == 1


def test_confirm_refused_when_the_time_zone_changed_after_preview(host_client, tournament, league):
    _upload(host_client, tournament, f'Jonas,Weber,yes,,IR,"{_day(tournament)} 09:00-17:00",')
    tournament.timezone = "America/New_York"
    tournament.save(update_fields=["timezone"])

    response = _confirm(host_client, tournament)
    assert any("time zone changed" in m for m in _flash(response))
    assert not Referee.objects.filter(tournament=tournament).exists()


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

    from soccer import assignments as assignments_module
    from soccer.models import RefereeTeamConflict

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
    "inactive_host": 404,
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
    from django.conf import settings

    css = (settings.BASE_DIR / "static/css/rcj-theme.css").read_text()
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


# --- notify consent column (#184) -----------------------------------------------------------


def _consent_upload(host_client, tournament, *rows):
    return _upload(host_client, tournament, *rows, header="first_name,last_name,notify_consent")


def test_notify_consent_yes_records_a_csv_consent_for_a_referee_with_a_login_email(
    host_client, tournament
):
    from core.models import NotificationOptIn

    mia = RefereeFactory(
        tournament=tournament,
        person__first_name="Mia",
        person__last_name="Schulz",
        person__email="mia@example.test",
    )
    response = _consent_upload(host_client, tournament, "Mia,Schulz,yes")
    assert "schedule emails" in response.content.decode()
    _confirm(host_client, tournament, confirm_overwrite="on")
    row = NotificationOptIn.objects.get(email="mia@example.test")
    assert row.source == "host" and row.recorded_by is not None and row.active
    assert "notify_consent" in row.consent_note
    mia.refresh_from_db()


def test_notify_consent_without_a_login_email_warns_and_records_nothing(host_client, tournament):
    from core.models import NotificationOptIn

    RefereeFactory(tournament=tournament, person__first_name="Mia", person__last_name="Schulz")
    response = _consent_upload(host_client, tournament, "Mia,Schulz,yes", "New,Person,yes")
    assert response.content.decode().count("has no sign-in email") == 2
    _confirm(host_client, tournament, confirm_overwrite="on")
    assert not NotificationOptIn.objects.exists()


def test_notify_consent_no_or_blank_changes_nothing_and_junk_is_an_error(host_client, tournament):
    from core.models import NotificationOptIn

    RefereeFactory(
        tournament=tournament,
        person__first_name="Mia",
        person__last_name="Schulz",
        person__email="mia@example.test",
    )
    response = _consent_upload(host_client, tournament, "Mia,Schulz,no", "Tim,Roth,maybe")
    assert "Not a yes/no value" in response.content.decode()
    _consent_upload(host_client, tournament, "Mia,Schulz,")
    assert not NotificationOptIn.objects.exists()


# --- login email column (#410 behaviour, #184) ---------------------------------------------


def _login_upload(host_client, tournament, *rows):
    return _upload(
        host_client,
        tournament,
        *rows,
        header="first_name,last_name,login_email,notify_consent",
    )


def test_login_email_column_sets_the_login_email_and_notify_consent_applies_to_new_rows(
    host_client, tournament
):
    from core.models import NotificationOptIn

    account = UserFactory(email="mia@example.test")
    response = _login_upload(
        host_client,
        tournament,
        "Mia,Schulz,Mia@Example.test,yes",
        "Tim,Roth,tim@example.test,",
        "Eva,Berg,,",
    )
    assert response.status_code == 200 and "Not an email" not in response.content.decode()
    _confirm(host_client, tournament)
    mia = Person.objects.get(first_name="Mia")
    assert mia.email == "mia@example.test" and mia.user == account
    tim = Person.objects.get(first_name="Tim")
    assert tim.email == "tim@example.test" and tim.user is None
    assert Person.objects.get(first_name="Eva").email == ""
    row = NotificationOptIn.objects.get()
    assert row.email == "mia@example.test" and row.source == "host" and row.recorded_by


def test_an_aborted_import_mails_nobody_and_a_committed_one_mails_each_referee(
    host_client, tournament, mailoutbox, monkeypatch
):
    from core.views import referee_import

    rows = ("Mia,Schulz,mia@example.test,", "Tim,Roth,tim@example.test,")
    sync_children = referee_import.RefereeImportConfirmView.sync_children

    def abort_at_tim(referee, *args, **kwargs):
        if referee.person.first_name == "Tim":
            raise referee_import._ImportAborted("stop")
        return sync_children(referee, *args, **kwargs)

    view = referee_import.RefereeImportConfirmView
    monkeypatch.setattr(view, "sync_children", staticmethod(abort_at_tim))
    _login_upload(host_client, tournament, *rows)
    response = _confirm(host_client, tournament)
    assert "No rows were committed" in " ".join(_flash(response))
    assert mailoutbox == []

    monkeypatch.undo()
    _login_upload(host_client, tournament, *rows)
    _confirm(host_client, tournament)
    assert sorted(mail.to[0] for mail in mailoutbox) == ["mia@example.test", "tim@example.test"]


def test_login_email_is_validated_and_unique(host_client, tournament):
    RefereeFactory(
        tournament=tournament,
        person__first_name="Old",
        person__last_name="Ref",
        person__email="x@example.test",
    )
    response = _login_upload(
        host_client,
        tournament,
        "A,One,bad-address,",
        "B,Two,x@example.test,",
        "C,Three,dup@example.test,",
        "D,Four,dup@example.test,",
    )
    html = response.content.decode()
    assert "Not an email address" in html
    assert "Already the sign-in email of another referee" in html
    assert "Also the sign-in email of row" in html


def test_login_email_overwrite_shows_the_change_and_blank_clears_but_absent_keeps(
    host_client, tournament
):
    mia = RefereeFactory(
        tournament=tournament,
        person__first_name="Mia",
        person__last_name="Schulz",
        person__email="old@example.test",
    )
    response = _login_upload(host_client, tournament, "Mia,Schulz,new@example.test,")
    assert "old@example.test → new@example.test" in response.content.decode()
    _confirm(host_client, tournament, confirm_overwrite="on")
    mia.person.refresh_from_db()
    assert mia.person.email == "new@example.test"
    _upload(host_client, tournament, "Mia,Schulz,yes", header="first_name,last_name,active")
    _confirm(host_client, tournament, confirm_overwrite="on")
    mia.person.refresh_from_db()
    assert mia.person.email == "new@example.test"
    _login_upload(host_client, tournament, "Mia,Schulz,,")
    _confirm(host_client, tournament, confirm_overwrite="on")
    mia.person.refresh_from_db()
    assert mia.person.email == "" and mia.person.user is None


# --- V2-5: a re-import never re-activates an opt-out --------------------------------------


def test_a_csv_yes_never_reactivates_an_address_that_opted_out(host_client, tournament):
    from django.utils import timezone

    from core.models import NotificationOptIn, OutboundEmail

    RefereeFactory(
        tournament=tournament,
        person__first_name="Mia",
        person__last_name="Schulz",
        person__email="mia@example.test",
    )
    optin = NotificationOptIn.objects.create(
        tournament=tournament,
        email="mia@example.test",
        source="self",
        opted_out_at=timezone.now(),
    )
    response = _consent_upload(host_client, tournament, "Mia,Schulz,yes")
    assert "opted out" in response.content.decode()
    _confirm(host_client, tournament, confirm_overwrite="on")
    optin.refresh_from_db()
    assert not optin.active and optin.source == "self"
    assert not OutboundEmail.objects.filter(kind="welcome").exists()


# --- V2-7: a blank login email does not unlink a linked account without the tick ----------


def test_blank_login_email_keeps_a_linked_account_without_the_unlink_tick(host_client, tournament):
    account = UserFactory(email="mia@example.test")
    mia = RefereeFactory(
        tournament=tournament,
        person__first_name="Mia",
        person__last_name="Schulz",
        person__email="mia@example.test",
        person__user=account,
    )
    response = _login_upload(host_client, tournament, "Mia,Schulz,,")
    assert "would be unlinked" in response.content.decode()
    _confirm(host_client, tournament, confirm_overwrite="on")
    mia.person.refresh_from_db()
    assert mia.person.user == account and mia.person.email == "mia@example.test"


def test_the_unlink_tick_unlinks_the_account(host_client, tournament):
    account = UserFactory(email="mia@example.test")
    mia = RefereeFactory(
        tournament=tournament,
        person__first_name="Mia",
        person__last_name="Schulz",
        person__email="mia@example.test",
        person__user=account,
    )
    _login_upload(host_client, tournament, "Mia,Schulz,,")
    _confirm(host_client, tournament, confirm_overwrite="on", confirm_unlink="on")
    mia.person.refresh_from_db()
    assert mia.person.user is None and mia.person.email == ""


def test_a_committee_cannot_unlink_someone_holding_a_hosts_roles(tournament):
    """A blank cell unlinks the account like a changed e-mail would: the same gate."""
    from core.people.service import give_role, permission_role

    chair = UserFactory()
    give_permission(chair, tournament, "soccer.committee")
    client = Client()
    client.force_login(chair)
    account = UserFactory(email="mia@example.test")
    mia = RefereeFactory(
        tournament=tournament,
        person__first_name="Mia",
        person__last_name="Schulz",
        person__email="mia@example.test",
        person__user=account,
    )
    give_role(mia.person, permission_role(tournament, "rescue.committee"))
    _login_upload(client, tournament, "Mia,Schulz,,")
    response = _confirm(client, tournament, confirm_overwrite="on", confirm_unlink="on")

    [message] = _flash(response)
    assert "only an organizer can change their sign-in email" in message
    mia.person.refresh_from_db()
    assert mia.person.user == account and mia.person.email == "mia@example.test"


def _reviewing_referee(tournament):
    """A linked referee holding the soccer reviewer role, so their account holds reviewer rows."""
    from core.people.service import give_role, permission_role

    LeagueFactory(tournament=tournament, league_type="soccer", abbrev="SRV")
    account = UserFactory(email="mia@example.test")
    mia = RefereeFactory(
        tournament=tournament,
        person__first_name="Mia",
        person__last_name="Schulz",
        person__email="mia@example.test",
        person__user=account,
    )
    give_role(mia.person, permission_role(tournament, "soccer.reviewer"))
    return mia, account


@pytest.mark.parametrize("cell", ["", "fresh@example.test"])
def test_a_row_that_would_unlink_a_reviewer_is_refused(host_client, tournament, cell):
    """I4 (Ruling AL): a cleared e-mail or one with no account yet would drop their review
    assignments; the import names the person and leaves it to the referee form."""
    from documents.models import Reviewer

    mia, account = _reviewing_referee(tournament)
    _login_upload(host_client, tournament, f"Mia,Schulz,{cell},")
    response = _confirm(host_client, tournament, confirm_overwrite="on", confirm_unlink="on")

    [message] = _flash(response)
    assert message == (
        "Import aborted: Mia Schulz reviews documents with their sign-in account, which this "
        "row would remove. Change their e-mail on the referee form instead. No rows were "
        "committed."
    )
    mia.person.refresh_from_db()
    assert mia.person.user == account and mia.person.email == "mia@example.test"
    assert Reviewer.objects.filter(user=account).exists()


def test_a_row_moving_a_reviewer_to_an_existing_account_moves_the_reviewer_rows(
    host_client, tournament
):
    from documents.models import Reviewer

    mia, account = _reviewing_referee(tournament)
    new = UserFactory(email="new@example.test")
    _login_upload(host_client, tournament, "Mia,Schulz,new@example.test,")
    _confirm(host_client, tournament, confirm_overwrite="on")

    mia.person.refresh_from_db()
    assert mia.person.user == new
    assert not Reviewer.objects.filter(user=account).exists()
    assert Reviewer.objects.filter(user=new).exists()


def test_a_blank_cell_for_an_unlinked_referee_needs_no_tick(host_client, tournament):
    mia = RefereeFactory(
        tournament=tournament,
        person__first_name="Mia",
        person__last_name="Schulz",
        person__email="old@example.test",
    )
    response = _login_upload(host_client, tournament, "Mia,Schulz,,")
    assert "would be unlinked" not in response.content.decode()
    _confirm(host_client, tournament, confirm_overwrite="on")
    mia.person.refresh_from_db()
    assert mia.person.email == ""
