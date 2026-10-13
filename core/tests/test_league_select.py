"""The catalog league picker at /t/<slug>/leagues/select/."""

import pytest
from django.contrib.messages import get_messages
from django.db import IntegrityError
from django.urls import reverse

from core.league_catalog import CATALOG
from core.models import League
from core.tests.factories import FieldFactory, LeagueFactory, StageFactory, TeamFactory
from core.views import league as league_views
from soccer.tests.factories import RefereeFactory
from tests.helpers import assert_access

pytestmark = pytest.mark.django_db


def _url(tournament):
    return reverse("tournament:league_select", kwargs={"slug": tournament.slug})


def _abbrevs(tournament):
    return list(tournament.leagues.order_by("order").values_list("abbrev", flat=True))


def _rows(response):
    return {row.entry.abbrev: row for row in response.context["rows"]}


def _messages(response):
    return [str(m) for m in get_messages(response.wsgi_request)]


def test_catalog_lists_every_league_and_only_soccer_is_selectable():
    assert [(entry.abbrev, entry.selectable) for entry in CATALOG] == [
        ("OPEN", True),
        ("LW", True),
        ("ENTRY", True),
        ("LINE", False),
        ("LINEE", False),
        ("MAZE", False),
        ("MAZEE", False),
        ("SIM", False),
        ("ONSTAGE", False),
        ("ONSTAGEE", False),
    ]
    assert len({entry.name for entry in CATALOG}) == len(CATALOG)
    for entry in CATALOG:
        League(name=entry.name, abbrev=entry.abbrev).clean_fields(exclude=["tournament", "order"])


def test_access(client_for, tournament):
    url = _url(tournament)
    assert_access(client_for, url, anon=404, viewer=404, editor=403, host=200, region_admin=200)
    assert_access(client_for, url, method="post", anon=404, viewer=404, editor=403, host=302)


def test_get_shows_soccer_enabled_and_the_rest_coming_soon(host_client, tournament):
    response = host_client.get(_url(tournament))
    rows = _rows(response)
    assert not rows["OPEN"].disabled
    assert not rows["OPEN"].checked
    assert rows["LINE"].disabled
    assert b"coming soon" in response.content


def test_ticking_creates_leagues_after_existing_ones_in_catalog_order(host_client, tournament):
    LeagueFactory(tournament=tournament, abbrev="CUSTOM", order=7)
    response = host_client.post(_url(tournament), {"leagues": ["LW", "OPEN"]})
    assert response.url == reverse("tournament:league_list", kwargs={"slug": tournament.slug})
    assert _abbrevs(tournament) == ["CUSTOM", "OPEN", "LW"]
    open_league = tournament.leagues.get(abbrev="OPEN")
    assert (open_league.name, open_league.order) == ("Soccer Open", 8)
    assert _messages(response) == ["Added OPEN, LW."]


def test_existing_catalog_leagues_show_ticked_and_resubmitting_is_a_no_op(host_client, tournament):
    LeagueFactory(tournament=tournament, abbrev="OPEN", name="Soccer Open")
    assert _rows(host_client.get(_url(tournament)))["OPEN"].checked
    response = host_client.post(_url(tournament), {"leagues": ["OPEN"]})
    assert _abbrevs(tournament) == ["OPEN"]
    assert _messages(response) == ["No changes to the leagues."]


def test_unticking_an_unused_league_deletes_it(host_client, tournament):
    LeagueFactory(tournament=tournament, abbrev="OPEN", name="Soccer Open")
    LeagueFactory(tournament=tournament, abbrev="LW", name="Soccer Lightweight")
    response = host_client.post(_url(tournament), {"leagues": ["LW"]})
    assert _abbrevs(tournament) == ["LW"]
    assert _messages(response) == ["Removed OPEN."]


@pytest.mark.parametrize(
    ("make_usage", "reason"),
    [
        (lambda league: TeamFactory(league=league), "1 team(s)"),
        (lambda league: StageFactory(league=league), "1 stage(s)"),
        (
            lambda league: FieldFactory(tournament=league.tournament).leagues.add(league),
            "1 field(s)",
        ),
    ],
)
def test_a_league_in_use_is_locked(host_client, tournament, make_usage, reason):
    league = LeagueFactory(tournament=tournament, abbrev="OPEN", name="Soccer Open")
    make_usage(league)
    row = _rows(host_client.get(_url(tournament)))["OPEN"]
    assert row.checked
    assert row.disabled
    assert reason in row.blocked
    # A disabled box is never posted: the league must survive its absence.
    host_client.post(_url(tournament), {})
    assert _abbrevs(tournament) == ["OPEN"]


def test_referee_eligibility_does_not_lock(host_client, tournament):
    league = LeagueFactory(tournament=tournament, abbrev="OPEN", name="Soccer Open")
    RefereeFactory(tournament=tournament).league_eligibilities.create(league=league)
    host_client.post(_url(tournament), {})
    assert _abbrevs(tournament) == []


def test_a_team_added_after_the_counts_were_read_keeps_the_league(
    host_client, tournament, monkeypatch
):
    league = LeagueFactory(tournament=tournament, abbrev="OPEN", name="Soccer Open")
    real_picker_rows = league_views._picker_rows

    def picker_rows_then_a_team_arrives(*args, **kwargs):
        result = real_picker_rows(*args, **kwargs)
        TeamFactory(league=league)
        return result

    monkeypatch.setattr(league_views, "_picker_rows", picker_rows_then_a_team_arrives)
    response = host_client.post(_url(tournament), {})
    assert _abbrevs(tournament) == ["OPEN"]
    assert _messages(response) == ["Kept OPEN: in use since the page loaded."]


def test_a_league_matches_by_name_when_its_abbrev_differs(host_client, tournament):
    LeagueFactory(tournament=tournament, abbrev="SO", name="soccer open")
    response = host_client.get(_url(tournament))
    row = _rows(response)["OPEN"]
    assert row.checked
    assert row.abbrev == "SO"
    assert response.context["custom_leagues"] == []
    host_client.post(_url(tournament), {"leagues": ["OPEN"]})
    assert _abbrevs(tournament) == ["SO"]


def test_custom_leagues_are_listed_and_left_alone(host_client, tournament):
    LeagueFactory(tournament=tournament, abbrev="IR", name="Infrared")
    response = host_client.get(_url(tournament))
    assert [league.abbrev for league in response.context["custom_leagues"]] == ["IR"]
    host_client.post(_url(tournament), {})
    assert _abbrevs(tournament) == ["IR"]


def test_a_taken_name_blocks_the_entry_and_a_forced_tick_creates_nothing(host_client, tournament):
    # Claimed by LW through its abbrev, so OPEN's name is taken by another entry's league.
    LeagueFactory(tournament=tournament, abbrev="LW", name="Soccer Open")
    row = _rows(host_client.get(_url(tournament)))["OPEN"]
    assert row.disabled
    assert "LW (Soccer Open) already uses" in row.blocked

    response = host_client.post(_url(tournament), {"leagues": ["OPEN", "ENTRY"]})
    assert response.status_code == 200
    assert "Can't add Soccer Open" in response.context["errors"][0]
    assert _rows(response)["ENTRY"].checked  # the host's ticks survive the re-render
    assert _abbrevs(tournament) == ["LW"]


def test_tampered_ticks_for_disabled_or_unknown_entries_are_ignored(host_client, tournament):
    host_client.post(_url(tournament), {"leagues": ["LINE", "ONSTAGE", "NOPE"]})
    assert _abbrevs(tournament) == []


def test_a_coming_soon_league_that_exists_is_never_deleted(host_client, tournament):
    LeagueFactory(tournament=tournament, abbrev="LINE", name="Rescue Line")
    row = _rows(host_client.get(_url(tournament)))["LINE"]
    assert (row.checked, row.disabled) == (True, True)
    host_client.post(_url(tournament), {})
    assert _abbrevs(tournament) == ["LINE"]


def test_a_create_race_re_renders_instead_of_500(host_client, tournament, monkeypatch):
    def raise_integrity_error(*args, **kwargs):
        raise IntegrityError

    monkeypatch.setattr(League, "save", raise_integrity_error)
    response = host_client.post(_url(tournament), {"leagues": ["OPEN"]})
    assert response.status_code == 200
    assert "just happened" in response.context["errors"][0]
    assert _abbrevs(tournament) == []


@pytest.mark.parametrize("page", ["tournament:league_list", "tournament:dashboard"])
def test_league_pages_link_to_the_picker_for_hosts(client_for, tournament, page):
    url = reverse(page, kwargs={"slug": tournament.slug})
    picker = _url(tournament).encode()
    assert picker in client_for("host").get(url).content
    assert picker not in client_for("editor").get(url).content
