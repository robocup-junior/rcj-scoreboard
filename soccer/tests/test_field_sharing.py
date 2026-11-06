"""Sharing a field between leagues from the app's field form (#377)."""

import datetime

import pytest
from auditlog.models import LogEntry
from django.contrib.messages import get_messages
from django.urls import reverse

from core.models import Field, Tournament
from core.tests.factories import FieldFactory, LeagueFactory, StageFactory
from soccer import scheduling
from soccer.models import Match
from soccer.schedule_forms import MatchScheduleForm
from soccer.tests.factories import FieldAvailabilityFactory
from soccer.tests.scheduling_helpers import at, eligible_referee, pending_match, scheduled_match
from tests.audit_guard import unlogged_writes
from tests.helpers import assert_access

pytestmark = pytest.mark.django_db


def _url(name, league, field=None):
    kwargs = {"slug": league.tournament.slug, "abbrev": league.abbrev}
    if field is not None:
        kwargs["pk"] = field.pk
    return reverse(f"tournament:{name}", kwargs=kwargs)


def _data(*leagues, name="Table 1", short_name="T1", **extra):
    scope = (
        {"scope": "listed", "leagues": [lg.pk for lg in leagues]} if leagues else {"scope": "any"}
    )
    return {"name": name, "short_name": short_name, **scope, **extra}


@pytest.fixture
def vis(tournament):
    return LeagueFactory(tournament=tournament, abbrev="VIS", name="Vision")


@pytest.fixture
def sir(tournament):
    return LeagueFactory(tournament=tournament, abbrev="SIR", name="Soccer Infrared")


def _played(match):
    # The result fields don't matter here: only the status decides whether a match blocks.
    with unlogged_writes("test data: a played match"):
        Match.objects.filter(pk=match.pk).update(status=Match.Status.COMPLETED)
    return match


def _shared_table(league, *leagues, name="Table 1"):
    field = FieldFactory(tournament=league.tournament, name=name)
    field.leagues.set([league, *leagues])
    FieldAvailabilityFactory(field=field, starts_at=datetime.time(9), ends_at=datetime.time(12))
    return field


def test_a_field_shared_from_the_form_serves_both_leagues(host_client, tournament, league, vis):
    LeagueFactory(tournament=tournament, abbrev="SIR")  # not ticked: must not see the field
    response = host_client.post(_url("field_create", league), _data(league, vis))
    assert response.status_code == 302
    table = Field.objects.get(name="Table 1")
    assert set(table.leagues.all()) == {league, vis}
    FieldAvailabilityFactory(field=table, starts_at=datetime.time(9), ends_at=datetime.time(12))

    for lg in (league, vis):
        page = host_client.get(_url("field_list", lg))
        assert [f.name for f in page.context["fields"]] == ["Table 1"]
        html = page.content.decode()
        assert ">Shared</span>" in html
        assert '<span title="Infrared">IR</span>, <span title="Vision">VIS</span>' in html
    sir = tournament.leagues.get(abbrev="SIR")
    assert not host_client.get(_url("field_list", sir)).context["fields"]

    # Auto-place puts each league's match on it, back to back.
    matches = []
    for lg in (league, vis):
        stage = StageFactory(league=lg, stage_type="round_robin")
        eligible_referee(lg)
        matches.append(pending_match(stage))
        assert scheduling.autoplace_stage(stage).placed_count == 1
    for match in matches:
        match.refresh_from_db()
        assert match.field == table
        # Manual scheduling offers it too.
        assert table in MatchScheduleForm(match=match).fields["field"].queryset
    assert matches[0].scheduled_start != matches[1].scheduled_start


def test_any_league_from_the_form_stores_an_empty_set(host_client, tournament, league, vis):
    response = host_client.post(_url("field_create", league), _data())
    assert response.url == _url("field_list", league)
    table = Field.objects.get(name="Table 1")
    assert not table.leagues.exists()
    for lg in (league, vis):
        html = host_client.get(_url("field_list", lg)).content.decode()
        assert "Table 1" in html
        assert "Any league" in html


def test_create_form_pre_ticks_the_current_league(host_client, league, vis):
    html = host_client.get(_url("field_create", league)).content.decode()
    assert "Leagues that play here" in html
    assert f'value="{league.pk}" class="form-check-input" id="id_leagues_0" checked' in html
    assert (
        f'value="{vis.pk}" class="form-check-input" id="id_leagues_1" data-table-type="">' in html
    )


def test_removing_a_league_with_unplayed_matches_is_refused(host_client, tournament, league, vis):
    table = _shared_table(league, vis)
    stage = StageFactory(league=vis)
    first = scheduled_match(stage, field=table, start=at(tournament, 9))
    second = scheduled_match(stage, field=table, start=at(tournament, 10))
    played = _played(scheduled_match(stage, field=table, start=at(tournament, 11)))

    response = host_client.post(_url("field_edit", league, table), _data(league))

    assert response.status_code == 400
    [error] = response.context["form"].errors["leagues"]
    assert error.startswith("VIS still has 2 unplayed matches on this field: ")
    assert first.code in error and second.code in error
    assert played.code not in error
    assert "keep VIS ticked" in error
    assert set(table.leagues.all()) == {league, vis}
    assert "Not saved" in response.content.decode()


def test_the_refusal_lists_ten_matches_then_counts_the_rest(host_client, tournament, league, vis):
    table = _shared_table(league, vis)
    stage = StageFactory(league=vis)
    for hour in range(11):
        scheduled_match(
            stage,
            field=table,
            start=at(tournament, 8 + hour // 2) + datetime.timedelta(minutes=30 * (hour % 2)),
        )

    response = host_client.post(_url("field_edit", league, table), _data(league))

    [error] = response.context["form"].errors["leagues"]
    assert error.startswith("VIS still has 11 unplayed matches on this field: ")
    assert "and 1 more" in error


def test_the_refusal_names_a_match_without_a_kickoff(host_client, tournament, league, vis):
    table = _shared_table(league, vis)
    match = pending_match(StageFactory(league=vis), field=table)

    response = host_client.post(_url("field_edit", league, table), _data(league))

    [error] = response.context["form"].errors["leagues"]
    assert f"{match.code} (no kickoff yet)" in error


def test_a_bye_does_not_block_removing_a_league(host_client, tournament, league, vis):
    table = _shared_table(league, vis)
    scheduled_match(StageFactory(league=vis), field=table, is_bye=True, away_team=None)

    response = host_client.post(_url("field_edit", league, table), _data(league))

    assert response.status_code == 302
    assert set(table.leagues.all()) == {league}


@pytest.mark.parametrize("stored", ["Not/A/Real_Zone", ""])
def test_the_refusal_survives_a_corrupt_stored_timezone(
    host_client, tournament, league, vis, stored
):
    """The match labels use the UTC fallback of ``tournament_tz``, not a 500."""
    table = _shared_table(league, vis)
    blocking = scheduled_match(StageFactory(league=vis), field=table, start=at(tournament, 9))
    with unlogged_writes("test data: a corrupt stored timezone"):
        Tournament.objects.filter(pk=tournament.pk).update(timezone=stored)

    response = host_client.post(_url("field_edit", league, table), _data(league))

    assert response.status_code == 400
    [error] = response.context["form"].errors["leagues"]
    assert f"{blocking.code} (" in error
    assert set(table.leagues.all()) == {league, vis}


def test_narrowing_an_any_league_field_checks_every_league_it_drops(
    host_client, tournament, league, vis
):
    table = FieldFactory(tournament=tournament, name="Table 1")
    match = scheduled_match(StageFactory(league=vis), field=table)
    response = host_client.post(_url("field_edit", league, table), _data(league))
    assert response.status_code == 400
    assert match.code in response.context["form"].errors["leagues"][0]
    assert not table.leagues.exists()


def test_removing_a_league_whose_matches_are_played_or_elsewhere_is_allowed(
    host_client, tournament, league, vis
):
    table = _shared_table(league, vis)
    other = FieldFactory(tournament=tournament, name="Table 2")
    stage = StageFactory(league=vis)
    _played(scheduled_match(stage, field=table))
    scheduled_match(stage, field=other)
    scheduled_match(StageFactory(league=league), field=table)  # IR stays ticked
    response = host_client.post(_url("field_edit", league, table), _data(league))
    assert response.status_code == 302
    assert list(table.leagues.all()) == [league]


def test_unticking_the_current_league_says_where_the_field_went(host_client, league, vis, sir):
    table = _shared_table(league, vis)
    response = host_client.post(_url("field_edit", league, table), _data(vis, sir))
    assert response.url == _url("field_list", league)
    [message] = get_messages(response.wsgi_request)
    in_order = ", ".join(lg.abbrev for lg in sorted([vis, sir], key=lambda lg: lg.order))
    assert str(message) == (
        "Table 1 no longer plays in IR, so it is not listed here any more. "
        f"Find it on the Fields pages of {in_order}."
    )
    assert host_client.get(_url("field_list", league)).context["fields"] == []
    assert host_client.get(_url("field_list", vis)).context["fields"] == [table]


def test_creating_a_field_for_other_leagues_returns_to_next(host_client, league, vis):
    data = _data(vis, next="/back/to/autoplace/")
    response = host_client.post(_url("field_create", league), data)
    assert response.url == "/back/to/autoplace/"
    [message] = get_messages(response.wsgi_request)
    assert "not listed on IR's Fields page" in str(message)


def test_edit_form_warns_that_unticking_hides_the_field_here(host_client, league, vis):
    table = _shared_table(league, vis)
    html = host_client.get(_url("field_edit", league, table)).content.decode()
    assert "Unticking IR takes this field off IR&#x27;s Fields page" in html


def test_league_changes_are_audit_logged_and_shown_in_activity(
    host_client, tournament, league, vis
):
    table = _shared_table(league)
    LogEntry.objects.all().delete()

    assert (
        host_client.post(_url("field_edit", league, table), _data(league, vis)).status_code == 302
    )
    assert host_client.post(_url("field_edit", league, table), _data()).status_code == 302

    changes = [
        e.changes_dict["leagues"]
        for e in LogEntry.objects.get_for_object(table).order_by("pk")
        if "leagues" in e.changes_dict
    ]
    assert changes[0] == {"type": "m2m", "operation": "add", "objects": [str(vis)]}
    assert changes[-1]["operation"] == "delete"
    assert set(changes[-1]["objects"]) == {str(league), str(vis)}
    entry = LogEntry.objects.get_for_object(table).latest("pk")
    assert entry.actor is not None
    html = host_client.get(reverse("tournament:activity", kwargs={"slug": tournament.slug}))
    assert f"added {vis}" in html.content.decode()
    assert f"removed {league}" in html.content.decode()


def test_only_field_managers_may_share_a_field(client_for, league, vis):
    table = _shared_table(league)
    url = _url("field_edit", league, table)
    assert_access(
        client_for, url, method="post", data=_data(league, vis), anon=404, viewer=403, scorer=403
    )
    assert list(table.leagues.all()) == [league]
    assert client_for("region_admin").post(url, _data(league, vis)).status_code == 302
    assert set(table.leagues.all()) == {league, vis}


def test_an_archive_that_lands_after_dispatch_still_refuses_the_edit(
    host_client, tournament, league, vis, monkeypatch
):
    """The edit re-reads ``is_archived`` on the tournament row it locks (#213)."""
    table = _shared_table(league, vis)
    # Dispatch's check saw a live tournament; the archive commits before the edit locks.
    monkeypatch.setattr("core.mixins.archive_lock", lambda *args, **kwargs: None)
    tournament.is_archived = True
    tournament.save()

    response = host_client.post(_url("field_edit", league, table), _data(league, name="Moved"))

    assert response.status_code == 423
    table.refresh_from_db()
    assert table.name == "Table 1"
    assert set(table.leagues.all()) == {league, vis}


def test_redirect_message_is_singular_for_one_league(host_client, league, vis):
    table = _shared_table(league, vis)
    response = host_client.post(_url("field_edit", league, table), _data(vis))
    [message] = get_messages(response.wsgi_request)
    assert str(message).endswith("Find it on the Fields page of VIS.")


def test_edit_help_on_an_any_league_field_explains_only_these_leagues(host_client, league):
    table = FieldFactory(tournament=league.tournament, name="Any 1")
    html = host_client.get(_url("field_edit", league, table)).content.decode()
    assert "Unticking IR" not in html
    assert "Choosing Only the leagues ticked below without IR takes this field off" in html


def test_delete_pages_warn_that_a_multi_league_field_is_shared(host_client, league, vis):
    table = _shared_table(league, vis)
    warning = host_client.get(_url("field_delete", league, table)).context["confirm_warning"]
    assert "This field is shared by IR, VIS. Deleting it removes it for all of them." in warning
    window = table.availability.get()
    url = reverse(
        "tournament:availability_delete",
        kwargs={
            "slug": league.tournament.slug,
            "abbrev": league.abbrev,
            "pk": table.pk,
            "aid": window.pk,
        },
    )
    warning = host_client.get(url).context["confirm_warning"]
    assert "This field is shared by IR, VIS." in warning
    table.leagues.set([league])
    assert (
        "shared"
        not in host_client.get(_url("field_delete", league, table)).context["confirm_warning"]
    )


def test_form_lists_same_sport_leagues_and_groups_others_under_their_discipline(
    host_client, tournament, league, vis
):
    rescue = LeagueFactory(tournament=tournament, abbrev="RSC", league_type="rescue")
    html = host_client.get(_url("field_create", league)).content.decode()
    before, _, after = html.partition('class="pl-title">Rescue')
    assert "(VIS)" in before and "(RSC)" not in before
    assert "(RSC)" in after
    # Another sport's league is still assignable.
    response = host_client.post(_url("field_create", league), _data(league, rescue))
    assert response.status_code == 302
    table = Field.objects.get(name="Table 1")
    assert set(table.leagues.all()) == {league, rescue}
    # Saved other-sport selections are visible and editable: ticked in their own group.
    html = host_client.get(_url("field_edit", league, table)).content.decode()
    assert f'value="{rescue.pk}" class="form-check-input" id="id_leagues_1" checked' in html or (
        "(RSC)" in html and "checked" in html.split("(RSC)")[0].rsplit("<input", 1)[1]
    )
