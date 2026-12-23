"""One page per person (``core.views.person_page.PersonUpdateView``): organizers open anyone's, a
sport's committee the people of its sport, and a referee's Referee card is on that page for
whoever manages referees. A committee changes only the roles its Decide picker offers for the
person, and moves no account it could not give every role of."""

import pytest
from django.contrib.auth import get_user_model
from django.core import mail

from core.people.models import RoleAssignment
from core.people.service import give_role, permission_role, referee_role
from core.tests.facet_runner import run_facets
from core.tests.factories import LeagueFactory, PersonFactory, RoleFactory, UserFactory
from core.tests.person_page_helpers import person_page_data, person_url, post_person_page
from soccer.models import Referee
from soccer.tests.factories import RefereeFactory, RefereeLeagueEligibilityFactory

pytestmark = pytest.mark.django_db

User = get_user_model()


@pytest.fixture
def tour(public_tournament):
    return public_tournament


def _held(person) -> set[str]:
    """The roles ``person`` holds, as the tokens the page posts."""
    return {
        assignment.role.permission or str(assignment.role_id)
        for assignment in RoleAssignment.objects.filter(person=person).select_related("role")
    }


def _volunteer(tour, sport, *roles, **extra):
    person = PersonFactory(tournament=tour, league_type=sport, status="approved", **extra)
    for key in roles:
        give_role(person, permission_role(tour, key))
    return person


def _card_present(response) -> bool:
    return "data-referee-card" in response.content.decode()


# -- who opens the page -------------------------------------------------------------------


def facet_a_committee_opens_the_people_of_its_own_sport_only(client_for, tour):
    rescue_person = _volunteer(tour, "rescue")
    soccer_person = _volunteer(tour, "soccer")
    chair = client_for("rescue.committee")

    assert chair.get(person_url(tour, rescue_person)).status_code == 200
    assert chair.get(person_url(tour, soccer_person)).status_code == 403
    assert post_person_page(chair, tour, soccer_person, first_name="Changed").status_code == 403
    soccer_person.refresh_from_db()
    assert soccer_person.first_name != "Changed"


def facet_a_person_of_no_sport_is_any_committees_and_a_wish_for_a_role_of_no_sport_is_not(
    client_for, tour
):
    nobody = PersonFactory(tournament=tour, status="approved", league_type="")
    assert client_for("onstage.committee").get(person_url(tour, nobody)).status_code == 200
    desk = PersonFactory(
        tournament=tour,
        status="approved",
        league_type="",
        preferred_roles=[{"role_name": "Desk", "league": None, "rank": 1}],
    )
    assert client_for("onstage.committee").get(person_url(tour, desk)).status_code == 403
    assert client_for("host").get(person_url(tour, desk)).status_code == 200


# -- the Referee card ---------------------------------------------------------------------


def facet_the_soccer_committee_edits_the_referee_card_on_the_person_page(client_for, tour):
    soccer = LeagueFactory(tournament=tour, league_type="soccer", abbrev="SE")
    referee = RefereeFactory(tournament=tour)
    chair = client_for("soccer.committee")

    page = chair.get(person_url(tour, referee.person))
    assert _card_present(page)
    response = post_person_page(
        chair,
        tour,
        referee.person,
        {"leagues": [soccer.pk], "wanted_leagues": [soccer.pk], "organizations": "Robo Club"},
    )

    assert response.status_code == 302
    referee.refresh_from_db()
    assert referee.organizations == ["Robo Club"]
    assert referee.league_eligibilities.get().wants is True


def facet_a_rescue_committee_gets_no_referee_card_and_changes_no_referee_field(client_for, tour):
    soccer = LeagueFactory(tournament=tour, league_type="soccer")
    referee = RefereeFactory(tournament=tour, person__league_type="rescue")
    RefereeLeagueEligibilityFactory(referee=referee, league=soccer)
    chair = client_for("rescue.committee")

    page = chair.get(person_url(tour, referee.person))
    assert page.status_code == 200 and not _card_present(page)
    assert "referee_form" not in page.context

    data = person_page_data(referee.person)
    data |= {"referee-leagues": [], "referee-organizations": "Not allowed", "referee-active": ""}
    assert chair.post(person_url(tour, referee.person), data).status_code in (200, 302)
    referee.refresh_from_db()
    assert referee.organizations != ["Not allowed"]
    assert referee.league_eligibilities.filter(league=soccer).exists()


def facet_the_card_errors_show_with_the_persons_and_nothing_is_saved(client_for, tour):
    referee = RefereeFactory(tournament=tour, person__first_name="Ada")
    response = post_person_page(
        client_for("host"),
        tour,
        referee.person,
        {"experience_level": "9"},
        first_name="Renamed",
    )
    assert response.status_code == 400
    assert "Referee card not saved" in response.content.decode()
    referee.person.refresh_from_db()
    assert referee.person.first_name == "Ada"
    # And the other way round: the person's e-mail is taken, so the card is not saved.
    other = PersonFactory(tournament=tour, email="taken@example.org")
    response = post_person_page(
        client_for("host"),
        tour,
        referee.person,
        {"organizations": "Changed School"},
        email=other.email,
    )
    assert response.status_code == 400
    referee.refresh_from_db()
    assert referee.organizations != ["Changed School"]


def facet_taking_the_referee_role_on_the_page_removes_the_record_the_card_posts(client_for, tour):
    referee = RefereeFactory(tournament=tour)
    person = referee.person
    give_role(person, referee_role(tour))
    response = post_person_page(
        client_for("host"), tour, person, {"organizations": "Posted"}, assigned_roles=[]
    )
    assert response.status_code == 302
    assert not Referee.objects.filter(person=person).exists()
    assert not RoleAssignment.objects.filter(person=person).exists()


# -- what a committee may change ----------------------------------------------------------


def facet_a_committee_cannot_give_a_committee_an_organizer_or_another_sports_role(client_for, tour):
    account = UserFactory(email="ada@example.org")
    person = _volunteer(tour, "rescue", email="ada@example.org", user=account)
    chair = client_for("rescue.committee")
    for key in ("rescue.committee", "soccer.inspector"):
        response = post_person_page(chair, tour, person, assigned_roles=["rescue.judge", key])
        assert response.status_code == 400, key
        assert _held(person) == set(), key
    ok = post_person_page(chair, tour, person, assigned_roles=["rescue.judge"])
    assert ok.status_code == 302
    assert _held(person) == {"rescue.judge"}


def facet_a_committee_leaves_the_roles_it_could_not_offer_as_they_are(client_for, tour):
    person = _volunteer(tour, "rescue", "rescue.judge", "rescue.committee", "soccer.inspector")
    custom = RoleFactory(tournament=tour, name="Other sport desk", sport="onstage")
    give_role(person, custom)
    chair = client_for("rescue.committee")

    html = chair.get(person_url(tour, person)).content.decode()
    assert "rescue.judge" in html
    # The page offers no committee role and no other sport's role, so it cannot take them.
    form = chair.get(person_url(tour, person)).context["form"]
    offered = {value for value, _label in _flat(form.fields["assigned_roles"].choices)}
    assert "rescue.committee" not in offered and "soccer.inspector" not in offered
    assert str(custom.pk) not in offered

    response = post_person_page(chair, tour, person, assigned_roles=[])  # untick everything shown
    assert response.status_code == 302
    assert _held(person) == {"rescue.committee", "soccer.inspector", str(custom.pk)}


def _flat(choices):
    for value, label in choices:
        if isinstance(label, (list, tuple)):
            yield from _flat(label)
        else:
            yield value, label


def facet_a_rescue_committee_cannot_move_the_account_of_a_soccer_referee(client_for, tour):
    """The referee role has no permission set, so the account gate must count it as a role the
    committee cannot give."""
    account = UserFactory(email="ref@example.org")
    person = _volunteer(tour, "rescue", email="ref@example.org", user=account)
    RefereeFactory(tournament=tour, person=person)
    give_role(person, referee_role(tour))
    chair = client_for("rescue.committee")

    page = chair.get(person_url(tour, person))
    assert page.status_code == 200 and "link_account" not in page.context["form"].fields

    for email in ("mine@example.org", ""):
        response = post_person_page(chair, tour, person, email=email, assigned_roles=[])
        assert response.status_code == 400, email
        assert "only an organizer" in str(response.context["form"].errors["email"])
    # The tick is hidden: a post without it must not unlink, and one with it must not link.
    assert post_person_page(chair, tour, person, assigned_roles=[]).status_code == 302
    link = post_person_page(chair, tour, person, link_account="on", assigned_roles=[])
    assert link.status_code == 302
    person.refresh_from_db()
    assert (person.email, person.user_id) == ("ref@example.org", account.pk)


def facet_the_soccer_committee_still_changes_a_referees_account_e_mail(client_for, tour):
    account = UserFactory(email="ref@example.org")
    person = _volunteer(tour, "soccer", email="ref@example.org", user=account)
    RefereeFactory(tournament=tour, person=person)
    give_role(person, referee_role(tour))

    response = post_person_page(
        client_for("soccer.committee"), tour, person, email="new@example.org", link_account="on"
    )

    assert response.status_code == 302
    person.refresh_from_db()
    assert person.email == "new@example.org"  # the account stays linked, as for an organizer
    assert person.user_id == account.pk


def facet_a_committee_keeps_the_sports_a_person_already_helps_in(client_for, tour):
    person = _volunteer(tour, "rescue", email="")
    person.set_disciplines(["rescue", "soccer"])
    person.save()

    response = post_person_page(client_for("soccer.committee"), tour, person, first_name="Ann")

    assert response.status_code == 302
    person.refresh_from_db()
    assert person.discipline_list == ["rescue", "soccer"] and person.league_type == "rescue"


def facet_a_linked_referee_with_another_person_e_mail_saves_with_the_schedule_box_as_shown(
    client_for, tour
):
    """The Schedule emails box belongs to the sign-in account: a person e-mail that differs from
    it must not make the untouched box ask for the consent again."""
    from core.notifications.optin import has_active_optin, record_optin

    account = UserFactory(email="account@example.org")
    person = _volunteer(tour, "soccer", email="contact@example.org", user=account)
    RefereeFactory(tournament=tour, person=person)
    give_role(person, referee_role(tour))
    record_optin(tour, "account@example.org", source="host")

    response = post_person_page(client_for("host"), tour, person, {"notify": "on"})

    assert response.status_code == 302, response.context["referee_form"].errors
    assert has_active_optin(tour, "account@example.org")
    assert not has_active_optin(tour, "contact@example.org")


def facet_a_committee_keeps_the_account_choice_for_an_ordinary_volunteer(client_for, tour):
    account = UserFactory(email="ada@example.org")
    ada = _volunteer(tour, "rescue", "rescue.judge", email="ada@example.org", user=account)
    chair = client_for("rescue.committee")

    assert "link_account" in chair.get(person_url(tour, ada)).context["form"].fields
    response = post_person_page(chair, tour, ada, link_account=None)
    assert response.status_code == 302
    ada.refresh_from_db()
    assert ada.user_id is None  # unticked: unlinked, as for an organizer


def facet_a_committee_links_a_new_e_mail_and_mails_the_role_it_gave(client_for, tour):
    ada = _volunteer(tour, "rescue", email="")
    account = UserFactory(email="ada@example.org")
    mail.outbox.clear()
    response = post_person_page(
        client_for("rescue.committee"),
        tour,
        ada,
        email="ada@example.org",
        link_account="on",
        assigned_roles=["rescue.judge"],
    )
    assert response.status_code == 302
    ada.refresh_from_db()
    assert ada.user_id == account.pk and _held(ada) == {"rescue.judge"}
    assert [m.to for m in mail.outbox] == [["ada@example.org"]]


def test_the_person_page_of_a_committee_and_a_referee_card(client_for, tour):
    """One world, many facets, each rolled back (``run_facets``): the world is paid for once."""
    run_facets(
        locals(),
        facet_a_committee_opens_the_people_of_its_own_sport_only,
        facet_a_person_of_no_sport_is_any_committees_and_a_wish_for_a_role_of_no_sport_is_not,
        facet_the_soccer_committee_edits_the_referee_card_on_the_person_page,
        facet_a_rescue_committee_gets_no_referee_card_and_changes_no_referee_field,
        facet_the_card_errors_show_with_the_persons_and_nothing_is_saved,
        facet_taking_the_referee_role_on_the_page_removes_the_record_the_card_posts,
        facet_a_committee_cannot_give_a_committee_an_organizer_or_another_sports_role,
        facet_a_committee_leaves_the_roles_it_could_not_offer_as_they_are,
        facet_a_rescue_committee_cannot_move_the_account_of_a_soccer_referee,
        facet_the_soccer_committee_still_changes_a_referees_account_e_mail,
        facet_a_committee_keeps_the_sports_a_person_already_helps_in,
        facet_a_linked_referee_with_another_person_e_mail_saves_with_the_schedule_box_as_shown,
        facet_a_committee_keeps_the_account_choice_for_an_ordinary_volunteer,
        facet_a_committee_links_a_new_e_mail_and_mails_the_role_it_gave,
    )
