"""P-C20: the audience tree. The value encoding, the rules of the tree (F section 1), the form
field and the live list, and the readers that moved from the scope fields to the audience."""

import datetime
import json

import pytest
from django.urls import reverse
from django.utils import timezone

from core import audience as aud
from core import audience_readers
from core.forms.team_event import EditEventForm
from core.models import NotificationSettings, TeamEvent
from core.notifications import optin as optins
from core.team_events.display import events_for_staff
from core.team_events.notify import team_event_items
from core.team_events.service import staff_event_spans
from core.team_events.writes import save_team_event
from core.tests.audience_helpers import build_world
from core.tests.factories import (
    LeagueFactory,
    TeamFactory,
)
from soccer.tests.factories import MatchFactory, RefereeFactory, RefereeLeagueEligibilityFactory
from tests.world import module_world

pytestmark = pytest.mark.django_db

world = module_world(build_world)  # a tournament with leagues, teams, people


@pytest.fixture
def tournament(world):
    return world["tournament"]


def at(tournament, hour, minute=0):
    tz = datetime.UTC
    return datetime.datetime.combine(tournament.start_date, datetime.time(hour, minute), tzinfo=tz)


def event_data(tournament, **extra):
    return {
        "name": "Briefing",
        "kind": "briefing",
        "starts_at": at(tournament, 10),
        "ends_at": at(tournament, 11),
        **extra,
    }


def directory(tournament):
    return aud.Directory(tournament)


# --- the value encoding ------------------------------------------------------------------


def test_every_value_kind_round_trips(tournament, world):
    values = [
        "d:rescue",
        f"l:teams:{world['se'].pk}",
        f"l:referees:{world['sl'].pk}",
        f"l:volunteers:{world['se'].pk}",
        f"t:{world['teams']['sl'][0].pk}",
        f"r:{world['anna'].pk}",
        f"v:{world['lena'].pk}",
        "g:volunteers",
        "s:volunteers:soccer",
        "c:soccer:member",
        f"u:{world['grant'].user_id}",
    ]
    audience = aud.from_values(values, tournament)
    again = aud.from_values(aud.to_values(audience), tournament)
    assert again == audience
    assert audience["disciplines"] == ["rescue"] and audience["everyone"] is False
    assert audience["people"] == [world["grant"].user_id]


# --- the rules of the tree ---------------------------------------------------------------


def test_unticking_mentors_notifies_members_only(tournament, world):
    both = aud.from_values([f"l:teams:{world['se'].pk}"], tournament)
    members = aud.from_values([f"l:teams:{world['se'].pk}", "c:soccer:member"], tournament)
    assert members["sections"][0]["contacts"] == ["member"]
    assert aud.resolve(tournament, both).counts["mentors"] == 2
    got = aud.resolve(tournament, members).counts
    assert got["members"] == 1 and got["mentors"] == 0
    # A whole discipline keeps the choice too.
    whole = aud.from_values(["d:soccer", "c:soccer:mentor"], tournament)
    assert whole["contacts"] == {"soccer": ["mentor"]}
    counts = aud.resolve(tournament, whole).counts
    assert counts["members"] == 0 and counts["mentors"] == 2


# --- the live list -----------------------------------------------------------------------


def test_the_preview_counts_distinct_people_and_names_the_named(host_client, tournament, world):
    url = reverse("tournament:audience_preview", kwargs={"slug": tournament.slug})
    values = [f"l:teams:{world['se'].pk}", "s:referees:soccer", f"u:{world['grant'].user_id}"]
    got = host_client.get(url, {"audience": values}).json()
    assert got["lines"][0].startswith("2 teams") and "2 referees" in got["lines"][1]
    assert got["lines"][-1] == (
        world["grant"].user.get_full_name().strip() or world["grant"].user.email
    )
    # A person a ticked group already reaches is "already included".
    again = host_client.get(
        url, {"audience": ["d:soccer", f"u:{world['grant'].user_id}", f"r:{world['anna'].pk}"]}
    ).json()
    assert f"u:{world['grant'].user_id}" in again["included"]
    assert f"r:{world['anna'].pk}" in again["included"]


# --- the form field ----------------------------------------------------------------------


def form(tournament, host=True, **data):
    kwargs = {
        "tournament": tournament,
        "leagues": list(tournament.leagues.all()),
        "can_global": host,
    }
    day = tournament.start_date.isoformat()
    item = {"start": f"{day}T10:00", "end": f"{day}T11:00", "tables": []}
    base = {"name": "Briefing", "kind": "briefing", "items_json": json.dumps([item]), **data}
    return EditEventForm(base, **kwargs)


def test_the_field_cleans_to_the_audience_and_renders_the_tree(tournament, world):
    f = form(tournament, audience=["s:referees:soccer", "c:soccer:member"])
    assert f.is_valid(), f.errors
    assert f.cleaned_data["audience"]["sections"][0]["kind"] == "referees"
    html = str(f["audience"])
    assert "data-audience-tree" in html and "data-picklist" in html
    assert 'value="s:referees:soccer"' in html and "Additionally include these people" in html
    assert 'name="audience__contacts"' in html


def test_nothing_ticked_is_an_error_and_foreign_values_too(tournament, world):
    f = form(tournament)
    assert not f.is_valid() and "Choose who it is for" in str(f.errors["audience"])
    other = TeamFactory(league=LeagueFactory(league_type="soccer"))
    f = form(tournament, audience=["everyone", f"t:{other.pk}"])
    assert not f.is_valid() and "of this tournament" in str(f.errors["audience"])


def test_only_hosts_may_tick_everyone_or_name_no_league(tournament, world):
    assert not form(tournament, host=False, audience=["everyone"]).is_valid()
    assert not form(tournament, host=False, audience=[f"u:{world['grant'].user_id}"]).is_valid()
    assert form(tournament, host=False, audience=["s:referees:soccer"]).is_valid()


# --- the save: the audience is the source ------------------------------------------------


# --- the readers -------------------------------------------------------------------------


def test_a_referee_who_becomes_eligible_later_is_busy_and_notified(tournament, world):
    NotificationSettings.objects.create(tournament=tournament, enabled=True)
    audience = aud.from_values([f"l:referees:{world['se'].pk}"], tournament)
    saved = save_team_event(tournament, event_data(tournament, audience=audience), confirm=True)
    saved.published_at = timezone.now()
    saved.save(update_fields=["published_at"])
    late = RefereeFactory(tournament=tournament, person__email="late@a.test")
    optins.record_optin(tournament, "late@a.test", source="host")
    assert late.pk not in audience_readers.referee_ids(
        TeamEvent.objects.get(pk=saved.pk), directory(tournament)
    )
    RefereeLeagueEligibilityFactory(referee=late, league=world["se"])
    assert late.pk in audience_readers.referee_ids(
        TeamEvent.objects.get(pk=saved.pk), directory(tournament)
    )
    assert late.pk in staff_event_spans(tournament)
    assert ("referee", late.pk) in {i.scope for i in team_event_items(tournament)}
    mine = events_for_staff(tournament, referee_ids=[late.pk], include_draft=True)
    assert [e.pk for e in mine] == [saved.pk]


def test_only_the_ticked_contact_kinds_are_told(tournament, world):
    NotificationSettings.objects.create(tournament=tournament, enabled=True)
    audience = aud.from_values([f"l:teams:{world['se'].pk}", "c:soccer:member"], tournament)
    saved = save_team_event(
        tournament, event_data(tournament, kind="interview", audience=audience), confirm=True
    )
    saved.published_at = timezone.now()
    saved.save(update_fields=["published_at"])
    scopes = {i.scope for i in team_event_items(tournament)}
    team = world["teams"]["se"][0]
    assert ("team_member", team.pk) in scopes and ("team", team.pk) not in scopes
    assert ("team_mentor", team.pk) not in scopes


def test_a_busy_referee_in_a_match_is_warned_for_an_audience_event(tournament, world):
    from core.team_events.overlaps import overlap_warnings
    from core.team_events.writes import _probe

    match = MatchFactory(
        stage__league=world["se"],
        scheduled_start=at(tournament, 10, 30),
    )
    from soccer.tests.factories import MatchRefereeFactory

    MatchRefereeFactory(match=match, referee=world["anna"])
    audience = aud.from_values([f"l:referees:{world['se'].pk}"], tournament)
    data = event_data(tournament, audience=audience)
    probe = _probe(tournament, data, key=1)
    assert world["anna"].pk in probe.staff_referee_ids
    warnings = overlap_warnings(tournament, [probe])[1]
    assert any("referees" in w.text for w in warnings)


# --- parity with the scope fields --------------------------------------------------------


def test_an_old_event_with_no_scope_still_reaches_only_the_teams(tournament, world):
    """The old scope fields' Everyone was every team, never the referees and volunteers: an
    audience carried over from them (0055, ``from_scope``, an old snapshot) keeps that."""
    from core.team_events.service import _team_rows

    rows = _team_rows([tournament.pk])
    directory = aud.Directory(tournament)
    for a in (
        aud.from_scope(),
        aud.from_scope(disciplines=["soccer"]),
        audience_readers.from_scope_ids(directory),
    ):
        assert a["teams_only"] is True
        got = aud.resolve(tournament, a)
        assert got.teams == audience_readers.team_ids_in(a, rows) and got.teams
        assert not (got.referees or got.volunteers or got.users)
        assert audience_readers.referee_ids(a, tournament=tournament) == set()
        assert audience_readers.user_ids(a, tournament=tournament) == set()
        assert "everyone" not in aud.to_values(a)
    # The tree shows the old Everyone as the teams headings, and a save from it keeps them.
    shown = aud.to_values(aud.from_scope(), set(directory.by_discipline))
    assert "s:teams:soccer" in shown
    unknown: list = []
    again = aud.from_values(shown, tournament, unknown=unknown)
    assert not unknown and aud.resolve(tournament, again).teams == got.teams
    # Named people still count, and an Everyone ticked in the tree means everyone.
    named = aud.from_scope(referees=[world["anna"]])
    assert audience_readers.referee_ids(named, tournament=tournament) == {world["anna"].pk}
    ticked = aud.resolve(tournament, aud.from_values(["everyone"], tournament))
    assert world["anna"].pk in ticked.referees and ticked.volunteers
