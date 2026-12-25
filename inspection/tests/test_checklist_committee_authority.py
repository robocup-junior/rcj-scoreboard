"""A sport committee's generic setup capability must not edit another sport's live rules."""

import itertools

import pytest
from django.urls import reverse

from core.tests.factories import LeagueFactory
from inspection.checklists import seed_checklist
from inspection.models import ChecklistTemplate, InspectionPoint
from inspection.tests.editor import editor_data
from inspection.tests.factories import (
    ChecklistItemFactory,
    InspectionPointFactory,
    LeagueInspectionFactory,
)
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db

_serial = itertools.count()


def _n(name):
    """``name`` made unique: the cases of a test share one tournament."""
    return f"{name} {next(_serial)}"


@pytest.mark.sweep
def test_committee_changes_only_its_own_sports_live_checklist(client, tournament):
    """The opposite sport's live checklist is refused (the own sport's edit is the unused
    checklist's, below, and the host's, in the shared edit)."""
    _own_or_opposite(client, tournament, False)


@pytest.mark.sweep
def test_committee_changes_only_its_own_sports_live_checklist_both_ways(client, tournament):
    for own_sport in (True, False):
        _own_or_opposite(client, tournament, own_sport)


def _own_or_opposite(client, tournament, own_sport):
    leagues = {
        sport: LeagueFactory(tournament=tournament, league_type=sport)
        for sport in ("soccer", "rescue")
    }
    checklists = {
        sport: seed_checklist(
            tournament,
            "infrared" if sport == "soccer" else "rescue_line",
            _n(f"{sport} live rules"),
        )
        for sport in leagues
    }
    # Rescue's starting template is deliberately empty; configure a real item to edit.
    ChecklistItemFactory(checklist=checklists["rescue"], label="Rescue setup check")
    points = {
        sport: InspectionPointFactory(league=leagues[sport], checklist=checklists[sport])
        for sport in leagues
    }
    target_sport = "soccer" if own_sport else "rescue"
    checklist, point = checklists[target_sport], points[target_sport]
    item = checklist.items.order_by("position", "pk").first()
    assert item is not None
    label_before = item.label
    client.force_login(make_caller("soccer.committee", tournament))
    response = client.post(
        reverse("inspection:checklist_edit", kwargs={"slug": tournament.slug, "pk": checklist.pk}),
        editor_data(checklist, edits={item.key: {"label": "Changed by this committee"}}),
    )
    checklist.refresh_from_db()
    point.refresh_from_db()
    item.refresh_from_db()
    if own_sport:
        assert response.status_code == 302
        assert item.label == "Changed by this committee" and not checklist.archived
    else:
        assert response.status_code in (403, 404)
        assert item.label == label_before and not checklist.archived
    assert point.checklist_id == checklist.pk


@pytest.mark.sweep
def test_foreign_type_stays_readable_and_copyable_and_only_own_points_may_use_it(
    client, tournament
):
    _foreign_type(client, tournament, "soccer")


@pytest.mark.sweep
def test_foreign_type_for_both_callers(client, tournament):
    for caller_sport in ("soccer", "rescue"):
        _foreign_type(client, tournament, caller_sport)


def _foreign_type(client, tournament, caller_sport):
    other_sport = "rescue" if caller_sport == "soccer" else "soccer"
    own_league = LeagueFactory(tournament=tournament, league_type=caller_sport)
    other_league = LeagueFactory(tournament=tournament, league_type=other_sport)
    old = seed_checklist(tournament, "infrared", _n("Old source"))
    source = seed_checklist(
        tournament, "rescue_line" if other_sport == "rescue" else "vision", _n("Reusable source")
    )
    ChecklistItemFactory(checklist=source, label="Shared rules to read")
    own_point = InspectionPointFactory(league=own_league, checklist=old)
    other_point = InspectionPointFactory(league=other_league, checklist=old)
    InspectionPointFactory(league=other_league, checklist=source, name="Foreign usage")
    client.force_login(make_caller(f"{caller_sport}.committee", tournament))
    detail = reverse("inspection:checklist_edit", kwargs={"slug": tournament.slug, "pk": source.pk})
    page = client.get(detail)
    assert page.status_code == 200 and b"Shared rules to read" in page.content
    assert page.context["can_change"] is False
    assert b'class="border-0 p-0 m-0" disabled' in page.content
    copied = client.post(
        reverse("inspection:checklists", kwargs={"slug": tournament.slug}),
        {"action": "copy_checklist", "checklist": source.pk},
    )
    assert copied.status_code == 302
    clone = ChecklistTemplate.objects.get(tournament=tournament, name=f"{source.name} (copy)")
    assert clone.content() == source.content()
    assert not clone.points.exists()
    settings = reverse("inspection:setup", kwargs={"slug": tournament.slug})
    assert client.get(settings, {"assign": source.pk}).status_code == 200
    # "confirm": the committee accepted the other-sport warning (IN-046).
    data = {"action": "assign", "assign_checklist": source.pk, "target": "existing", "confirm": 1}
    assert client.post(settings, {**data, "existing": own_point.pk}).status_code == 302
    own_point.refresh_from_db()
    assert own_point.checklist_id == source.pk  # the Setup menu offers every sport's checklists
    assert client.post(settings, {**data, "existing": other_point.pk}).status_code == 400
    other_point.refresh_from_db()
    assert other_point.checklist_id == old.pk


@pytest.mark.sweep
def test_shared_edit_needs_every_attached_league_including_inactive(client, tournament):
    """A committee is refused when the other league's point is switched off; the host (who
    configures both sports) edits a checklist both leagues use."""
    _shared_edit(client, tournament, False, "soccer.committee")
    _shared_edit(client, tournament, True, "host")


@pytest.mark.sweep
def test_shared_edit_every_role_and_point_state(client, tournament):
    for active in (True, False):
        for role in ("soccer.committee", "host"):
            _shared_edit(client, tournament, active, role)


def _shared_edit(client, tournament, active, role):
    checklist = seed_checklist(tournament, "infrared", _n("Shared checklist"))
    own = LeagueFactory(tournament=tournament, league_type="soccer")
    other = LeagueFactory(tournament=tournament, league_type="rescue")
    own_point = InspectionPointFactory(league=own, checklist=checklist)
    other_point = InspectionPointFactory(league=other, checklist=checklist, active=active)
    version = checklist.current_version()
    item = checklist.items.first()
    before = item.label
    client.force_login(make_caller(role, tournament))
    response = client.post(
        reverse("inspection:checklist_edit", kwargs={"slug": tournament.slug, "pk": checklist.pk}),
        editor_data(checklist, edits={item.key: {"label": "Changed"}}),
    )
    item.refresh_from_db()
    checklist.refresh_from_db()
    own_point.refresh_from_db()
    other_point.refresh_from_db()
    if role == "host":
        assert response.status_code == 302
        assert item.label == "Changed" and not checklist.archived
    else:
        assert response.status_code in (403, 404)
        assert item.label == before and not checklist.archived
    assert own_point.checklist_id == other_point.checklist_id == checklist.pk
    version.refresh_from_db()
    assert version.items[0]["label"] == before


@pytest.mark.sweep
def test_an_unused_checklist_needs_the_capability_in_its_own_sport(client, tournament):
    """Four of the eight role, sport and operation cases: each role once own and once foreign,
    each operation once on each side."""
    for role, own_sport, operation in (
        ("soccer.committee", True, "edit"),
        ("soccer.committee", False, "archive"),
        ("rescue.committee", True, "archive"),
        ("rescue.committee", False, "edit"),
    ):
        _unused_checklist(client, tournament, role, own_sport, operation)


@pytest.mark.sweep
def test_an_unused_checklist_every_role_sport_and_operation(client, tournament):
    for role in ("soccer.committee", "rescue.committee"):
        for own_sport in (True, False):
            for operation in ("edit", "archive"):
                _unused_checklist(client, tournament, role, own_sport, operation)


def _unused_checklist(client, tournament, role, own_sport, operation):
    soccer = role == "soccer.committee"
    template = "infrared" if soccer == own_sport else "rescue_line"
    checklist = seed_checklist(tournament, template, _n("Unused checklist"))
    item = ChecklistItemFactory(checklist=checklist, label="Unused item")
    version = checklist.current_version()
    client.force_login(make_caller(role, tournament))
    if operation == "edit":
        path = reverse(
            "inspection:checklist_edit", kwargs={"slug": tournament.slug, "pk": checklist.pk}
        )
        data = editor_data(checklist, edits={item.key: {"label": "Editable unused"}})
    else:
        path = reverse("inspection:checklists", kwargs={"slug": tournament.slug})
        data = {"action": "delete", "checklist": checklist.pk}
    response = client.post(path, data)
    item.refresh_from_db()
    checklist.refresh_from_db()
    if own_sport:
        assert response.status_code == 302
        assert (item.label == "Editable unused") if operation == "edit" else checklist.archived
    else:
        assert response.status_code == 403
        assert item.label == "Unused item" and not checklist.archived
    version.refresh_from_db()
    assert any(row["label"] == "Unused item" for row in version.items)


@pytest.mark.sweep
def test_only_the_leagues_own_sport_committee_changes_its_inspection_points(client, tournament):
    """The rescue committee is refused all three actions on a soccer league; the soccer
    committee does the one that adds a point."""
    for role, action in (
        ("rescue.committee", "add_point"),
        ("rescue.committee", "set_checklist"),
        ("rescue.committee", "remove_point"),
        ("soccer.committee", "add_point"),
    ):
        _inspection_points(client, tournament, role, action)


@pytest.mark.sweep
def test_inspection_points_every_role_and_action(client, tournament):
    for role in ("rescue.committee", "soccer.committee"):
        for action in ("add_point", "set_checklist", "remove_point"):
            _inspection_points(client, tournament, role, action)


def _inspection_points(client, tournament, role, action):
    league = LeagueFactory(tournament=tournament, league_type="soccer")
    LeagueInspectionFactory(league=league, mode=None)
    first = seed_checklist(tournament, "infrared", _n("First rules"))
    second = seed_checklist(tournament, "vision", _n("Second rules"))
    point = InspectionPointFactory(league=league, checklist=first, name="Before play")
    data = {
        "add_point": {
            "action": "add_point",
            "league": league.abbrev,
            "name": "Extra point",
            "moment": "once",
            "checklist": second.pk,
        },
        "set_checklist": {
            "action": "set_checklist",
            "league": league.abbrev,
            "point": point.pk,
            "checklist": second.pk,
        },
        "remove_point": {"action": "remove_point", "league": league.abbrev, "point": point.pk},
    }[action]
    client.force_login(make_caller(role, tournament))
    setup = reverse("inspection:setup", kwargs={"slug": tournament.slug})
    # With and without the sport the caller pretends to act in.
    for query in ("", "?sport=soccer"):
        response = client.post(setup + query, data)
        if role == "soccer.committee":
            break
        assert response.status_code in (400, 403, 404)
    points = InspectionPoint.objects.filter(league=league)
    if role == "rescue.committee":
        assert list(points.values_list("pk", "name", "checklist_id", "active")) == [
            (point.pk, "Before play", first.pk, True)
        ]
        return
    assert response.status_code == 302
    if action == "add_point":
        assert points.filter(name="Extra point", checklist=second).exists()
    elif action == "set_checklist":
        point.refresh_from_db()
        assert point.checklist_id == second.pk
    else:
        assert not points.exists()


def test_a_checklist_another_sport_uses_needs_its_own_sport_and_every_league(client, tournament):
    """A Soccer point using a Rescue checklist: Soccer rights alone no longer change it, and
    Rescue rights alone never did. Three of the six role and operation cases."""
    for role, operation in (
        ("soccer.committee", "edit"),
        ("rescue.committee", "delete"),
        ("host", "delete"),
    ):
        _foreign_use(client, tournament, role, operation)


@pytest.mark.sweep
def test_a_checklist_another_sport_uses_every_role_and_operation(client, tournament):
    for role in ("soccer.committee", "rescue.committee", "host"):
        for operation in ("edit", "delete"):
            _foreign_use(client, tournament, role, operation)


def _foreign_use(client, tournament, role, operation):
    soccer = LeagueFactory(tournament=tournament, league_type="soccer")
    checklist = seed_checklist(tournament, "rescue_line", _n("Rescue rules"))
    item = ChecklistItemFactory(checklist=checklist, label="Rescue item")
    point = InspectionPointFactory(league=soccer, checklist=checklist)
    client.force_login(make_caller(role, tournament))
    if operation == "edit":
        path = reverse(
            "inspection:checklist_edit", kwargs={"slug": tournament.slug, "pk": checklist.pk}
        )
        data = editor_data(checklist, edits={item.key: {"label": "Changed"}})
    else:
        path = reverse("inspection:checklists", kwargs={"slug": tournament.slug})
        data = {"action": "delete", "checklist": checklist.pk, "replacement": "none"}
    response = client.post(path, data)
    item.refresh_from_db()
    checklist.refresh_from_db()
    still_used = InspectionPoint.objects.filter(pk=point.pk, checklist=checklist).exists()
    if role == "host":
        assert response.status_code == 302
        if operation == "edit":
            assert item.label == "Changed"
        else:
            assert checklist.archived and not still_used
    else:
        assert response.status_code == 403
        assert item.label == "Rescue item" and not checklist.archived and still_used
