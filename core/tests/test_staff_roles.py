"""Hardcoded staff roles: capability checks and who may grant what.

The pages that give and take roles are tested in core/tests/test_people_views.py (Everyone).
"""

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils.html import escape

from core.models import League, Role, RoleAssignment, TournamentMembership
from core.people import grantable_keys, take_role
from core.roles import CAP_LABELS, ROLES, TOURNAMENT_CAPS, Cap
from core.scopes import can, leagues_for
from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)
from tests.helpers import give_permission, held_keys, make_scorer

pytestmark = pytest.mark.django_db


def test_no_role_holds_a_tournament_capability():
    assert TOURNAMENT_CAPS
    for role in ROLES.values():
        assert not role.caps & TOURNAMENT_CAPS, role.key


def test_every_capability_has_a_label():
    assert set(CAP_LABELS) == set(Cap)


@pytest.mark.parametrize("role_key", ["rescue.committee", "soccer.committee"])
def test_committees_hold_mail_capabilities(role_key):
    assert {Cap.MAIL_SEND, Cap.MAIL_TEMPLATES_MANAGE} <= ROLES[role_key].caps


def test_host_holds_every_tournament_capability(tournament):
    host = UserFactory()
    TournamentMembershipFactory(user=host, tournament=tournament, role="host")
    for cap in TOURNAMENT_CAPS:
        assert can(host, tournament, cap)


def test_committee_cannot_open_a_host_page(client, tournament):
    chair = UserFactory()
    give_permission(chair, tournament, "rescue.committee")
    client.force_login(chair)
    edit = reverse("tournament:edit", kwargs={"slug": tournament.slug})
    assert client.get(edit).status_code == 403


def test_role_table_lists_every_capability_with_an_organizers_column(client, tournament):
    host = UserFactory()
    TournamentMembershipFactory(user=host, tournament=tournament, role="host")
    client.force_login(host)

    html = client.get(
        reverse("tournament:roles", kwargs={"slug": tournament.slug})
    ).content.decode()

    assert "What each built-in role can do" in html
    assert ">Organizers<" in html
    for label in (*(r.display_label for r in ROLES.values()), *CAP_LABELS.values()):
        assert escape(label) in html


@pytest.fixture
def tournament():
    return TournamentFactory(is_public=False)


@pytest.fixture
def rl(tournament):
    return LeagueFactory(tournament=tournament, abbrev="RL", league_type=League.Type.RESCUE)


@pytest.fixture
def so(tournament):
    return LeagueFactory(tournament=tournament, abbrev="SO", league_type=League.Type.SOCCER)


def test_judge_holds_no_capability_anywhere(tournament, rl, so):
    judge = UserFactory()
    give_permission(judge, tournament, "rescue.judge")

    assert ROLES["rescue.judge"].caps == frozenset()
    for cap in Cap:
        assert not can(judge, tournament, cap, league=rl)
        assert not can(judge, tournament, cap)
    assert set(leagues_for(judge, tournament, Cap.RESULTS_ENTER)) == set()


def test_grant_covers_the_whole_sport_including_later_leagues(tournament, rl, so):
    keeper = UserFactory()
    give_permission(keeper, tournament, "soccer.scorekeeper")
    later = LeagueFactory(tournament=tournament, abbrev="SX", league_type=League.Type.SOCCER)

    assert can(keeper, tournament, Cap.RESULTS_ENTER, league=so)
    assert can(keeper, tournament, Cap.RESULTS_ENTER, league=later)
    assert not can(keeper, tournament, Cap.RESULTS_ENTER, league=rl)
    assert not can(keeper, tournament, Cap.RESULTS_ENTER, sport="rescue")
    assert set(leagues_for(keeper, tournament, Cap.RESULTS_ENTER)) == {so, later}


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
    give_permission(chair, tournament, "rescue.committee")

    assert grantable_keys(chair, tournament) == {
        "rescue.inspector",
        "rescue.judge",
        "rescue.reviewer",
    }


def test_judge_cannot_grant(tournament):
    judge = UserFactory()
    give_permission(judge, tournament, "rescue.judge")
    assert grantable_keys(judge, tournament) == set()


def test_unknown_role_key_fails_validation(tournament):
    with pytest.raises(ValidationError):
        Role(tournament=tournament, name="Builder", permission="rescue.field_builder").clean()


def test_database_rejects_a_duplicate_grant(tournament):
    user = UserFactory()
    held = give_permission(user, tournament, "rescue.judge")
    with pytest.raises(IntegrityError), transaction.atomic():
        RoleAssignment.objects.create(person=held.person, role=held.role)


def _provision(tournament, abbrev, subleague):
    from rescue.league_provisioning import provision_rescue_league

    league = LeagueFactory(tournament=tournament, abbrev=abbrev, league_type=League.Type.RESCUE)
    provision_rescue_league(league, subleague)
    return league


def test_rescue_wide_reviewer_covers_every_rescue_league_until_revoked(tournament):
    from documents.models import Reviewer

    line = _provision(tournament, "RL", "line")
    reviewer = UserFactory(email="rev@example.org")
    grant = give_permission(reviewer, tournament, "rescue.reviewer")
    maze = _provision(tournament, "RM", "maze")  # created after the grant

    rows = Reviewer.objects.filter(user=reviewer)
    assert set(rows.values_list("league", flat=True)) == {line.pk, maze.pk}

    take_role(grant.person, grant.role)
    assert not rows.exists()


def test_one_account_holds_several_roles(client, tournament, rl):
    from documents.models import Reviewer

    person = UserFactory(email="judge.reviewer@example.org")
    give_permission(person, tournament, "rescue.judge")
    give_permission(person, tournament, "rescue.reviewer")

    assert held_keys(tournament, person) == {"rescue.judge", "rescue.reviewer"}
    assert Reviewer.objects.filter(user=person, league=rl).exists()
    assert can(person, tournament, Cap.DOCS_REVIEW, league=rl)

    client.force_login(person)
    page = client.get(reverse("tournament:dashboard", kwargs={"slug": tournament.slug}))
    assert "My reviews" in page.content.decode()


def test_linked_referee_reaches_my_matches_on_a_private_tournament(client, tournament, rl):
    from soccer.tests.factories import RefereeFactory

    user = UserFactory()
    RefereeFactory(tournament=tournament, person__user=user)
    client.force_login(user)
    slug = tournament.slug

    assert client.get(reverse("tournament:my_matches", kwargs={"slug": slug})).status_code == 200
    # Seeing the tournament grants no internal data.
    assert client.get(reverse("tournament:people", kwargs={"slug": slug})).status_code == 403
    assert client.get(reverse("rescue:fields", kwargs={"slug": slug})).status_code == 403


def test_rescue_committee_gets_403_on_soccer_league_setup(client, tournament, rl, so):
    chair = UserFactory()
    give_permission(chair, tournament, "rescue.committee")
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


# -- Role holders keep the public navigation a visitor sees ------------------


def _dashboard_url(tournament):
    return reverse("tournament:dashboard", kwargs={"slug": tournament.slug})


def _aside(client, tournament):
    html = client.get(_dashboard_url(tournament)).content.decode()
    start = html.index('<aside class="sidebar"')
    return html[start : html.index("</aside>", start)]


@pytest.mark.parametrize(
    "role", ["rescue.judge", "rescue.reviewer", "soccer.scorekeeper", "soccer.inspector"]
)
def test_role_holder_sidebar_has_the_visitors_navigation(client, tournament, rl, so, role):
    rescue_stage = StageFactory(league=rl, league_app="rescue", stage_type="line")
    holder = give_permission(UserFactory(), tournament, role).person.user
    client.force_login(holder)
    slug = tournament.slug

    aside = _aside(client, tournament)

    expected = [
        reverse("tournament:league_list", kwargs={"slug": slug}),
        reverse("tournament:team_list_all", kwargs={"slug": slug}),
        reverse("rescue:landing", kwargs={"slug": slug}),
        reverse("tournament:referee_list", kwargs={"slug": slug}),
        reverse("tournament:league_detail", kwargs={"slug": slug, "abbrev": rl.abbrev}),
        reverse("tournament:league_detail", kwargs={"slug": slug, "abbrev": so.abbrev}),
        reverse("rescue:stage", kwargs={"slug": slug, "abbrev": rl.abbrev, "pk": rescue_stage.pk}),
    ]
    for url in expected:
        assert url in aside, url


def test_scorekeeper_sidebar_adds_enter_results_to_the_visitors_navigation(
    client, tournament, rl, so
):
    keeper = give_permission(UserFactory(), tournament, "soccer.scorekeeper").person.user
    client.force_login(keeper)

    aside = _aside(client, tournament)

    assert reverse("soccer:results_entry", kwargs={"slug": tournament.slug}) in aside
    for league in (rl, so):
        league_page = reverse(
            "tournament:league_detail", kwargs={"slug": tournament.slug, "abbrev": league.abbrev}
        )
        assert league_page in aside


def test_reviewer_keeps_the_league_tree(client, tournament, rl):
    from documents.models import Reviewer

    reviewer = UserFactory()
    Reviewer.objects.create(user=reviewer, league=rl)
    client.force_login(reviewer)

    aside = _aside(client, tournament)

    league_page = reverse(
        "tournament:league_detail", kwargs={"slug": tournament.slug, "abbrev": rl.abbrev}
    )
    assert league_page in aside


def test_host_keeps_full_navigation(client, tournament, rl, so):
    user = UserFactory()
    TournamentMembershipFactory(user=user, tournament=tournament, role="host")
    client.force_login(user)
    ctx = client.get(_dashboard_url(tournament)).context
    assert len(ctx["nav_tournament_leagues"]) == 2
    assert {Cap.MAIL_SEND, Cap.TOURNAMENT_LEAGUES_MANAGE} <= ctx["nav_caps"]


def test_committee_without_any_league_still_opens_everyone(client, tournament):
    chair = UserFactory()
    give_permission(chair, tournament, "rescue.committee")
    client.force_login(chair)

    assert Cap.STAFF_GRANT in client.get(_dashboard_url(tournament)).context["nav_caps"]
    assert (
        client.get(reverse("tournament:people", kwargs={"slug": tournament.slug})).status_code
        == 200
    )


def test_judge_sees_the_public_rescue_pages_on_dashboard_and_landing(client, tournament, rl):
    StageFactory(league=rl, league_app="rescue", stage_type="line")
    judge = UserFactory()
    give_permission(judge, tournament, "rescue.judge")
    client.force_login(judge)
    slug = tournament.slug

    dashboard = client.get(reverse("tournament:dashboard", kwargs={"slug": slug}))
    landing = client.get(reverse("rescue:landing", kwargs={"slug": slug}))

    assert dashboard.status_code == landing.status_code == 200
    league_page = reverse("tournament:league_detail", kwargs={"slug": slug, "abbrev": rl.abbrev})
    assert league_page in dashboard.content.decode()
    landing_html = landing.content.decode()
    assert league_page in landing_html
    assert "No Rescue leagues yet" not in landing_html
    # Setup pages stay hidden: the judge holds no capability to open them.
    for name in ("rescue:rounds", "rescue:fields", "cabinet:browse"):
        assert reverse(name, kwargs={"slug": slug}) not in landing_html, name


def test_display_labels_name_the_sport_once():
    labels = {key: role.display_label for key, role in ROLES.items()}
    assert labels["rescue.reviewer"] == "Rescue: Document reviewer"
    assert labels["soccer.reviewer"] == "Soccer: Document reviewer"
    assert labels["soccer.scorekeeper"] == "Soccer: Scorekeeper"
    assert labels["soccer.committee"] == "Soccer committee"
    assert labels["onstage.reviewer"] == "OnStage: Document reviewer"
    assert labels["onstage.committee"] == "OnStage committee"
    assert all(label.startswith(("Rescue", "Soccer", "OnStage")) for label in labels.values())
