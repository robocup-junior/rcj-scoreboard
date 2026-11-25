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

pytestmark = pytest.mark.django_db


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


def test_choice_is_saved_and_restored_after_relogin(tournament, league, user):
    spec = make_spec(tournament)
    first = get(user, tournament, spec, league=league.pk, q="ann")
    assert first.values == {"league": league, "q": "ann"}
    assert first.restored is False

    # A fresh request for the same user with no GET params, as after logging in again.
    again = get(user, tournament, spec)
    assert again.restored is True
    assert again.values == first.values
    assert again.saved_at is not None
    assert UserPreference.objects.get(user=user).value == {"league": str(league.pk), "q": "ann"}


def test_explicit_choice_overrides_saved(tournament, league, user):
    spec = make_spec(tournament)
    get(user, tournament, spec, q="ann")
    state = get(user, tournament, spec, q="bob")
    assert state.values == {"q": "bob"}
    assert state.restored is False
    assert get(user, tournament, spec).values == {"q": "bob"}


def test_empty_submission_deletes_row(tournament, user):
    spec = make_spec(tournament)
    get(user, tournament, spec, q="ann")
    state = get(user, tournament, spec, league="", q="")
    assert state.values == {}
    assert state.restored is False
    assert not UserPreference.objects.filter(user=user).exists()


def test_clear_deletes(tournament, league, user):
    spec = make_spec(tournament)
    get(user, tournament, spec, league=league.pk)
    state = get(user, tournament, spec, clear="1")
    assert state.values == {}
    assert state.restored is False
    assert not UserPreference.objects.filter(user=user).exists()
    assert get(user, tournament, spec).values == {}


def test_clear_url_clears_without_other_params(tournament, user):
    state = get(user, tournament, make_spec(tournament), q="ann")
    assert state.clear_url == "/t/x/referees/?clear=1"


def test_deleted_league_dropped_silently(tournament, league, user):
    spec = make_spec(tournament)
    get(user, tournament, spec, league=league.pk, q="ann")
    league.delete()

    state = get(user, tournament, spec)
    assert state.values == {"q": "ann"}
    assert state.restored is True
    # Re-saved without the dead value, so it is not re-checked forever.
    assert UserPreference.objects.get(user=user).value == {"q": "ann"}


def test_only_dead_values_leave_nothing_restored(tournament, league, user):
    spec = make_spec(tournament)
    get(user, tournament, spec, league=league.pk)
    league.delete()

    state = get(user, tournament, spec)
    assert state.values == {}
    assert state.restored is False
    assert state.saved_at is None
    assert not UserPreference.objects.filter(user=user).exists()


def test_invalid_get_value_is_not_saved(tournament, user):
    state = get(user, tournament, make_spec(tournament), league="999999")
    assert state.values == {}
    assert not UserPreference.objects.filter(user=user).exists()


def test_malformed_stored_value_is_ignored(tournament, user):
    spec = make_spec(tournament)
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


def test_anonymous_not_saved(tournament, league):
    spec = make_spec(tournament)
    state = get(AnonymousUser(), tournament, spec, league=league.pk)
    assert state.values == {"league": league}
    assert state.restored is False
    assert UserPreference.objects.count() == 0
    again = get(AnonymousUser(), tournament, spec)
    assert again.values == {}
    assert again.restored is False
    assert get(AnonymousUser(), tournament, spec, clear="1").values == {}


def test_preferences_are_per_tournament(tournament, league, user):
    other = TournamentFactory()
    other_league = LeagueFactory(tournament=other)
    get(user, tournament, make_spec(tournament), league=league.pk)
    get(user, other, make_spec(other), league=other_league.pk)

    assert get(user, tournament, make_spec(tournament)).values == {"league": league}
    assert get(user, other, make_spec(other)).values == {"league": other_league}
    get(user, other, make_spec(other), clear="1")
    assert get(user, tournament, make_spec(tournament)).values == {"league": league}


def test_preferences_are_per_user_and_key(tournament, user):
    other_user = UserFactory()
    get(user, tournament, make_spec(tournament), q="ann")
    assert get(other_user, tournament, make_spec(tournament)).values == {}
    assert get(user, tournament, make_spec(tournament, key="teams")).values == {}


def nav_lists(user, tournament):
    path = reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
    request = RequestFactory().get(path)
    request.user = user
    request.resolver_match = resolve(path)
    return nav(request)["nav_filtered_lists"]


def test_nav_filtered_lists(tournament, user):
    other = TournamentFactory()
    assert nav_lists(user, tournament) == set()

    get(user, tournament, make_spec(tournament), q="ann")
    get(user, tournament, make_spec(tournament, key="teams"), q="x")
    get(user, other, make_spec(other, key="rescue"), q="y")
    get(UserFactory(), tournament, make_spec(tournament, key="matches"), q="z")
    assert nav_lists(user, tournament) == {"referees", "teams"}

    get(user, tournament, make_spec(tournament), clear="1")
    assert nav_lists(user, tournament) == {"teams"}


def test_nav_ignores_empty_stored_value(tournament, user):
    UserPreference.objects.create(user=user, tournament=tournament, key="referees", value={})
    assert nav_lists(user, tournament) == set()


def test_nav_filtered_lists_defaults_empty_outside_tournament(user):
    request = RequestFactory().get("/")
    request.user = user
    request.resolver_match = resolve("/")
    assert nav(request)["nav_filtered_lists"] == frozenset()
    request.user = AnonymousUser()
    assert nav(request)["nav_filtered_lists"] == frozenset()


def test_sport_tree_referees_tool_shows_saved_filter_dot(client, tournament, user):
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
    from core.models import StaffGrant

    StaffGrant.objects.create(tournament=tournament, user=user, role="soccer.committee")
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


def test_carry_and_clear_param_stay_on_the_page(tournament, user):
    spec = FilterSpec("docs", {"q": clean_text}, carry=("sport",), clear_param="clear_a")
    request = RequestFactory().get("/t/x/s/", {"sport": "rescue", "q": "ann"})
    request.user = user
    state = resolve_filters(request, tournament, spec)
    assert state.carry == {"sport": "rescue"} and state.raw == {"q": "ann"}
    assert "clear_a=1" in state.clear_url and "sport=rescue" in state.clear_url


def test_leagues_cleaner_within_limits_the_leagues(tournament):
    first = LeagueFactory(tournament=tournament, order=1, abbrev="AA")
    second = LeagueFactory(tournament=tournament, order=2, abbrev="BB")
    other = LeagueFactory(order=3, abbrev="CC")  # another tournament
    raw = f"{first.pk},{second.pk},{other.pk}"
    assert leagues_cleaner(tournament)(raw) == [first, second]
    assert leagues_cleaner(tournament, within=[second.pk])(raw) == [second]
    assert leagues_cleaner(tournament, within=[other.pk])(raw) is None
