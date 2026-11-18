"""Hardcoded staff roles: capability checks and who may grant what."""

import pytest
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils.html import escape

from core.models import League, StaffGrant, TournamentMembership
from core.roles import CAP_LABELS, ROLES, TOURNAMENT_CAPS, Cap
from core.scopes import (
    can,
    grantable_roles,
    leagues_for,
)
from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)
from documents.coverage import counting_reviews
from documents.models import sync_reviewer_rows
from tests.helpers import make_scorer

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
    grant(chair, tournament, "rescue.committee")
    client.force_login(chair)
    edit = reverse("tournament:edit", kwargs={"slug": tournament.slug})
    assert client.get(edit).status_code == 403


def test_role_table_lists_every_capability_with_a_hosts_column(client, tournament):
    chair = UserFactory()
    grant(chair, tournament, "rescue.committee")
    client.force_login(chair)

    html = client.get(_panel(tournament)).content.decode()

    assert "What each role can do" in html
    assert ">Organizers<" in html
    for label in (*(r.label for r in ROLES.values()), *CAP_LABELS.values()):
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


def grant(user, tournament, role):
    return StaffGrant.objects.create(user=user, tournament=tournament, role=role)


def grantable_keys(user, tournament):
    return {role.key for role in grantable_roles(user, tournament)}


def test_judge_holds_no_capability_anywhere(tournament, rl, so):
    judge = UserFactory()
    grant(judge, tournament, "rescue.judge")

    assert ROLES["rescue.judge"].caps == frozenset()
    for cap in Cap:
        assert not can(judge, tournament, cap, league=rl)
        assert not can(judge, tournament, cap)
    assert set(leagues_for(judge, tournament, Cap.RESULTS_ENTER)) == set()


def test_grant_covers_the_whole_sport_including_later_leagues(tournament, rl, so):
    keeper = UserFactory()
    grant(keeper, tournament, "soccer.scorekeeper")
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
    grant(chair, tournament, "rescue.committee")

    assert grantable_keys(chair, tournament) == {
        "rescue.inspector",
        "rescue.interviewer",
        "rescue.judge",
        "rescue.reviewer",
    }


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
    from documents.models import Reviewer

    line = _provision(tournament, "RL", "line")
    client.force_login(UserFactory(is_superuser=True))
    client.post(
        _panel(tournament),
        {"action": "grant", "email": "rev@example.org", "assignment": "rescue.reviewer"},
    )
    reviewer = StaffGrant.objects.get(role="rescue.reviewer").user
    maze = _provision(tournament, "RM", "maze")  # created after the grant

    rows = Reviewer.objects.filter(user=reviewer)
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


def test_admin_grant_form_offers_every_role(client, tournament):
    client.force_login(UserFactory(is_superuser=True))

    options = {
        value
        for _group, choices in client.get(_panel(tournament)).context["option_groups"]
        for value, _ in choices
    }

    assert options == {"host", *ROLES}


def test_unknown_role_key_is_rejected_by_the_grant_post(client, tournament):
    client.force_login(UserFactory(is_superuser=True))

    response = client.post(
        _panel(tournament),
        {"action": "grant", "email": "x@example.org", "assignment": "rescue.map_designer"},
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
    sibling = TournamentFactory(region=tournament.region)
    colleague = UserFactory(email="colleague@example.org")
    grant(colleague, sibling, "soccer.scorekeeper")
    stranger = UserFactory(email="stranger@example.org")
    other_region = "usa" if tournament.region != "usa" else "japan"
    grant(stranger, TournamentFactory(region=other_region), "soccer.scorekeeper")
    client.force_login(UserFactory(is_superuser=True))

    suggested = client.get(_panel(tournament)).context["known_accounts"]

    assert colleague in suggested
    assert stranger not in suggested


def test_one_account_holds_several_roles(client, tournament, rl):
    from documents.models import Reviewer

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
    assert Reviewer.objects.filter(user=person, league=rl).exists()
    assert can(person, tournament, Cap.DOCS_REVIEW, league=rl)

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
    holder = grant(UserFactory(), tournament, role).user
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
    keeper = grant(UserFactory(), tournament, "soccer.scorekeeper").user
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


def _sidebar(client, tournament):
    return client.get(_dashboard_url(tournament)).context


def test_committee_without_any_league_still_sees_users_and_roles(client, tournament):
    chair = UserFactory()
    grant(chair, tournament, "rescue.committee")
    client.force_login(chair)

    assert Cap.STAFF_GRANT in _sidebar(client, tournament)["nav_caps"]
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


def test_grant_to_a_deactivated_account_is_refused(client, tournament, rl):
    UserFactory(email="gone@example.org", is_active=False)
    client.force_login(UserFactory(is_superuser=True))

    for assignment in ("host", "rescue.judge"):
        response = client.post(
            _panel(tournament),
            {"action": "grant", "email": "Gone@Example.org", "assignment": assignment},
        )
        assert response.status_code == 400
    assert not StaffGrant.objects.exists()
    assert not TournamentMembership.objects.filter(tournament=tournament).exists()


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


def test_judge_sees_the_public_rescue_pages_on_dashboard_and_landing(client, tournament, rl):
    StageFactory(league=rl, league_app="rescue", stage_type="line")
    judge = UserFactory()
    grant(judge, tournament, "rescue.judge")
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


def _set_roles(client, tournament, person, roles):
    return client.post(
        _panel(tournament),
        {"action": "set_roles", "user": person.pk, "roles": roles},
    )


def test_one_table_lists_one_row_per_person_with_no_view_toggle(client, tournament, rl):
    person = UserFactory(email="both@example.org")
    grant(person, tournament, "rescue.judge")
    grant(person, tournament, "rescue.reviewer")
    client.force_login(UserFactory(is_superuser=True))

    page = client.get(_panel(tournament) + "?view=people")
    html = page.content.decode()

    assert 'data-testid="staff-people"' in html and 'data-testid="staff-grants"' not in html
    assert "Advanced view" not in html and "Invite by e-mail" in html
    assert [r["user"] for r in page.context["people_rows"]] == [person]
    checked = {c["role"].key for c in page.context["people_rows"][0]["cells"] if c["checked"]}
    assert checked == {"rescue.judge", "rescue.reviewer"}


def test_a_ticked_box_names_who_granted_it(client, tournament, rl):
    person = UserFactory(email="granted@example.org")
    host = UserFactory(email="the.host@example.org")
    TournamentMembershipFactory(user=host, tournament=tournament, role="host")
    client.force_login(host)
    client.post(
        _panel(tournament), {"action": "grant", "email": person.email, "roles": ["rescue.judge"]}
    )
    html = client.get(_panel(tournament)).content.decode()
    assert "Granted by the.host@example.org" in html


def test_the_invite_row_grants_a_role_to_a_new_email(client, tournament, rl):
    client.force_login(UserFactory(is_superuser=True))
    response = client.post(
        _panel(tournament),
        {"action": "grant", "email": "new.person@example.org", "roles": ["rescue.judge"]},
    )
    assert response.status_code == 302
    assert StaffGrant.objects.filter(
        user__email="new.person@example.org", role="rescue.judge"
    ).exists()


def test_advanced_save_grants_and_revokes_roles(client, tournament, rl):
    person = UserFactory()
    grant(person, tournament, "rescue.judge")
    admin = UserFactory(is_superuser=True)
    client.force_login(admin)

    response = _set_roles(client, tournament, person, ["rescue.reviewer", "soccer.scorekeeper"])

    assert response.status_code == 302
    roles = StaffGrant.objects.filter(user=person, tournament=tournament)
    assert set(roles.values_list("role", flat=True)) == {"rescue.reviewer", "soccer.scorekeeper"}
    assert all(g.granted_by == admin for g in roles)


def test_advanced_save_adds_no_role_to_a_deactivated_account(client, tournament, rl):
    person = UserFactory(is_active=False)
    grant(person, tournament, "rescue.judge")
    grant(person, tournament, "rescue.reviewer")
    client.force_login(UserFactory(is_superuser=True))

    _set_roles(client, tournament, person, ["rescue.judge", "soccer.scorekeeper"])
    assert set(StaffGrant.objects.filter(user=person).values_list("role", flat=True)) == {
        "rescue.judge",
        "rescue.reviewer",
    }

    _set_roles(client, tournament, person, ["rescue.judge"])
    assert set(StaffGrant.objects.filter(user=person).values_list("role", flat=True)) == {
        "rescue.judge"
    }


def test_advanced_unchecking_everything_removes_the_person(client, tournament, rl):
    person = UserFactory()
    grant(person, tournament, "rescue.judge")
    client.force_login(UserFactory(is_superuser=True))

    _set_roles(client, tournament, person, [])

    assert not StaffGrant.objects.filter(user=person, tournament=tournament).exists()
    assert client.get(_panel(tournament) + "?view=people").context["people_rows"] == []


def test_advanced_reviewer_checkbox_mirrors_league_rows(client, tournament):
    from documents.models import Reviewer

    line = _provision(tournament, "RL", "line")
    person = UserFactory()
    grant(person, tournament, "rescue.judge")
    client.force_login(UserFactory(is_superuser=True))

    _set_roles(client, tournament, person, ["rescue.judge", "rescue.reviewer"])
    mirrored = Reviewer.objects.filter(user=person, league=line)
    assert mirrored.exists()

    _set_roles(client, tournament, person, ["rescue.judge"])
    assert not Reviewer.objects.filter(user=person).exists()


def test_advanced_save_by_committee_cannot_touch_other_sport_roles(client, tournament, rl, so):
    chair = UserFactory()
    grant(chair, tournament, "rescue.committee")
    person = UserFactory()
    grant(person, tournament, "soccer.scorekeeper")
    client.force_login(chair)

    response = _set_roles(client, tournament, person, [])
    assert response.status_code == 403
    response = _set_roles(client, tournament, person, ["soccer.scorekeeper", "soccer.inspector"])
    assert response.status_code == 403
    response = _set_roles(client, tournament, person, ["soccer.scorekeeper", "rescue.committee"])
    assert response.status_code == 403

    assert set(
        StaffGrant.objects.filter(user=person, tournament=tournament).values_list("role", flat=True)
    ) == {"soccer.scorekeeper"}


def test_advanced_save_by_committee_ignores_unchanged_locked_roles(client, tournament, rl):
    chair = UserFactory()
    grant(chair, tournament, "rescue.committee")
    person = UserFactory()
    grant(person, tournament, "rescue.committee")
    grant(person, tournament, "rescue.judge")
    client.force_login(chair)

    # The committee checkbox is disabled in the browser, so it is not submitted.
    response = _set_roles(client, tournament, person, ["rescue.committee", "rescue.reviewer"])

    assert response.status_code == 302
    assert StaffGrant.objects.filter(user=person, tournament=tournament, role="rescue.reviewer")
    assert not StaffGrant.objects.filter(user=person, role="rescue.judge").exists()


def test_advanced_save_for_someone_without_a_grant_here_is_404(client, tournament, rl):
    outsider = UserFactory()
    other = TournamentFactory()
    grant(outsider, other, "rescue.judge")
    client.force_login(UserFactory(is_superuser=True))

    assert _set_roles(client, tournament, outsider, ["rescue.judge"]).status_code == 404
    response = client.post(_panel(tournament), {"action": "set_roles", "user": "abc"})
    assert response.status_code == 404
    assert not StaffGrant.objects.filter(user=outsider, tournament=tournament).exists()


def _autosave(client, tournament, person, roles):
    return client.post(
        _panel(tournament),
        {"action": "set_roles", "user": person.pk, "roles": roles},
        headers={"X-Requested-With": "fetch"},
    )


def test_autosave_answers_json_and_reports_the_last_role_gone(client, tournament, rl):
    person = UserFactory()
    grant(person, tournament, "rescue.judge")
    client.force_login(UserFactory(is_superuser=True))

    response = _autosave(client, tournament, person, ["rescue.judge", "rescue.reviewer"])
    assert response.status_code == 200
    assert response.json() == {
        "ok": True,
        "message": f"Roles updated for {person.email}.",
        "gone": False,
    }

    response = _autosave(client, tournament, person, [])
    assert response.json()["gone"] is True
    assert not StaffGrant.objects.filter(user=person, tournament=tournament).exists()


def test_autosave_refusals_answer_json_and_change_nothing(client, tournament, rl, so):
    chair = UserFactory()
    grant(chair, tournament, "rescue.committee")
    person = UserFactory()
    grant(person, tournament, "soccer.scorekeeper")
    gone = UserFactory(is_active=False)
    grant(gone, tournament, "rescue.judge")
    client.force_login(chair)

    refused = _autosave(client, tournament, person, [])
    deactivated = _autosave(client, tournament, gone, ["rescue.judge", "rescue.reviewer"])
    outsider = _autosave(client, tournament, UserFactory(), ["rescue.judge"])

    assert (refused.status_code, refused.json()["ok"]) == (403, False)
    assert (deactivated.status_code, deactivated.json()["ok"]) == (400, False)
    assert (outsider.status_code, outsider.json()["ok"]) == (404, False)
    assert StaffGrant.objects.filter(user=person, role="soccer.scorekeeper").exists()
    assert set(StaffGrant.objects.filter(user=gone).values_list("role", flat=True)) == {
        "rescue.judge"
    }


def test_granting_host_with_roles_already_held_is_not_a_server_error(client, tournament, rl):
    person = UserFactory(email="both@example.org")
    grant(person, tournament, "rescue.judge")
    client.force_login(UserFactory(is_superuser=True))

    response = client.post(
        _panel(tournament),
        {"action": "grant", "email": "both@example.org", "roles": ["host", "rescue.judge"]},
        follow=True,
    )
    assert response.status_code == 200
    assert TournamentMembership.objects.get(user=person, tournament=tournament).role == "host"
    assert StaffGrant.objects.filter(user=person, tournament=tournament).count() == 1
    shown = [str(m) for m in response.context["messages"]]
    assert shown == ["both@example.org is now an organizer."]


def test_display_labels_name_the_sport_once():
    from core.roles import ROLES

    labels = {key: role.display_label for key, role in ROLES.items()}
    assert labels["rescue.reviewer"] == "Rescue: Document reviewer"
    assert labels["soccer.reviewer"] == "Soccer: Document reviewer"
    assert labels["soccer.scorekeeper"] == "Soccer: Scorekeeper"
    assert labels["soccer.committee"] == "Soccer committee"
    assert labels["onstage.reviewer"] == "OnStage: Document reviewer"
    assert labels["onstage.committee"] == "OnStage committee"
    assert all(label.startswith(("Rescue", "Soccer", "OnStage")) for label in labels.values())


def _submitted_reviews_by(person, league, count):
    from django.utils import timezone

    from core.tests.factories import TeamFactory
    from documents.tests.factories import DocumentFactory, ReviewFactory, SubmissionFactory

    config = DocumentFactory(league=league, name="TDP")
    for _ in range(count):
        submission = SubmissionFactory(
            team=TeamFactory(league=league), document=config, submitted_at=timezone.now()
        )
        ReviewFactory(submission=submission, reviewer=person, submitted_at=timezone.now())


def test_revoke_reviewer_role_form_warns_with_count(client, tournament, rl):
    person = UserFactory(email="rev@example.org")
    grant(person, tournament, "rescue.reviewer")
    sync_reviewer_rows(tournament)
    _submitted_reviews_by(person, rl, 3)
    client.force_login(UserFactory(is_superuser=True))

    html = client.get(_panel(tournament)).content.decode()

    assert "3 submitted reviews will no longer count" in html


def test_revoke_reviewer_role_form_has_no_warning_at_zero(client, tournament, rl):
    person = UserFactory(email="rev@example.org")
    grant(person, tournament, "rescue.reviewer")
    sync_reviewer_rows(tournament)
    client.force_login(UserFactory(is_superuser=True))

    assert "will no longer count" not in client.get(_panel(tournament)).content.decode()


def test_unticking_reviewer_role_drops_the_scores(client, tournament, rl):
    from documents.models import Review

    person = UserFactory(email="rev@example.org")
    grant(person, tournament, "rescue.reviewer")
    sync_reviewer_rows(tournament)
    _submitted_reviews_by(person, rl, 2)
    client.force_login(UserFactory(is_superuser=True))

    _set_roles(client, tournament, person, [])

    assert Review.objects.filter(reviewer=person).count() == 2  # kept, no longer counted
    assert counting_reviews(person, tournament, "rescue") == 0
