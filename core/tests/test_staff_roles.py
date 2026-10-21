"""Hardcoded staff roles: capability checks and who may grant what."""

import pytest
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.urls import reverse

from core.models import League, StaffGrant, TournamentMembership
from core.roles import ROLES, Cap
from core.scopes import (
    can,
    grantable_roles,
    leagues_with,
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


def grant(user, tournament, role):
    return StaffGrant.objects.create(user=user, tournament=tournament, role=role)


def grantable_keys(user, tournament):
    return {role.key for role in grantable_roles(user, tournament)}


def test_only_the_six_staff_roles_exist():
    assert set(ROLES) == {
        "rescue.committee",
        "rescue.judge",
        "rescue.reviewer",
        "soccer.committee",
        "soccer.scorekeeper",
        "soccer.inspector",
    }


def test_judge_holds_no_capability_anywhere(tournament, rl, so):
    judge = UserFactory()
    grant(judge, tournament, "rescue.judge")

    assert ROLES["rescue.judge"].caps == frozenset()
    for cap in Cap:
        assert not can(judge, tournament, cap, league=rl)
        assert not can(judge, tournament, cap)
    assert set(leagues_with(judge, tournament, Cap.RESULTS_ENTER)) == set()


def test_grant_covers_the_whole_sport_including_later_leagues(tournament, rl, so):
    keeper = UserFactory()
    grant(keeper, tournament, "soccer.scorekeeper")
    later = LeagueFactory(tournament=tournament, abbrev="SX", league_type=League.Type.SOCCER)

    assert can(keeper, tournament, Cap.RESULTS_ENTER, league=so)
    assert can(keeper, tournament, Cap.RESULTS_ENTER, league=later)
    assert not can(keeper, tournament, Cap.RESULTS_ENTER, league=rl)
    assert not can(keeper, tournament, Cap.RESULTS_ENTER, sport="rescue")
    assert set(leagues_with(keeper, tournament, Cap.RESULTS_ENTER)) == {so, later}


def test_grant_makes_private_tournament_visible(tournament, rl):
    judge = UserFactory()
    assert not tournaments_visible_to(judge).filter(pk=tournament.pk).exists()
    grant(judge, tournament, "rescue.judge")
    assert tournaments_visible_to(judge).filter(pk=tournament.pk).exists()


def test_former_editor_scores_soccer_but_nothing_more(tournament, rl, so):
    """Migration core/0026 turned every EDITOR into a Rescue judge plus a Scorekeeper."""
    scorer = make_scorer(tournament)
    assert can(scorer, tournament, Cap.RESULTS_ENTER, league=so)
    assert not can(scorer, tournament, Cap.RESULTS_ENTER, league=rl)
    assert not can(scorer, tournament, Cap.LEAGUE_CONFIGURE, league=so)


def test_host_grants_every_role_including_committee(tournament):
    host = UserFactory()
    TournamentMembershipFactory(
        user=host, tournament=tournament, role=TournamentMembership.Role.HOST
    )
    assert grantable_keys(host, tournament) == set(ROLES)


def test_committee_grants_own_sport_but_never_committee(tournament):
    chair = UserFactory()
    grant(chair, tournament, "rescue.committee")

    assert grantable_keys(chair, tournament) == {"rescue.judge", "rescue.reviewer"}


def test_judge_cannot_grant(tournament):
    judge = UserFactory()
    grant(judge, tournament, "rescue.judge")
    assert grantable_keys(judge, tournament) == set()


def test_unknown_role_key_fails_validation(tournament):
    with pytest.raises(ValidationError):
        StaffGrant(user=UserFactory(), tournament=tournament, role="rescue.field_builder").clean()


def test_database_rejects_a_duplicate_grant(tournament):
    user = UserFactory()
    grant(user, tournament, "rescue.judge")
    with pytest.raises(IntegrityError), transaction.atomic():
        grant(user, tournament, "rescue.judge")


def _provision(tournament, abbrev, subleague):
    from rescue.league_provisioning import provision_rescue_league

    league = LeagueFactory(tournament=tournament, abbrev=abbrev, league_type=League.Type.RESCUE)
    provision_rescue_league(league, subleague)
    return league


def test_rescue_wide_reviewer_covers_every_rescue_league_until_revoked(client, tournament):
    from rescue.models import RescueDocumentReviewer

    line = _provision(tournament, "RL", "line")
    client.force_login(UserFactory(is_superuser=True))
    client.post(
        _panel(tournament),
        {"action": "grant", "email": "rev@example.org", "assignment": "rescue.reviewer"},
    )
    reviewer = StaffGrant.objects.get(role="rescue.reviewer").user
    maze = _provision(tournament, "RM", "maze")  # created after the grant

    rows = RescueDocumentReviewer.objects.filter(user=reviewer)
    assert set(rows.values_list("league", flat=True)) == {line.pk, maze.pk}

    grant_row = StaffGrant.objects.get(role="rescue.reviewer")
    client.post(_panel(tournament), {"action": "revoke", "kind": "grant", "pk": grant_row.pk})
    assert not rows.exists()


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
        {"action": "grant", "email": "New.Judge@Example.org", "assignment": "rescue.judge"},
    )

    assert response.status_code == 302
    new = StaffGrant.objects.get(role="rescue.judge")
    assert new.user.email == "new.judge@example.org"
    assert new.granted_by == chair


def test_grant_form_has_no_scope(client, tournament, rl, so):
    client.force_login(UserFactory(is_superuser=True))

    response = client.get(_panel(tournament))

    options = {
        value for _group, choices in response.context["option_groups"] for value, _ in choices
    }
    assert options == {"host", *ROLES}
    html = response.content.decode()
    assert '<th scope="col">Scope</th>' not in html
    assert "Role and scope" not in html


@pytest.mark.parametrize(
    "assignment", ["rescue.field_builder", "rescue.map_designer", "soccer.referee_coordinator"]
)
def test_deleted_role_keys_are_rejected_by_the_grant_post(client, tournament, assignment):
    client.force_login(UserFactory(is_superuser=True))

    response = client.post(
        _panel(tournament),
        {"action": "grant", "email": "x@example.org", "assignment": assignment},
    )

    assert response.status_code == 400
    assert not StaffGrant.objects.exists()
    assert not get_user_model().objects.filter(email="x@example.org").exists()


def test_new_role_holder_is_emailed_once(client, tournament, rl, mailoutbox):
    client.force_login(UserFactory(is_superuser=True))
    data = {"action": "grant", "email": "judge@example.org", "assignment": "rescue.judge"}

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
    client.force_login(UserFactory(is_superuser=True))
    # Picked from the account list, then by email: both reach the same account.
    client.post(
        _panel(tournament),
        {"action": "grant", "account": person.email, "assignment": "rescue.judge"},
    )
    client.post(
        _panel(tournament),
        {"action": "grant", "email": person.email, "assignment": "rescue.reviewer"},
    )

    assert set(StaffGrant.objects.filter(user=person).values_list("role", flat=True)) == {
        "rescue.judge",
        "rescue.reviewer",
    }
    assert RescueDocumentReviewer.objects.filter(user=person, league=rl).exists()
    assert can(person, tournament, Cap.RESCUE_DOCS_REVIEW, league=rl)

    client.force_login(person)
    page = client.get(reverse("tournament:dashboard", kwargs={"slug": tournament.slug}))
    assert "My reviews" in page.content.decode()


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

    for assignment in ("rescue.committee", "soccer.scorekeeper", "host"):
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


def test_committee_revokes_a_judge_of_its_sport(client, tournament, rl):
    chair = UserFactory()
    grant(chair, tournament, "rescue.committee")
    judge = grant(UserFactory(), tournament, "rescue.judge")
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


def test_judge_sidebar_has_no_work_links(client, tournament, rl, so):
    judge = UserFactory()
    grant(judge, tournament, "rescue.judge")
    client.force_login(judge)
    ctx = _sidebar(client, tournament)

    assert ctx["nav_focus"]
    assert ctx["nav_visible_leagues"] == []
    for hidden in (
        "nav_show_rescue",
        "nav_show_leagues",
        "nav_show_teams",
        "nav_show_referees",
        "nav_can_enter_results",
    ):
        assert not ctx[hidden], hidden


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

    for assignment in ("host", "rescue.committee", "nonsense"):
        client.post(
            _panel(tournament),
            {"action": "grant", "email": "ghost@example.org", "assignment": assignment},
        )
    assert not get_user_model().objects.filter(email="ghost@example.org").exists()


def test_tampered_pk_is_not_found_not_a_crash(client, tournament, rl):
    client.force_login(UserFactory(is_superuser=True))

    bad_pk = {"action": "revoke", "kind": "grant", "pk": "abc"}
    assert client.post(_panel(tournament), bad_pk).status_code == 404


def test_revoke_with_unknown_kind_is_a_bad_request(client, tournament, rl):
    keep = grant(UserFactory(), tournament, "rescue.judge")
    client.force_login(UserFactory(is_superuser=True))

    response = client.post(_panel(tournament), {"action": "revoke", "kind": "bogus", "pk": keep.pk})

    assert response.status_code == 400
    assert StaffGrant.objects.filter(pk=keep.pk).exists()


def test_judge_sees_no_rescue_links_on_dashboard_or_rescue_landing(client, tournament, rl):
    StageFactory(league=rl, league_app="rescue", stage_type="line")
    judge = UserFactory()
    grant(judge, tournament, "rescue.judge")
    client.force_login(judge)
    slug = tournament.slug

    dashboard = client.get(reverse("tournament:dashboard", kwargs={"slug": slug}))
    landing = client.get(reverse("rescue:landing", kwargs={"slug": slug}))

    assert dashboard.status_code == 200
    assert landing.status_code == 200
    rescue_urls = [
        reverse("rescue:league", kwargs={"slug": slug, "abbrev": rl.abbrev}),
        reverse("rescue:rounds", kwargs={"slug": slug}),
        reverse("rescue:fields", kwargs={"slug": slug}),
        reverse("rescue:survey_list", kwargs={"slug": slug}),
        reverse("rescue:cabinet_browse", kwargs={"slug": slug}),
    ]
    for page in (dashboard, landing):
        html = page.content.decode()
        for url in rescue_urls:
            assert url not in html, url
    assert reverse("rescue:landing", kwargs={"slug": slug}) not in dashboard.content.decode()
