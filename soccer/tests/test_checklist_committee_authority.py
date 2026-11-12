"""A sport committee's generic setup capability must not edit another sport's live rules."""

import pytest
from django.urls import reverse

from core.tests.factories import LeagueFactory, TournamentFactory
from soccer.inspection_checklists import add_item, seed_checklist
from soccer.models import InspectionChecklist
from soccer.tests.factories import InspectionPointFactory
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("caller_sport", ["soccer", "rescue"])
@pytest.mark.parametrize("own_sport", [True, False], ids=["own", "opposite"])
@pytest.mark.parametrize("operation", ["edit", "archive"])
def test_committee_changes_only_its_own_sports_live_checklist(
    client, caller_sport, own_sport, operation
):
    tournament = TournamentFactory()
    leagues = {
        sport: LeagueFactory(tournament=tournament, league_type=sport)
        for sport in ("soccer", "rescue")
    }
    checklists = {
        sport: seed_checklist(
            tournament, "infrared" if sport == "soccer" else "rescue", f"{sport} live rules"
        )
        for sport in leagues
    }
    # Rescue's starting template is deliberately empty; configure a real item to edit.
    add_item(checklists["rescue"], label="Rescue setup check", kind="bool")
    points = {
        sport: InspectionPointFactory(league=leagues[sport], checklist=checklists[sport])
        for sport in leagues
    }
    target_sport = (
        caller_sport if own_sport else ("rescue" if caller_sport == "soccer" else "soccer")
    )
    checklist, point = checklists[target_sport], points[target_sport]
    item = checklist.items.order_by("position", "pk").first()
    assert item is not None
    label_before = item.label
    client.force_login(make_caller(f"{caller_sport}.committee", tournament))
    if operation == "edit":
        url = reverse(
            "soccer:inspection_checklist_edit", kwargs={"slug": tournament.slug, "pk": checklist.pk}
        )
        posted = {
            "action": "update_item",
            "item": item.pk,
            "label": "Changed by this committee",
            "active": "1",
        }
        replacement = None
    else:
        replacement = seed_checklist(
            tournament,
            "vision" if target_sport == "soccer" else "rescue",
            f"{target_sport} replacement",
        )
        url = reverse(
            "soccer:inspection_checklist_delete",
            kwargs={"slug": tournament.slug, "pk": checklist.pk},
        )
        posted = {"replacement": replacement.pk}
    response = client.post(url, posted)
    checklist.refresh_from_db()
    point.refresh_from_db()
    item.refresh_from_db()
    if own_sport:
        assert response.status_code == 302
        if operation == "edit":
            assert item.label == "Changed by this committee" and not checklist.archived
            assert point.checklist_id == checklist.pk
        else:
            assert checklist.archived and point.checklist_id == replacement.pk
    else:
        assert response.status_code in (403, 404), (
            f"opposite-sport POST returned {response.status_code}; label changed={item.label != label_before}; "
            f"archived={checklist.archived}; attached point moved={point.checklist_id != checklist.pk}"
        )
        assert item.label == label_before and not checklist.archived
        assert point.checklist_id == checklist.pk


@pytest.mark.parametrize("caller_sport", ["soccer", "rescue"])
def test_foreign_type_remains_a_reusable_source_for_only_the_callers_own_points(
    client, caller_sport
):
    tournament = TournamentFactory()
    other_sport = "rescue" if caller_sport == "soccer" else "soccer"
    own_league = LeagueFactory(tournament=tournament, league_type=caller_sport)
    other_league = LeagueFactory(tournament=tournament, league_type=other_sport)
    old = seed_checklist(tournament, "infrared", "Old source")
    source = seed_checklist(
        tournament, "rescue" if other_sport == "rescue" else "vision", "Reusable source"
    )
    add_item(source, label="Shared rules to read", kind="bool")
    own_point = InspectionPointFactory(league=own_league, checklist=old)
    other_point = InspectionPointFactory(league=other_league, checklist=old)
    InspectionPointFactory(league=other_league, checklist=source, name="Foreign usage")
    client.force_login(make_caller(f"{caller_sport}.committee", tournament))
    detail = reverse(
        "soccer:inspection_checklist_edit", kwargs={"slug": tournament.slug, "pk": source.pk}
    )
    page = client.get(detail)
    assert page.status_code == 200 and b"Shared rules to read" in page.content
    assert page.context["can_change"] is False
    assert b'class="border-0 p-0 m-0" disabled' in page.content
    copied = client.post(
        reverse(
            "soccer:inspection_checklist_copy", kwargs={"slug": tournament.slug, "pk": source.pk}
        )
    )
    assert copied.status_code == 302
    clone = InspectionChecklist.objects.get(tournament=tournament, name="Reusable source (copy)")
    assert clone.content() == source.content()
    assert not clone.points.exists()
    settings = reverse("tournament:setup_inspection", kwargs={"slug": tournament.slug})
    assert client.get(settings, {"assign": source.pk}).status_code == 200
    data = {"action": "assign", "assign_checklist": source.pk, "target": "existing"}
    assert client.post(settings, {**data, "existing": own_point.pk}).status_code == 302
    own_point.refresh_from_db()
    assert own_point.checklist_id == source.pk
    assert client.post(settings, {**data, "existing": other_point.pk}).status_code == 400
    other_point.refresh_from_db()
    assert other_point.checklist_id == old.pk


@pytest.mark.parametrize("active", [True, False], ids=["active-point", "inactive-point"])
@pytest.mark.parametrize("operation", ["edit", "archive"])
@pytest.mark.parametrize("role", ["soccer.committee", "host"])
def test_shared_mutation_needs_every_attached_league_including_inactive(
    client, active, operation, role
):
    tournament = TournamentFactory()
    checklist = seed_checklist(tournament, "infrared", "Shared checklist")
    own = LeagueFactory(tournament=tournament, league_type="soccer")
    other = LeagueFactory(tournament=tournament, league_type="rescue")
    own_point = InspectionPointFactory(league=own, checklist=checklist)
    other_point = InspectionPointFactory(league=other, checklist=checklist, active=active)
    version = checklist.current_version()
    item = checklist.items.first()
    before = item.label
    replacement = seed_checklist(tournament, "vision", "Replacement")
    client.force_login(make_caller(role, tournament))
    name = "inspection_checklist_edit" if operation == "edit" else "inspection_checklist_delete"
    path = reverse(f"soccer:{name}", kwargs={"slug": tournament.slug, "pk": checklist.pk})
    data = (
        {"action": "update_item", "item": item.pk, "label": "Changed", "active": "1"}
        if operation == "edit"
        else {"replacement": replacement.pk}
    )
    response = client.post(path, data)
    item.refresh_from_db()
    checklist.refresh_from_db()
    own_point.refresh_from_db()
    other_point.refresh_from_db()
    if role == "host":
        assert response.status_code == 302
        if operation == "edit":
            assert item.label == "Changed" and not checklist.archived
        else:
            assert (
                checklist.archived
                and own_point.checklist_id == other_point.checklist_id == replacement.pk
            )
    else:
        assert response.status_code in (403, 404)
        assert item.label == before and not checklist.archived
        assert own_point.checklist_id == other_point.checklist_id == checklist.pk
    version.refresh_from_db()
    assert version.items[0]["label"] == before


@pytest.mark.parametrize("role", ["soccer.committee", "rescue.committee"])
@pytest.mark.parametrize("operation", ["edit", "archive"])
def test_unused_checklist_retains_generic_configure_permission(client, role, operation):
    tournament = TournamentFactory()
    foreign_template = "rescue" if role == "soccer.committee" else "infrared"
    checklist = seed_checklist(tournament, foreign_template, "Unused foreign classification")
    item = add_item(checklist, label="Unused item", kind="bool")
    version = checklist.current_version()
    client.force_login(make_caller(role, tournament))
    name = "inspection_checklist_edit" if operation == "edit" else "inspection_checklist_delete"
    path = reverse(f"soccer:{name}", kwargs={"slug": tournament.slug, "pk": checklist.pk})
    data = (
        {"action": "update_item", "item": item.pk, "label": "Editable unused", "active": "1"}
        if operation == "edit"
        else {}
    )
    assert client.post(path, data).status_code == 302
    item.refresh_from_db()
    checklist.refresh_from_db()
    assert (item.label == "Editable unused") if operation == "edit" else checklist.archived
    version.refresh_from_db()
    assert any(row["label"] == "Unused item" for row in version.items)
