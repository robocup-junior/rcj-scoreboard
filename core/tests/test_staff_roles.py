"""Hardcoded staff roles: capability checks, scoping and who may grant what."""

import pytest
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.urls import reverse

from core.models import League, StaffGrant, TournamentMembership
from core.roles import ROLES, Cap
from core.scopes import (
    SPORT_WIDE,
    GrantScope,
    can,
    grantable_scopes,
    leagues_with,
    rescue_group_abbrevs,
    tournaments_visible_to,
)
from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)
from tests.helpers import make_scorer

pytestmark = pytest.mark.django_db


@pytest.fixture
def tournament():
    return TournamentFactory(is_public=False)


@pytest.fixture
def rl(tournament):
    return LeagueFactory(tournament=tournament, abbrev="RL", league_type=League.Type.RESCUE)


@pytest.fixture
def rm(tournament):
    return LeagueFactory(tournament=tournament, abbrev="RM", league_type=League.Type.RESCUE)


@pytest.fixture
def so(tournament):
    return LeagueFactory(tournament=tournament, abbrev="SO", league_type=League.Type.SOCCER)


def grant(user, tournament, role, league=None):
    return StaffGrant.objects.create(user=user, tournament=tournament, role=role, league=league)


def can_grant(user, tournament, role_key, scope):
    return scope in grantable_scopes(user, tournament).get(role_key, [])


def test_sport_wide_grant_covers_only_its_sport_and_later_leagues(tournament, rl, so):
    judge = UserFactory()
    grant(judge, tournament, "rescue.judge")
    later = LeagueFactory(tournament=tournament, abbrev="RX", league_type=League.Type.RESCUE)

    assert can(judge, tournament, Cap.RESULTS_ENTER, league=rl)
    assert can(judge, tournament, Cap.RESULTS_ENTER, league=later)
    assert not can(judge, tournament, Cap.RESULTS_ENTER, league=so)
    assert not can(judge, tournament, Cap.RESULTS_ENTER, sport="soccer")
    assert set(leagues_with(judge, tournament, Cap.RESULTS_ENTER)) == {rl, later}


def test_league_grant_stays_in_its_league(tournament, rl, rm):
    designer = UserFactory()
    grant(designer, tournament, "rescue.map_designer", rl)

    assert can(designer, tournament, Cap.RESCUE_MAPS_EDIT, league=rl)
    assert not can(designer, tournament, Cap.RESCUE_MAPS_EDIT, league=rm)


def test_field_builder_sees_finished_maps_but_not_drafts_or_scores(tournament, rl):
    builder = UserFactory()
    grant(builder, tournament, "rescue.field_builder")

    assert can(builder, tournament, Cap.RESCUE_MAPS_VIEW_READY, league=rl)
    assert not can(builder, tournament, Cap.RESCUE_MAPS_VIEW_DRAFTS, league=rl)
    assert not can(builder, tournament, Cap.RESCUE_MAPS_EDIT, league=rl)
    assert not can(builder, tournament, Cap.RESULTS_ENTER, league=rl)


def test_grant_makes_private_tournament_visible(tournament, rl):
    builder = UserFactory()
    assert not tournaments_visible_to(builder).filter(pk=tournament.pk).exists()
    grant(builder, tournament, "rescue.field_builder")
    assert tournaments_visible_to(builder).filter(pk=tournament.pk).exists()


def test_former_editor_scores_in_both_sports_but_nothing_more(tournament, rl, so):
    """Migration core/0026 turned every EDITOR into a Rescue judge plus a Scorekeeper."""
    scorer = make_scorer(tournament)
    assert can(scorer, tournament, Cap.RESULTS_ENTER, league=so)
    assert can(scorer, tournament, Cap.RESULTS_ENTER, league=rl)
    assert not can(scorer, tournament, Cap.RESCUE_MAPS_EDIT, league=rl)
    assert not can(scorer, tournament, Cap.LEAGUE_CONFIGURE, league=so)


def test_host_grants_every_role_including_committee(tournament, rl, so):
    host = UserFactory()
    TournamentMembershipFactory(
        user=host, tournament=tournament, role=TournamentMembership.Role.HOST
    )
    scopes = grantable_scopes(host, tournament)
    # Committee and reviewer: whole sport only. Other rescue roles go by sub-league,
    # never one rescue league; other soccer roles by league.
    assert scopes["rescue.committee"] == [SPORT_WIDE]
    assert scopes["soccer.committee"] == [SPORT_WIDE]
    assert scopes["rescue.reviewer"] == [SPORT_WIDE]
    assert scopes["soccer.scorekeeper"] == [SPORT_WIDE, GrantScope(league=so)]
    assert GrantScope(league=rl) not in scopes["rescue.judge"]


def test_committee_grants_own_sport_but_never_committee(tournament, rl, so):
    chair = UserFactory()
    grant(chair, tournament, "rescue.committee")
    scopes = grantable_scopes(chair, tournament)

    assert "rescue.committee" not in scopes
    assert not any(key.startswith("soccer.") for key in scopes)
    assert can_grant(chair, tournament, "rescue.judge", SPORT_WIDE)
    assert can_grant(chair, tournament, "rescue.field_builder", SPORT_WIDE)
    assert not can_grant(chair, tournament, "rescue.field_builder", GrantScope(league=rl))


@pytest.mark.parametrize(
    ("role", "scope"),
    [
        ("rescue.committee", {"subleague": "line"}),
        ("rescue.reviewer", {"subleague": "maze"}),
        ("soccer.committee", {"league": "so"}),
    ],
)
def test_committee_and_reviewer_are_whole_sport_only(tournament, so, role, scope):
    if "league" in scope:
        scope = {"league": so}
    narrow = StaffGrant(user=UserFactory(), tournament=tournament, role=role, **scope)
    with pytest.raises(ValidationError):
        narrow.clean()


@pytest.mark.parametrize(
    ("role", "league_key"), [("rescue.committee", None), ("soccer.committee", "so")]
)
def test_database_rejects_a_narrowed_committee_grant(tournament, so, role, league_key):
    league = so if league_key else None
    subleague = "" if league else "line"
    with pytest.raises(IntegrityError), transaction.atomic():
        StaffGrant.objects.create(
            user=UserFactory(), tournament=tournament, role=role, league=league, subleague=subleague
        )


def _provision(tournament, abbrev, subleague):
    from rescue.league_provisioning import provision_rescue_league

    league = LeagueFactory(tournament=tournament, abbrev=abbrev, league_type=League.Type.RESCUE)
    provision_rescue_league(league, subleague)
    return league


def test_subleague_grant_covers_its_leagues_including_later_ones(tournament):
    line = _provision(tournament, "RL", "line")
    sim = _provision(tournament, "RS", "simulation")
    judge = UserFactory()
    StaffGrant.objects.create(
        user=judge, tournament=tournament, role="rescue.judge", subleague="simulation"
    )

    assert can(judge, tournament, Cap.RESULTS_ENTER, league=sim)
    assert not can(judge, tournament, Cap.RESULTS_ENTER, league=line)
    later = _provision(tournament, "RS2", "simulation")
    assert can(judge, tournament, Cap.RESULTS_ENTER, league=later)


def test_subleague_scope_labels_carry_league_short_names(tournament):
    _provision(tournament, "RL", "line")
    _provision(tournament, "RLE", "line_entry")
    label = GrantScope(group="line").label(ROLES["rescue.judge"], rescue_group_abbrevs(tournament))
    assert label == "RL, RLE · Rescue Line"
    assert GrantScope(group="maze").label(ROLES["rescue.judge"]) == "Rescue Maze"


def test_rescue_wide_reviewer_covers_every_rescue_league_until_revoked(client, tournament):
    from rescue.models import RescueDocumentReviewer

    line = _provision(tournament, "RL", "line")
    client.force_login(UserFactory(is_superuser=True))
    client.post(
        _panel(tournament),
        {"action": "grant", "email": "rev@example.org", "assignment": "rescue.reviewer|*"},
    )
    reviewer = StaffGrant.objects.get(role="rescue.reviewer").user
    maze = _provision(tournament, "RM", "maze")  # created after the grant

    rows = RescueDocumentReviewer.objects.filter(user=reviewer)
    assert set(rows.values_list("league", flat=True)) == {line.pk, maze.pk}

    grant_row = StaffGrant.objects.get(role="rescue.reviewer")
    client.post(_panel(tournament), {"action": "revoke", "kind": "grant", "pk": grant_row.pk})
    assert not rows.exists()


def test_judge_cannot_grant(tournament, rl):
    judge = UserFactory()
    grant(judge, tournament, "rescue.judge")
    assert grantable_scopes(judge, tournament) == {}


# -- Users & roles panel ----------------------------------------------------


def _panel(tournament):
    return reverse("tournament:staff_roles", kwargs={"slug": tournament.slug})


def test_panel_is_403_for_staff_without_grant_rights(client, tournament, rl):
    judge = UserFactory()
    grant(judge, tournament, "rescue.judge")
    client.force_login(judge)
    assert client.get(_panel(tournament)).status_code == 403


def test_committee_grants_a_new_person_from_the_panel(client, tournament, rl):
    chair = UserFactory()
    grant(chair, tournament, "rescue.committee")
    client.force_login(chair)

    response = client.post(
        _panel(tournament),
        {
            "action": "grant",
            "email": "New.Builder@Example.org",
            "assignment": "rescue.field_builder|*",
        },
    )

    assert response.status_code == 302
    new = StaffGrant.objects.get(role="rescue.field_builder")
    assert new.user.email == "new.builder@example.org"
    assert new.league is None
    assert new.granted_by == chair


def test_new_role_holder_is_emailed_once(client, tournament, rl, mailoutbox):
    client.force_login(UserFactory(is_superuser=True))
    data = {"action": "grant", "email": "judge@example.org", "assignment": "rescue.judge|*"}

    client.post(_panel(tournament), data)
    client.post(_panel(tournament), data)

    assert len(mailoutbox) == 1
    [mail] = mailoutbox
    assert mail.to == ["judge@example.org"]
    assert tournament.name in mail.subject
    assert reverse("accounts:login") in mail.body


def test_grant_form_suggests_region_staff_but_not_strangers(client, tournament, rl):
    from core.tests.factories import RegionFactory

    sibling = TournamentFactory(region=tournament.region)
    colleague = UserFactory(email="colleague@example.org")
    grant(colleague, sibling, "soccer.scorekeeper")
    stranger = UserFactory(email="stranger@example.org")
    grant(stranger, TournamentFactory(region=RegionFactory()), "soccer.scorekeeper")
    client.force_login(UserFactory(is_superuser=True))

    suggested = client.get(_panel(tournament)).context["known_accounts"]

    assert colleague in suggested
    assert stranger not in suggested


def test_one_account_holds_several_roles(client, tournament, rl):
    from rescue.models import RescueDocumentReviewer

    person = UserFactory(email="judge.reviewer@example.org")
    grant(person, tournament, "rescue.map_designer", rl)
    client.force_login(UserFactory(is_superuser=True))
    # Picked from the account list, then by email: both reach the same account.
    client.post(
        _panel(tournament),
        {"action": "grant", "account": person.email, "assignment": "rescue.judge|*"},
    )
    client.post(
        _panel(tournament),
        {"action": "grant", "email": person.email, "assignment": "rescue.reviewer|*"},
    )

    assert set(StaffGrant.objects.filter(user=person).values_list("role", flat=True)) == {
        "rescue.judge",
        "rescue.map_designer",
        "rescue.reviewer",
    }
    assert RescueDocumentReviewer.objects.filter(user=person, league=rl).exists()
    assert can(person, tournament, Cap.RESULTS_ENTER, league=rl)
    assert can(person, tournament, Cap.RESCUE_MAPS_EDIT, league=rl)
    assert can(person, tournament, Cap.RESCUE_DOCS_REVIEW, league=rl)

    client.force_login(person)
    page = client.get(reverse("tournament:dashboard", kwargs={"slug": tournament.slug}))
    assert page.context["nav_show_rescue"]
    assert "My reviews" in page.content.decode()


def test_one_league_staff_cannot_change_tournament_wide_objects(client, tournament, rl, so):
    """Rescue rounds/fields and the referee roster serve every league of the sport."""
    coordinator = UserFactory()
    grant(coordinator, tournament, "soccer.referee_coordinator", so)
    slug = {"slug": tournament.slug}

    client.force_login(coordinator)
    assert client.get(reverse("tournament:referee_create", kwargs=slug)).status_code == 403

    sport_wide = UserFactory()
    grant(sport_wide, tournament, "rescue.committee")
    client.force_login(sport_wide)
    assert client.post(reverse("rescue:fields", kwargs=slug), {"name": "F9"}).status_code == 302


def test_linked_referee_reaches_my_matches_on_a_private_tournament(client, tournament, rl):
    from soccer.tests.factories import RefereeFactory

    user = UserFactory()
    RefereeFactory(tournament=tournament, user=user)
    client.force_login(user)
    slug = tournament.slug

    assert client.get(reverse("tournament:my_matches", kwargs={"slug": slug})).status_code == 200
    # Seeing the tournament grants no internal data.
    assert client.get(reverse("tournament:staff_roles", kwargs={"slug": slug})).status_code == 403
    assert client.get(reverse("rescue:fields", kwargs={"slug": slug})).status_code == 403


def test_committee_cannot_grant_committee_or_other_sport(client, tournament, rl, so):
    chair = UserFactory()
    grant(chair, tournament, "rescue.committee")
    client.force_login(chair)

    for assignment in ("rescue.committee|*", f"soccer.scorekeeper|{so.pk}", "host"):
        response = client.post(
            _panel(tournament),
            {"action": "grant", "email": "x@example.org", "assignment": assignment},
        )
        assert response.status_code == 403, assignment
    assert not StaffGrant.objects.filter(user__email="x@example.org").exists()


def test_committee_cannot_revoke_another_committee(client, tournament, rl):
    chair = UserFactory()
    grant(chair, tournament, "rescue.committee")
    other = grant(UserFactory(), tournament, "rescue.committee")
    client.force_login(chair)

    response = client.post(
        _panel(tournament), {"action": "revoke", "kind": "grant", "pk": other.pk}
    )

    assert response.status_code == 403
    assert StaffGrant.objects.filter(pk=other.pk).exists()


def test_rescue_committee_gets_403_on_soccer_league_setup(client, tournament, rl, so):
    chair = UserFactory()
    grant(chair, tournament, "rescue.committee")
    client.force_login(chair)
    StageFactory(league=so)

    soccer_edit = reverse(
        "tournament:league_edit", kwargs={"slug": tournament.slug, "abbrev": so.abbrev}
    )
    rescue_edit = reverse(
        "tournament:league_edit", kwargs={"slug": tournament.slug, "abbrev": rl.abbrev}
    )
    assert client.get(soccer_edit).status_code == 403
    assert client.get(rescue_edit).status_code == 200


# -- Focus mode: role holders only see their roles' pages --------------------


def _sidebar(client, tournament):
    url = reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
    return client.get(url).context


def test_field_builder_sidebar_shows_only_rescue_work(client, tournament, rl, so):
    builder = UserFactory()
    grant(builder, tournament, "rescue.field_builder")
    client.force_login(builder)
    ctx = _sidebar(client, tournament)

    assert ctx["nav_focus"]
    assert [lg.abbrev for lg in ctx["nav_visible_leagues"]] == ["RL"]
    assert ctx["nav_show_rescue"]
    for hidden in ("nav_show_leagues", "nav_show_teams", "nav_show_referees"):
        assert not ctx[hidden], hidden
    assert not ctx["nav_can_enter_results"]


def test_map_designer_league_is_listed_but_not_linked(client, tournament, rl, rm, so):
    designer = UserFactory()
    grant(designer, tournament, "rescue.map_designer", rl)
    client.force_login(designer)
    ctx = _sidebar(client, tournament)

    # No setup or schedule rights, so the league page itself is not one of their pages.
    assert [lg.abbrev for lg in ctx["nav_visible_leagues"]] == ["RL"]
    assert not ctx["nav_visible_leagues"][0].nav_linked
    assert ctx["nav_visible_leagues"][0].nav_rescue_stage_work


def test_reviewer_only_gets_no_leagues(client, tournament, rl):
    from rescue.models import RescueDocumentReviewer

    reviewer = UserFactory()
    RescueDocumentReviewer.objects.create(user=reviewer, league=rl)
    client.force_login(reviewer)
    ctx = _sidebar(client, tournament)

    assert ctx["nav_focus"]
    assert ctx["nav_visible_leagues"] == []
    assert ctx["nav_my_reviews_url"]


def test_host_keeps_full_navigation(client, tournament, rl, so):
    user = UserFactory()
    TournamentMembershipFactory(user=user, tournament=tournament, role="host")
    client.force_login(user)
    ctx = _sidebar(client, tournament)
    assert not ctx["nav_focus"]
    assert len(ctx["nav_visible_leagues"]) == 2


def test_committee_without_any_league_still_sees_users_and_roles(client, tournament):
    chair = UserFactory()
    grant(chair, tournament, "rescue.committee")
    client.force_login(chair)

    assert _sidebar(client, tournament)["nav_can_manage_staff"]
    assert client.get(_panel(tournament)).status_code == 200


def test_denied_grant_does_not_create_an_account(client, tournament, rl):
    chair = UserFactory()
    grant(chair, tournament, "rescue.committee")
    client.force_login(chair)

    for assignment in ("host", "rescue.committee|*", "nonsense|*"):
        client.post(
            _panel(tournament),
            {"action": "grant", "email": "ghost@example.org", "assignment": assignment},
        )
    assert not get_user_model().objects.filter(email="ghost@example.org").exists()


def test_tampered_scope_or_pk_is_not_found_not_a_crash(client, tournament, rl):
    client.force_login(UserFactory(is_superuser=True))

    bad_scope = {"action": "grant", "email": "a@example.org", "assignment": "rescue.judge|abc"}
    assert client.post(_panel(tournament), bad_scope).status_code == 404
    bad_pk = {"action": "revoke", "kind": "grant", "pk": "abc"}
    assert client.post(_panel(tournament), bad_pk).status_code == 404


def test_revoke_with_unknown_kind_is_a_bad_request(client, tournament, rl):
    keep = grant(UserFactory(), tournament, "rescue.judge")
    client.force_login(UserFactory(is_superuser=True))

    response = client.post(_panel(tournament), {"action": "revoke", "kind": "bogus", "pk": keep.pk})

    assert response.status_code == 400
    assert StaffGrant.objects.filter(pk=keep.pk).exists()


def test_subleague_grant_stays_revocable_after_its_last_league_is_gone(client, tournament):
    maze = _provision(tournament, "RM", "maze")
    judge = StaffGrant.objects.create(
        user=UserFactory(), tournament=tournament, role="rescue.judge", subleague="maze"
    )
    chair = UserFactory()
    grant(chair, tournament, "rescue.committee")
    maze.delete()
    assert GrantScope(group="maze") not in grantable_scopes(chair, tournament)["rescue.judge"]

    client.force_login(chair)
    page = client.get(_panel(tournament))
    assert [row["can_revoke"] for row in page.context["grant_rows"] if row["pk"] == judge.pk] == [
        True
    ]
    response = client.post(
        _panel(tournament), {"action": "revoke", "kind": "grant", "pk": judge.pk}
    )

    assert response.status_code == 302
    assert not StaffGrant.objects.filter(pk=judge.pk).exists()
