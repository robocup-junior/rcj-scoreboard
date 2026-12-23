import pytest
from django.contrib.auth.models import AnonymousUser
from django.test import RequestFactory
from django.urls import resolve, reverse

from core.models import League, UserPreference
from core.tests.factories import LeagueFactory, TournamentFactory, UserFactory
from core.web.context_processors import nav
from core.web.saved_filters import (
    FilterSpec,
    count_label,
    leagues_cleaner,
    resolve_filters,
    sport_key,
)
from tests.helpers import give_permission

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


def clean_league(tournament):
    """A cleaner scoped to ``tournament``: a league id that no longer exists cleans to None."""

    def clean(raw):
        if not raw.isdigit():
            return None
        return League.objects.filter(tournament=tournament, pk=int(raw)).first()

    return clean


def clean_text(raw):
    return raw.strip() or None


def make_spec(tournament, key="referees"):
    return FilterSpec(key=key, fields={"league": clean_league(tournament), "q": clean_text})


def get(user, tournament, spec, **params):
    request = RequestFactory().get("/t/x/referees/", params)
    request.user = user
    return resolve_filters(request, tournament, spec)


def test_saved_filters_are_saved_restored_cleared_and_kept_per_tournament_user_and_key(
    tournament, league, user
):
    spec = make_spec(tournament)

    def reset():
        UserPreference.objects.all().delete()

    # A choice is saved and restored after logging in again (a request with no GET params).
    first = get(user, tournament, spec, league=league.pk, q="ann")
    assert first.values == {"league": league, "q": "ann"}
    assert first.restored is False
    again = get(user, tournament, spec)
    assert again.restored is True
    assert again.values == first.values
    assert again.saved_at is not None
    assert UserPreference.objects.get(user=user).value == {"league": str(league.pk), "q": "ann"}

    # An explicit choice overrides the saved one.
    state = get(user, tournament, spec, q="bob")
    assert state.values == {"q": "bob"}
    assert state.restored is False
    assert get(user, tournament, spec).values == {"q": "bob"}

    # An empty submission deletes the row; so does clear, and the clear URL carries no other params.
    state = get(user, tournament, spec, league="", q="")
    assert state.values == {}
    assert state.restored is False
    assert not UserPreference.objects.filter(user=user).exists()
    get(user, tournament, spec, league=league.pk)
    state = get(user, tournament, spec, clear="1")
    assert state.values == {}
    assert state.restored is False
    assert not UserPreference.objects.filter(user=user).exists()
    assert get(user, tournament, spec).values == {}
    assert get(user, tournament, spec, q="ann").clear_url == "/t/x/referees/?clear=1"

    # A deleted league is dropped silently, and re-saved without the dead value so it is not
    # re-checked forever; only dead values leave nothing restored.
    reset()
    doomed = LeagueFactory(tournament=tournament, abbrev="DD")
    get(user, tournament, spec, league=doomed.pk, q="ann")
    doomed.delete()
    state = get(user, tournament, spec)
    assert state.values == {"q": "ann"}
    assert state.restored is True
    assert UserPreference.objects.get(user=user).value == {"q": "ann"}
    reset()
    doomed = LeagueFactory(tournament=tournament, abbrev="DE")
    get(user, tournament, spec, league=doomed.pk)
    doomed.delete()
    state = get(user, tournament, spec)
    assert state.values == {}
    assert state.restored is False
    assert state.saved_at is None
    assert not UserPreference.objects.filter(user=user).exists()

    # An invalid GET value is not saved; a malformed stored value is ignored and removed.
    assert get(user, tournament, spec, league="999999").values == {}
    assert not UserPreference.objects.filter(user=user).exists()
    UserPreference.objects.create(
        user=user,
        tournament=tournament,
        key="referees",
        value={"q": 5, "unknown": "x", "league": ["1"]},
    )
    state = get(user, tournament, spec)
    assert state.values == {}
    assert state.restored is False
    assert not UserPreference.objects.filter(user=user).exists()

    # Anonymous visitors are never saved.
    state = get(AnonymousUser(), tournament, spec, league=league.pk)
    assert state.values == {"league": league}
    assert state.restored is False
    assert UserPreference.objects.count() == 0
    again = get(AnonymousUser(), tournament, spec)
    assert again.values == {}
    assert again.restored is False
    assert get(AnonymousUser(), tournament, spec, clear="1").values == {}

    # Preferences are per tournament, per user and per key.
    other = TournamentFactory()
    other_league = LeagueFactory(tournament=other)
    get(user, tournament, spec, league=league.pk)
    get(user, other, make_spec(other), league=other_league.pk)
    assert get(user, tournament, spec).values == {"league": league}
    assert get(user, other, make_spec(other)).values == {"league": other_league}
    get(user, other, make_spec(other), clear="1")
    assert get(user, tournament, spec).values == {"league": league}
    assert get(UserFactory(), tournament, spec).values == {}
    assert get(user, tournament, make_spec(tournament, key="teams")).values == {}

    # Carry and clear param stay on the page.
    carried = FilterSpec("docs", {"q": clean_text}, carry=("sport",), clear_param="clear_a")
    request = RequestFactory().get("/t/x/s/", {"sport": "rescue", "q": "ann"})
    request.user = user
    state = resolve_filters(request, tournament, carried)
    assert state.carry == {"sport": "rescue"} and state.raw == {"q": "ann"}
    assert "clear_a=1" in state.clear_url and "sport=rescue" in state.clear_url

    # The leagues cleaner limits to the tournament's leagues, and to those within.
    first = LeagueFactory(tournament=tournament, order=1, abbrev="AA")
    second = LeagueFactory(tournament=tournament, order=2, abbrev="BB")
    foreign = LeagueFactory(order=3, abbrev="CC")  # another tournament
    raw = f"{first.pk},{second.pk},{foreign.pk}"
    assert leagues_cleaner(tournament)(raw) == [first, second]
    assert leagues_cleaner(tournament, within=[second.pk])(raw) == [second]
    assert leagues_cleaner(tournament, within=[foreign.pk])(raw) is None


def nav_lists(user, tournament):
    path = reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
    request = RequestFactory().get(path)
    request.user = user
    request.resolver_match = resolve(path)
    return nav(request)["nav_filtered_lists"]


def test_the_nav_and_sidebar_mark_the_lists_that_have_a_saved_filter(client, tournament, user):
    other = TournamentFactory()
    assert nav_lists(user, tournament) == set()
    UserPreference.objects.create(user=user, tournament=tournament, key="matches", value={})
    assert nav_lists(user, tournament) == set(), "an empty stored value is ignored"
    UserPreference.objects.all().delete()

    get(user, tournament, make_spec(tournament), q="ann")
    get(user, tournament, make_spec(tournament, key="teams"), q="x")
    get(user, other, make_spec(other, key="rescue"), q="y")
    get(UserFactory(), tournament, make_spec(tournament, key="matches"), q="z")
    assert nav_lists(user, tournament) == {"referees", "teams"}
    get(user, tournament, make_spec(tournament), clear="1")
    assert nav_lists(user, tournament) == {"teams"}
    # Outside a tournament the lists default to empty.
    request = RequestFactory().get("/")
    request.user = user
    request.resolver_match = resolve("/")
    assert nav(request)["nav_filtered_lists"] == frozenset()
    request.user = AnonymousUser()
    assert nav(request)["nav_filtered_lists"] == frozenset()

    # The sport tree's Referees tool shows the saved filter dot.
    UserPreference.objects.all().delete()
    LeagueFactory(tournament=tournament, league_type=League.Type.SOCCER)
    client.force_login(user)
    dashboard = reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
    referees = reverse("tournament:referee_list", kwargs={"slug": tournament.slug})
    dot = '<span class="dot" title="You have a filter on this list"></span>'

    def referees_tool(html):
        start = html.index(f'href="{referees}"')
        return html[start : html.index("</a>", start)]

    # VA-01: an ordinary signed-in participant has no administrative sport tree.
    assert f'href="{referees}"' not in client.get(dashboard).content.decode()

    give_permission(user, tournament, "soccer.committee")
    assert dot not in referees_tool(client.get(dashboard).content.decode())
    get(user, tournament, make_spec(tournament), q="ann")
    assert dot in referees_tool(client.get(dashboard).content.decode())


def test_sport_key_appends_sport():
    assert sport_key("documents_status", "rescue") == "documents_status:rescue"
    assert sport_key("documents_status", None) == "documents_status"
    assert sport_key("documents_status") == "documents_status"


def test_count_label_shows_filtered_share():
    assert count_label(12, 30, "team", filtered=True) == "12 of 30 teams"
    assert count_label(30, 30, "team", filtered=False) == "30 teams"
    assert count_label(1, 1, "team", filtered=True) == "1 of 1 team"
