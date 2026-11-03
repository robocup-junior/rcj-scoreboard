"""Event blocks: model rules, the list editor, who may edit which block (#388 B3)."""

import datetime

import pytest
from auditlog.models import LogEntry
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.urls import reverse

from core.models import EventBlock
from core.tests.factories import LeagueFactory, make_event_block

pytestmark = pytest.mark.django_db

T = datetime.time


def block(tournament, **kwargs):
    defaults = {
        "name": "Opening ceremony",
        "date": tournament.start_date,
        "starts_at": T(9),
        "ends_at": T(9, 45),
        "kind": "blocked",
        "grid_after": "restart",
    }
    return make_event_block(tournament=tournament, **{**defaults, **kwargs})


def payload(tournament, **extra):
    league = extra.pop("league", None)
    if league is not None and "leagues" not in extra:
        extra["leagues"] = [league] if league != "" else []
    return {
        "name": "Group photo",
        "date": tournament.start_date.isoformat(),
        "starts_at": "11:00",
        "ends_at": "11:15",
        "kind": "blocked",
        "leagues": [],
        "grid_after": "restart",
        "custom_start": "",
        **extra,
    }


def url(name, tournament, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tournament.slug, **kwargs})


# --- the model -----------------------------------------------------------------------


@pytest.mark.parametrize(
    "kwargs",
    [
        pytest.param({"ends_at": T(9)}, id="ends-not-after-start"),
        pytest.param({"kind": "bogus"}, id="unknown-kind"),
        pytest.param({"grid_after": ""}, id="blocked-needs-grid-after"),
        pytest.param({"kind": "lunch", "grid_after": "restart"}, id="lunch-has-no-grid-after"),
        pytest.param({"kind": "info", "grid_after": "keep"}, id="info-has-no-grid-after"),
        pytest.param({"grid_after": "custom"}, id="custom-needs-a-start"),
        pytest.param({"grid_after": "restart", "custom_start": T(10)}, id="start-only-for-custom"),
        pytest.param(
            {"grid_after": "custom", "custom_start": T(9, 30)}, id="custom-start-before-end"
        ),
    ],
)
def test_database_refuses_inconsistent_blocks(tournament, kwargs):
    with pytest.raises(IntegrityError), transaction.atomic():
        block(tournament, **kwargs)


def test_valid_kinds_are_accepted(tournament):
    block(tournament, grid_after="custom", custom_start=T(10))
    block(tournament, name="Lunch", kind="lunch", grid_after="", starts_at=T(12), ends_at=T(13))
    block(tournament, name="Awards", kind="info", grid_after="", starts_at=T(15), ends_at=T(16))
    assert EventBlock.objects.count() == 3


def test_clean_keeps_dates_inside_the_tournament(tournament):
    outside = tournament.end_date + datetime.timedelta(days=1)
    with pytest.raises(ValidationError) as error:
        EventBlock(
            tournament=tournament,
            name="x",
            date=outside,
            starts_at=T(9),
            ends_at=T(10),
            grid_after="keep",
        ).full_clean()
    assert "date" in error.value.message_dict


def test_a_block_cannot_name_a_league_of_another_tournament(tournament):
    one = block(tournament)
    with pytest.raises(ValueError):
        one.leagues.add(LeagueFactory())


def test_deleting_a_league_removes_its_blocks(tournament, league):
    block(tournament, league=league)
    kept = block(tournament, name="Global")
    league.delete()
    assert list(EventBlock.objects.all()) == [kept]


def test_deleting_a_league_only_narrows_a_block_for_several(tournament, league):
    other = LeagueFactory(tournament=tournament)
    several = block(tournament, leagues=[league, other])
    league.delete()
    assert EventBlock.objects.get().league_ids == {other.pk}
    assert several.pk == EventBlock.objects.get().pk


def test_lunches_clash_only_when_they_share_a_league(host_client, tournament):
    a, b, c = (LeagueFactory(tournament=tournament, abbrev=x) for x in ("LA", "LB", "LC"))
    create = url("event_block_create", tournament)
    lunch = {"kind": "lunch", "name": "Lunch", "starts_at": "12:00", "ends_at": "13:00"}
    assert (
        host_client.post(create, payload(tournament, leagues=[a.pk, b.pk], **lunch)).status_code
        == 302
    )
    assert host_client.post(create, payload(tournament, leagues=[c.pk], **lunch)).status_code == 302
    assert host_client.post(create, payload(tournament, leagues=[b.pk], **lunch)).status_code == 400
    # A lunch for every league may sit beside league lunches, but not beside another global one.
    assert host_client.post(create, payload(tournament, **lunch)).status_code == 302
    assert host_client.post(create, payload(tournament, **lunch)).status_code == 400


def test_a_block_for_several_leagues_applies_to_each_and_the_list_names_them(
    host_client, tournament
):
    a, b, c = (LeagueFactory(tournament=tournament, abbrev=x) for x in ("LA", "LB", "LC"))
    response = host_client.post(
        url("event_block_create", tournament), payload(tournament, leagues=[a.pk, c.pk])
    )
    assert response.status_code == 302
    created = EventBlock.objects.get()
    assert created.league_ids == {a.pk, c.pk}
    assert created.applies_to(a.pk) and created.applies_to(c.pk) and not created.applies_to(b.pk)
    html = host_client.get(url("event_block_list", tournament)).content.decode()
    assert "LA, LC" in html and "LB" not in html.split("Applies to")[1]


def test_committee_needs_every_league_of_a_multi_league_block(
    client_for, tournament, soccer_league, rescue_league
):
    both = block(tournament, leagues=[soccer_league, rescue_league])
    committee = client_for("soccer.committee")
    assert committee.get(url("event_block_edit", tournament, pk=both.pk)).status_code == 403
    assert committee.post(url("event_block_delete", tournament, pk=both.pk)).status_code == 403
    create = url("event_block_create", tournament)
    two = payload(tournament, leagues=[soccer_league.pk, rescue_league.pk])
    assert committee.post(create, two).status_code == 400


def test_the_form_offers_a_committee_only_its_leagues(
    client_for, tournament, soccer_league, rescue_league
):
    html = (
        client_for("soccer.committee").get(url("event_block_create", tournament)).content.decode()
    )
    assert f'value="{soccer_league.pk}"' in html
    assert f'value="{rescue_league.pk}"' not in html


def test_kind_choices_include_soft(host_client, tournament):
    html = host_client.get(url("event_block_create", tournament)).content.decode()
    assert 'value="soft"' in html


# --- the list editor -----------------------------------------------------------------


def test_host_creates_edits_and_deletes_a_global_block(host_client, tournament):
    response = host_client.post(url("event_block_create", tournament), payload(tournament))
    assert response.status_code == 302
    created = EventBlock.objects.get()
    assert created.is_global and created.grid_after == "restart"

    edit = url("event_block_edit", tournament, pk=created.pk)
    response = host_client.post(
        edit, payload(tournament, name="Photo", grid_after="custom", custom_start="11:30")
    )
    assert response.status_code == 302
    created.refresh_from_db()
    assert (created.name, created.grid_after, created.custom_start) == (
        "Photo",
        "custom",
        T(11, 30),
    )

    assert host_client.post(url("event_block_delete", tournament, pk=created.pk)).status_code == 302
    assert not EventBlock.objects.exists()


def test_writes_are_audited(host_client, tournament):
    host_client.post(url("event_block_create", tournament), payload(tournament))
    created = EventBlock.objects.get()
    host_client.post(
        url("event_block_edit", tournament, pk=created.pk), payload(tournament, name="Renamed")
    )
    host_client.post(url("event_block_delete", tournament, pk=created.pk))
    actions = list(
        LogEntry.objects.filter(object_pk=str(created.pk), content_type__model="eventblock")
        .order_by("pk")
        .values_list("action", flat=True)
    )
    assert actions == [LogEntry.Action.CREATE, LogEntry.Action.UPDATE, LogEntry.Action.DELETE]


def test_lunch_and_info_ignore_the_grid_fields(host_client, tournament):
    host_client.post(
        url("event_block_create", tournament),
        payload(tournament, kind="lunch", grid_after="custom", custom_start="12:30"),
    )
    lunch = EventBlock.objects.get()
    assert (lunch.grid_after, lunch.custom_start) == ("", None)


def test_second_lunch_on_a_day_is_a_form_error(host_client, tournament):
    lunch = payload(tournament, kind="lunch", name="Lunch", starts_at="12:00", ends_at="13:00")
    assert host_client.post(url("event_block_create", tournament), lunch).status_code == 302
    response = host_client.post(url("event_block_create", tournament), lunch)
    assert response.status_code == 400
    assert b"already a lunch window" in response.content
    assert EventBlock.objects.count() == 1


def test_form_refuses_bad_times_and_custom_start(host_client, tournament):
    bad_times = payload(tournament, starts_at="11:00", ends_at="10:00")
    assert host_client.post(url("event_block_create", tournament), bad_times).status_code == 400
    early_custom = payload(tournament, grid_after="custom", custom_start="11:05")
    assert host_client.post(url("event_block_create", tournament), early_custom).status_code == 400
    assert not EventBlock.objects.exists()


def test_list_groups_by_day_and_shows_scope(host_client, tournament, league):
    block(tournament, name="Ceremony")
    block(tournament, name="SO photo", league=league, starts_at=T(11), ends_at=T(11, 15))
    html = host_client.get(url("event_block_list", tournament)).content.decode()
    assert "Ceremony" in html and "Every league" in html and league.abbrev in html


# --- who may edit what ---------------------------------------------------------------


@pytest.fixture
def soccer_league(tournament):
    return LeagueFactory(tournament=tournament, league_type="soccer", abbrev="SOC")


@pytest.fixture
def rescue_league(tournament):
    return LeagueFactory(tournament=tournament, league_type="rescue", abbrev="RES")


def test_committee_edits_blocks_scoped_to_its_leagues_only(
    client_for, tournament, soccer_league, rescue_league
):
    mine = block(tournament, name="Mine", league=soccer_league)
    theirs = block(tournament, name="Rescue's", league=rescue_league)
    global_block = block(tournament, name="Everyone")
    committee = client_for("soccer.committee")

    assert committee.get(url("event_block_list", tournament)).status_code == 200
    assert committee.get(url("event_block_edit", tournament, pk=mine.pk)).status_code == 200
    assert committee.get(url("event_block_edit", tournament, pk=theirs.pk)).status_code == 403
    assert committee.get(url("event_block_edit", tournament, pk=global_block.pk)).status_code == 403
    for pk in (theirs.pk, global_block.pk):
        assert committee.post(url("event_block_delete", tournament, pk=pk)).status_code == 403
    assert committee.post(url("event_block_delete", tournament, pk=mine.pk)).status_code == 302
    assert set(EventBlock.objects.values_list("name", flat=True)) == {"Rescue's", "Everyone"}


def test_committee_creates_only_for_its_own_leagues(
    client_for, tournament, soccer_league, rescue_league
):
    committee = client_for("soccer.committee")
    create = url("event_block_create", tournament)
    assert committee.post(create, payload(tournament)).status_code == 400  # no league: global
    assert committee.post(create, payload(tournament, league=rescue_league.pk)).status_code == 400
    assert not EventBlock.objects.exists()
    assert committee.post(create, payload(tournament, league=soccer_league.pk)).status_code == 302
    assert EventBlock.objects.get().league_ids == {soccer_league.pk}


def test_committee_cannot_move_its_block_to_another_scope(
    client_for, tournament, soccer_league, rescue_league
):
    mine = block(tournament, league=soccer_league)
    committee = client_for("soccer.committee")
    edit = url("event_block_edit", tournament, pk=mine.pk)
    assert committee.post(edit, payload(tournament, league="")).status_code == 400
    assert committee.post(edit, payload(tournament, league=rescue_league.pk)).status_code == 400
    mine.refresh_from_db()
    assert mine.league_ids == {soccer_league.pk}


def test_host_edits_every_block(host_client, tournament, soccer_league, rescue_league):
    for league in (None, soccer_league, rescue_league):
        existing = block(tournament, name=f"b-{league}", league=league)
        response = host_client.post(
            url("event_block_edit", tournament, pk=existing.pk),
            payload(tournament, league=league.pk if league else ""),
        )
        assert response.status_code == 302


@pytest.mark.parametrize("role", ["scorer", "viewer", "soccer.scorekeeper"])
def test_result_staff_and_outsiders_cannot_edit(client_for, tournament, role):
    existing = block(tournament)
    other = client_for(role)
    assert other.post(url("event_block_create", tournament), payload(tournament)).status_code == 403
    assert other.post(url("event_block_edit", tournament, pk=existing.pk)).status_code == 403
    assert other.post(url("event_block_delete", tournament, pk=existing.pk)).status_code == 403


def test_blocks_of_another_tournament_are_not_reachable(host_client, tournament):
    foreign = block(LeagueFactory().tournament)
    assert host_client.get(url("event_block_edit", tournament, pk=foreign.pk)).status_code == 404


def test_archived_tournament_refuses_writes_with_423(host_client, tournament):
    existing = block(tournament)
    tournament.is_archived = True
    tournament.save()
    assert (
        host_client.post(url("event_block_create", tournament), payload(tournament)).status_code
        == 423
    )
    edit = url("event_block_edit", tournament, pk=existing.pk)
    assert host_client.post(edit, payload(tournament, name="x")).status_code == 423
    assert (
        host_client.post(url("event_block_delete", tournament, pk=existing.pk)).status_code == 423
    )
    assert host_client.get(url("event_block_list", tournament)).status_code == 200
    existing.refresh_from_db()
    assert existing.name == "Opening ceremony"


# --- the public / not-public choice (#411) -----------------------------------------------------


def test_new_blocks_are_public_by_default_and_the_toggle_is_near_the_top(host_client, tournament):
    assert block(tournament).public is True
    response = host_client.get(url("event_block_create", tournament))
    form = response.context["form"]
    assert form["public"].value() is True
    assert list(form.fields)[:2] == ["name", "public"]
    html = response.content.decode()
    assert 'name="public"' in html and "checked" in html.split('name="public"')[1].split(">")[0]
    assert "shown on public schedules and in team calendar feeds" in html
    assert "Lunch and blocked periods always appear in team feeds." in html
    assert html.index('name="public"') < html.index('name="date"')


def test_the_public_choice_is_saved_on_create_and_edit(host_client, tournament):
    host_client.post(url("event_block_create", tournament), payload(tournament, public="on"))
    created = EventBlock.objects.get()
    assert created.public is True
    host_client.post(url("event_block_edit", tournament, pk=created.pk), payload(tournament))
    created.refresh_from_db()
    assert created.public is False
