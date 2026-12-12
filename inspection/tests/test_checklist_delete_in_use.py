"""Deleting a checklist that leagues use: a red box names the leagues and their inspection
points, offers "No inspections" (the start) or another checklist those leagues may use, and
then switches the points the way the Setup tab does. Recorded inspections keep their version."""

import re

import pytest
from auditlog.models import LogEntry
from django.urls import reverse

from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory
from inspection.checklists import rulebook_criteria
from inspection.models import ChecklistTemplate, Inspection, InspectionPoint, LeagueInspection
from inspection.tests.factories import (
    FULL_PASS,
    InspectionPointFactory,
    LeagueInspectionFactory,
    plain_checklist,
    robot_url,
)
from tests.audit_guard import unlogged_writes
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db


@pytest.fixture
def setup(host_client, tournament, league):
    """``Doomed`` is used by IR (Check-in, with one recorded inspection, and Morning check) and
    by SV (Walk check). Besides it: a soccer checklist, an archived one and a rescue one."""
    sv = LeagueFactory(tournament=tournament, abbrev="SV", name="Vision", league_type="soccer")
    LeagueInspectionFactory(league=league, mode=None, robots_per_team=1)
    doomed = plain_checklist(tournament, "infrared", "Doomed")
    checkin = InspectionPointFactory(league=league, checklist=doomed, name="Check-in", order=0)
    host_client.post(robot_url(TeamFactory(league=league)), FULL_PASS)
    record = Inspection.objects.get()
    morning = InspectionPointFactory(
        league=league, checklist=doomed, name="Morning check", moment="daily", order=1
    )
    LeagueInspectionFactory(league=sv, mode=None)
    walk = InspectionPointFactory(league=sv, checklist=doomed, name="Walk check")
    vision = plain_checklist(tournament, "vision", "Vision rules")
    old = plain_checklist(tournament, "vision", "Old rules")
    old.archived = True
    old.save(update_fields=["archived"])
    maze = plain_checklist(tournament, "rescue_maze", "Maze rules")
    return {
        "doomed": doomed,
        "checkin": checkin,
        "morning": morning,
        "walk": walk,
        "record": record,
        "version": record.checklist_version,
        "vision": vision,
        "old": old,
        "maze": maze,
        "IR": league,
        "SV": sv,
    }


def _url(tournament):
    return reverse("inspection:checklists", kwargs={"slug": tournament.slug})


def _box(response) -> str:
    page = response.content.decode()
    start = page.index("data-delete-dialog")
    return page[start : page.index("</form>", start)]


def _options(box: str) -> list[tuple[str, bool, str]]:
    """The rows of the replacement pick list: ``(value, picked, label)``."""
    return [
        (value, " checked" in attrs, label)
        for value, attrs, label in re.findall(
            r'<input type="radio" name="replacement" value="([^"]+)"([^>]*)>\s*'
            r"<label[^>]*>([^<]+)</label>",
            box,
        )
    ]


def _message(response) -> str:
    """The message the page shows after this request (the recording's own came before)."""
    return [str(m) for m in response.wsgi_request._messages][-1]


# clause: INS-17.1
# clause: INS-17.2
def test_deleting_a_checklist_in_use_opens_the_red_box_naming_leagues_and_points(
    host_client, tournament, setup
):
    response = host_client.post(
        _url(tournament), {"action": "delete", "checklist": setup["doomed"].pk}
    )
    assert response.status_code == 200
    page = response.content.decode()
    # The box is a row directly under the checklist's row, styled like the Setup tab's red box.
    row = page.index(f'data-checklist="{setup["doomed"].pk}"')
    after = page[page.index("</tr>", row) + len("</tr>") :].lstrip()
    assert after.startswith('<tr id="delete-checklist" data-delete-row><td colspan="6">')
    assert after.index('<div class="alert alert-danger" role="alert" data-delete-dialog>') < 100
    box = _box(response)
    assert '<p class="mb-1"><strong>Delete "Doomed"?</strong></p>' in box
    assert '<form method="post" action="#delete-checklist">' in box
    assert (
        "Used by IR, SV, with 1 recorded inspection that stays as recorded (the versions are"
        " kept). These leagues will switch to:" in box
    )
    assert re.findall(r"<p[^>]*data-disable-line>([^<]+)</p>", box) == [
        "This will disable Check-in (IR). Are you sure?",
        "This will disable Morning check (IR). Are you sure?",
        "This will disable Walk check (SV). Are you sure?",
    ]
    assert (
        '<button type="submit" class="btn btn-danger btn-sm">Delete and switch 2 leagues</button>'
        in box
    )
    assert (
        f'<a class="btn btn-outline-secondary btn-sm" href="{_url(tournament)}">Cancel</a>' in box
    )
    # Only the box was shown: nothing changed.
    setup["doomed"].refresh_from_db()
    assert not setup["doomed"].archived
    assert InspectionPoint.objects.filter(checklist=setup["doomed"], active=True).count() == 3


# clause: INS-17.3
# clause: INS-17.4
# clause: INS-17.5
# clause: IN-02.13
def test_the_box_starts_at_no_inspections_and_offers_the_checklists_the_leagues_may_use(
    host_client, tournament, setup
):
    response = host_client.post(
        _url(tournament), {"action": "delete", "checklist": setup["doomed"].pk}
    )
    # Not the rescue one, not the archived one, not the deleted one itself.
    box = _box(response)
    assert _options(box) == [
        ("none", True, "No inspections"),
        (str(setup["vision"].pk), False, "Vision rules"),
    ]
    # The standard pick list, one choice: radio rows, no <select>.
    assert 'role="radiogroup" aria-label="Replacement checklist"' in box
    assert "<select" not in box


def test_one_league_reads_this_league(host_client, tournament, setup):
    setup["walk"].delete()
    box = _box(
        host_client.post(_url(tournament), {"action": "delete", "checklist": setup["doomed"].pk})
    )
    assert "Used by IR, with 1 recorded inspection" in box
    assert "This league will switch to:" in box
    assert "Delete and switch 1 league</button>" in box


# clause: INS-17.4
# clause: INS-17.6
def test_no_inspections_removes_those_points_like_the_setup_tabs_remove(
    host_client, tournament, setup
):
    # IR keeps an inspection on another checklist; SV is left without any.
    spare = InspectionPointFactory(league=setup["IR"], checklist=setup["vision"], name="Spare")
    others = set(InspectionPoint.objects.exclude(checklist=setup["doomed"]).values_list("pk"))
    response = host_client.post(
        _url(tournament),
        {"action": "delete", "checklist": setup["doomed"].pk, "replacement": "none"},
    )
    assert response.status_code == 302
    assert _message(response) == "Deleted Doomed. 1 league now has No inspections."
    setup["doomed"].refresh_from_db()
    assert setup["doomed"].archived
    # With a record: switched off and kept; without: removed. A league's setup goes with its
    # last point, as with Remove on the Setup tab.
    checkin = InspectionPoint.objects.get(pk=setup["checkin"].pk)
    assert checkin.active is False and checkin.checklist == setup["doomed"]
    assert not InspectionPoint.objects.filter(pk__in=[setup["morning"].pk, setup["walk"].pk])
    assert LeagueInspection.objects.filter(league=setup["IR"]).exists()
    assert not LeagueInspection.objects.filter(league=setup["SV"]).exists()
    assert set(InspectionPoint.objects.exclude(pk=checkin.pk).values_list("pk")) == others
    spare.refresh_from_db()
    assert spare.active and spare.checklist == setup["vision"]
    assert not LogEntry.objects.get_for_model(InspectionPoint).filter(
        object_pk=str(spare.pk), action=LogEntry.Action.UPDATE
    )
    record = Inspection.objects.get(pk=setup["record"].pk)
    assert record.point_id == checkin.pk and record.checklist_version == setup["version"]
    # Every change is in the activity log.
    point_log = LogEntry.objects.get_for_model(InspectionPoint)
    assert point_log.filter(
        object_pk=str(checkin.pk), action=LogEntry.Action.UPDATE, changes__has_key="active"
    ).exists()
    for gone in (setup["morning"], setup["walk"]):
        assert point_log.filter(object_pk=str(gone.pk), action=LogEntry.Action.DELETE).exists()
    assert (
        LogEntry.objects.get_for_model(ChecklistTemplate)
        .filter(object_pk=str(setup["doomed"].pk), changes__has_key="archived")
        .exists()
    )


def test_the_records_of_a_league_left_without_inspection_stay_viewable(
    host_client, tournament, setup
):
    response = host_client.post(
        _url(tournament),
        {"action": "delete", "checklist": setup["doomed"].pk, "replacement": "none"},
    )
    assert response.status_code == 302
    assert not LeagueInspection.objects.filter(league=setup["IR"]).exists()
    record = setup["record"]
    team = record.robot.team
    # The record, read-only, with Compare.
    page = host_client.get(robot_url(team, inspection=record.pk))
    assert page.status_code == 200
    html = page.content.decode()
    assert "Checked against Doomed v" in html
    assert "Compare with checklist</a>" in html
    compared = host_client.get(robot_url(team, inspection=record.pk, compare=record.pk))
    assert compared.status_code == 200
    assert compared.context["entry"]["compare_open"]
    # The team page lists it, with nothing to record, clear or rename.
    overview = host_client.get(robot_url(team, number=None))
    assert overview.status_code == 200
    assert overview.context["can_write"] is False and overview.context["can_clear"] is False
    (section,) = overview.context["sections"]
    assert section["status_text"] == "No inspections"
    assert [h["inspection"].pk for h in section["history"]] == [record.pk]
    assert "New inspection" not in overview.content.decode()
    # Recording stays closed: a form or a POST is refused, nothing is minted.
    assert host_client.get(robot_url(team, new=1)).status_code == 200  # the team page again
    assert host_client.post(robot_url(team), FULL_PASS).status_code == 404
    assert Inspection.objects.count() == 1
    # A team of that league without records has no page, as before.
    other = TeamFactory(league=setup["IR"])
    assert host_client.get(robot_url(other, number=None)).status_code == 404


@pytest.mark.parametrize(
    ("keeps", "message"),
    [
        ((), "Deleted Doomed. 2 leagues now have No inspections."),
        (("SV",), "Deleted Doomed. 1 league now has No inspections."),
        (("IR", "SV"), "Deleted Doomed."),
    ],
    ids=["none-keep-one", "one-keeps-one", "both-keep-one"],
)
def test_the_message_counts_only_the_leagues_left_without_inspections(
    host_client, tournament, setup, keeps, message
):
    kept = [
        InspectionPointFactory(league=setup[abbrev], checklist=setup["vision"], name="Spare")
        for abbrev in keeps
    ]
    response = host_client.post(
        _url(tournament),
        {"action": "delete", "checklist": setup["doomed"].pk, "replacement": "none"},
    )
    assert _message(response) == message
    for point in kept:
        point.refresh_from_db()
        assert point.active and point.checklist == setup["vision"]
    left = {"IR", "SV"} - set(keeps)
    assert set(
        LeagueInspection.objects.filter(league__tournament=tournament).values_list(
            "league__abbrev", flat=True
        )
    ) == set(keeps)
    assert not InspectionPoint.objects.filter(league__abbrev__in=left, active=True)


# clause: INS-17.3
# clause: INS-17.6
# clause: IN-02.13
def test_a_replacement_moves_exactly_those_points(host_client, tournament, setup):
    bystander = InspectionPointFactory(
        league=setup["SV"], checklist=setup["vision"], name="Spare check"
    )
    response = host_client.post(
        _url(tournament),
        {
            "action": "delete",
            "checklist": setup["doomed"].pk,
            "replacement": str(setup["vision"].pk),
        },
    )
    assert response.status_code == 302
    assert _message(response) == "Deleted Doomed. 2 leagues now use Vision rules."
    setup["doomed"].refresh_from_db()
    assert setup["doomed"].archived
    moved = [setup["checkin"], setup["morning"], setup["walk"]]
    for point in moved:
        point.refresh_from_db()
        assert point.active and point.checklist == setup["vision"]
    bystander.refresh_from_db()
    assert bystander.checklist == setup["vision"] and bystander.active
    record = Inspection.objects.get(pk=setup["record"].pk)
    assert record.checklist_version == setup["version"]
    assert record.checklist_version.checklist == setup["doomed"]
    updates = LogEntry.objects.get_for_model(InspectionPoint).filter(
        action=LogEntry.Action.UPDATE, changes__has_key="checklist"
    )
    for point in moved:
        assert updates.filter(object_pk=str(point.pk)).exists()
    assert not updates.filter(object_pk=str(bystander.pk)).exists()


@pytest.mark.parametrize("which", ["maze", "old", "doomed", "nonsense", "foreign"])
def test_a_replacement_the_leagues_may_not_use_changes_nothing(
    host_client, tournament, setup, which
):
    if which == "foreign":
        setup["foreign"] = plain_checklist(TournamentFactory(), "vision", "Elsewhere")
    value = "abc" if which == "nonsense" else str(setup[which].pk)
    response = host_client.post(
        _url(tournament),
        {"action": "delete", "checklist": setup["doomed"].pk, "replacement": value},
    )
    assert response.status_code == 400
    assert "Pick a checklist." in _box(response)
    setup["doomed"].refresh_from_db()
    assert not setup["doomed"].archived
    assert InspectionPoint.objects.filter(checklist=setup["doomed"], active=True).count() == 3


def test_an_unused_checklist_is_deleted_at_once(host_client, tournament, setup):
    spare = plain_checklist(tournament, "vision", "Spare")
    response = host_client.post(
        _url(tournament), {"action": "delete", "checklist": spare.pk, "replacement": "none"}
    )
    assert response.status_code == 302
    assert _message(response) == "Deleted Spare."
    spare.refresh_from_db()
    assert spare.archived
    assert InspectionPoint.objects.filter(checklist=setup["doomed"], active=True).count() == 3


def test_the_list_offers_delete_for_a_checklist_in_use(host_client, tournament, setup):
    page = host_client.get(_url(tournament)).content.decode()
    row = page[page.index(f'data-checklist="{setup["doomed"].pk}"') :]
    row = row[: row.index("</tr>")]
    assert '<button type="submit" class="btn btn-sm btn-outline-danger">Delete</button>' in row
    assert "disabled" not in row and "Setup tab" not in row


@pytest.mark.parametrize("replacement", ["", "none", "vision"])
def test_a_user_without_the_right_is_refused(client, tournament, setup, replacement):
    # the fixture recorded as the host on the same client
    client.force_login(make_caller("soccer.inspector", tournament))
    data = {"action": "delete", "checklist": setup["doomed"].pk}
    if replacement:
        data["replacement"] = str(setup["vision"].pk) if replacement == "vision" else replacement
    response = client.post(_url(tournament), data)
    assert response.status_code == 403
    setup["doomed"].refresh_from_db()
    assert not setup["doomed"].archived
    assert InspectionPoint.objects.filter(checklist=setup["doomed"], active=True).count() == 3


def _unchanged(setup):
    setup["doomed"].refresh_from_db()
    assert not setup["doomed"].archived
    assert InspectionPoint.objects.filter(checklist=setup["doomed"], active=True).count() == 3


@pytest.mark.parametrize("replacement", ["none", "vision"])
def test_a_committee_that_configures_only_some_of_the_leagues_is_refused(
    client, tournament, setup, replacement
):
    # A rescue league's point on the soccer checklist, made directly: the soccer committee
    # configures IR and SV but not RL.
    rl = LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")
    InspectionPointFactory(league=rl, checklist=setup["doomed"], name="Rescue check")
    client.force_login(make_caller("soccer.committee", tournament))
    value = str(setup["vision"].pk) if replacement == "vision" else replacement
    response = client.post(
        _url(tournament),
        {"action": "delete", "checklist": setup["doomed"].pk, "replacement": value},
    )
    assert response.status_code == 403
    setup["doomed"].refresh_from_db()
    assert not setup["doomed"].archived
    assert InspectionPoint.objects.filter(checklist=setup["doomed"], active=True).count() == 4


def test_a_soccer_committee_may_delete_when_it_configures_every_league(client, tournament, setup):
    client.force_login(make_caller("soccer.committee", tournament))
    response = client.post(
        _url(tournament),
        {"action": "delete", "checklist": setup["doomed"].pk, "replacement": "none"},
    )
    assert response.status_code == 302
    setup["doomed"].refresh_from_db()
    assert setup["doomed"].archived


@pytest.mark.parametrize("replacement", [None, "none", "vision"])
def test_an_archived_tournament_refuses_and_changes_nothing(
    host_client, tournament, setup, replacement
):
    tournament.is_archived = True
    tournament.save()
    data = {"action": "delete", "checklist": setup["doomed"].pk}
    if replacement:
        data["replacement"] = str(setup["vision"].pk) if replacement == "vision" else replacement
    assert host_client.post(_url(tournament), data).status_code == 423
    _unchanged(setup)


def test_a_point_that_refuses_the_change_ends_as_a_refused_replacement(
    host_client, tournament, setup
):
    # A stored point without a name: the Setup tab's checks refuse to save it.
    nameless = InspectionPointFactory(league=setup["SV"], checklist=setup["doomed"], name="")
    response = host_client.post(
        _url(tournament),
        {
            "action": "delete",
            "checklist": setup["doomed"].pk,
            "replacement": str(setup["vision"].pk),
        },
    )
    assert response.status_code == 400
    assert "Pick a checklist." in _box(response)
    setup["doomed"].refresh_from_db()
    assert not setup["doomed"].archived
    assert InspectionPoint.objects.filter(checklist=setup["doomed"], active=True).count() == 4
    setup["nameless"] = nameless
    for key in ("checkin", "morning", "walk", "nameless"):
        setup[key].refresh_from_db()
        assert setup[key].checklist == setup["doomed"]


def test_an_unpinned_record_keeps_its_points_checklist_after_no_inspections(
    host_client, tournament, setup
):
    """A record without a pinned version is read against its point's checklist kind, not the
    league catalog's, once the league is left without inspection."""
    sv_team = TeamFactory(league=setup["SV"])
    host_client.post(robot_url(sv_team), FULL_PASS)
    record = Inspection.objects.get(robot__team=sv_team)
    with unlogged_writes("test setup: a record from before versions were pinned"):
        Inspection.objects.filter(pk=record.pk).update(checklist_version=None)
    response = host_client.post(
        _url(tournament),
        {"action": "delete", "checklist": setup["doomed"].pk, "replacement": "none"},
    )
    assert response.status_code == 302
    assert not LeagueInspection.objects.filter(league=setup["SV"]).exists()
    page = host_client.get(robot_url(sv_team, inspection=record.pk))
    assert page.status_code == 200
    rows = page.context["entry"]["crit_rows"]
    assert [row["crit"].key for row in rows] == [crit.key for crit in rulebook_criteria("infrared")]
    assert all(row["result"] is not None for row in rows)  # the saved answers show
