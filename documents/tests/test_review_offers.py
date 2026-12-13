"""How many of each document a Document reviewer can review (Ruling AX): the volunteer form asks
it when a Document reviewer role is wished, the applications page and the person form show it,
and organizers edit it on the person form."""

import pytest
from django.core.cache import cache
from django.urls import reverse

from core.models import JoinLink
from core.people.models import Person
from core.people.service import permission_role
from core.tests.factories import LeagueFactory, PersonFactory, RoleFactory, UserFactory
from documents.models import ReviewOffer
from documents.review_offers import TOO_FEW
from documents.tests.factories import DocumentFactory, ReviewBlockFactory, login_host
from tests.helpers import give_permission

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _clear_ratelimit_cache():
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def world(public_tournament):
    """Rescue Line and Maze, a soccer league; the documents and the roles to wish."""
    t = public_tournament
    line = LeagueFactory(tournament=t, league_type="rescue", name="Rescue Line", abbrev="RL")
    maze = LeagueFactory(tournament=t, league_type="rescue", name="Rescue Maze", abbrev="RM")
    soccer = LeagueFactory(tournament=t, league_type="soccer", name="Soccer Open", abbrev="SO")

    def doc(league, name, rubric=True, **extra):
        document = DocumentFactory(league=league, name=name, **extra)
        if rubric:
            ReviewBlockFactory(document=document)
        return document

    return {
        "tournament": t,
        "line": line,
        "maze": maze,
        "soccer": soccer,
        "tdp": doc(line, "TDP"),
        "poster": doc(line, "Poster"),
        "interview": doc(line, "Interview", rubric=False),
        "vote": doc(line, "Community vote", rubric=False),
        "off": doc(line, "Old journal", requirement="off"),
        "maze_tdp": doc(maze, "Maze TDP"),
        "soccer_tdp": doc(soccer, "Soccer TDP"),
        "rescue_reviewer": permission_role(t, "rescue.reviewer"),
        "soccer_reviewer": permission_role(t, "soccer.reviewer"),
        "runner": RoleFactory(tournament=t, name="Runner"),
    }


def _url(tournament):
    return reverse("tournament:volunteer_form", kwargs={"slug": tournament.slug})


def _post(client, world, *roles, **counts):
    """Send the volunteer form wishing ``roles`` with ``counts`` (``tdp=3``: the number for the
    world's ``tdp`` document)."""
    data = {"first_name": "Grace", "last_name": "Hopper"}
    data.update({f"wish_roles_{role.pk}": str(n) for n, role in enumerate(roles, start=1)})
    data.update({f"review_{world[key].pk}": str(value) for key, value in counts.items()})
    return client.post(_url(world["tournament"]), data)


@pytest.fixture
def volunteer(client):
    user = UserFactory(first_name="Grace", last_name="Hopper")
    client.force_login(user)
    return user


def test_the_form_lists_the_open_documents_with_a_rubric_of_the_reviewer_roles(
    client, volunteer, world
):
    page = client.get(_url(world["tournament"]))

    form = page.context["form"]
    listed = {doc.name for doc in form.review_documents}
    assert listed == {"TDP", "Poster", "Maze TDP", "Soccer TDP"}  # no interview, vote or Off one
    html = page.content.decode()
    assert "Documents you can review" in html
    assert "Only if you wish a Document reviewer role" in html  # the note without the script
    rescue, soccer = world["rescue_reviewer"].pk, world["soccer_reviewer"].pk
    rows = {doc.name: doc.review_role_ids for doc in form.review_documents}
    assert rows["TDP"] == rows["Maze TDP"] == str(rescue)
    assert rows["Soccer TDP"] == str(soccer)
    assert f'data-review-roles="{rescue}"' in html and "review_counts.js" in html


def test_no_reviewer_role_to_wish_lists_no_documents(client, volunteer, world):
    world["rescue_reviewer"].delete()
    world["soccer_reviewer"].delete()

    page = client.get(_url(world["tournament"]))

    assert page.context["form"].review_documents == []
    assert "Documents you can review" not in page.content.decode()


def test_a_reviewer_wish_saves_the_numbers_of_its_leagues_only(client, volunteer, world):
    response = _post(
        client, world, world["rescue_reviewer"], tdp=3, poster=0, maze_tdp=4, soccer_tdp=9
    )

    assert response.status_code == 302
    person = Person.objects.get(user=volunteer)
    offers = dict(ReviewOffer.objects.filter(person=person).values_list("document__name", "count"))
    assert offers == {"TDP": 3, "Poster": 0, "Maze TDP": 4}  # not the soccer one


def test_two_reviewer_wishes_list_the_documents_of_both(client, volunteer, world):
    _post(client, world, world["soccer_reviewer"], world["rescue_reviewer"], tdp=2, soccer_tdp=3)

    person = Person.objects.get(user=volunteer)
    offers = dict(ReviewOffer.objects.filter(person=person).values_list("document__name", "count"))
    assert offers == {"TDP": 2, "Soccer TDP": 3}


def test_without_a_reviewer_wish_the_numbers_are_cleared(client, volunteer, world):
    response = _post(client, world, world["runner"], tdp=99, soccer_tdp=2)

    assert response.status_code == 302, "a number of a hidden document is not checked either"
    assert not ReviewOffer.objects.exists()


@pytest.mark.parametrize("counts", [{}, {"tdp": 2, "maze_tdp": 2}])
def test_a_reviewer_wish_needs_at_least_five_in_total(client, volunteer, world, counts):
    response = _post(client, world, world["rescue_reviewer"], soccer_tdp=20, **counts)

    assert response.status_code == 200
    assert TOO_FEW in response.content.decode()
    assert "at least 5 in total" in TOO_FEW
    assert not Person.objects.filter(user=volunteer).exists()


def test_a_number_above_50_is_refused(client, volunteer, world):
    response = _post(client, world, world["rescue_reviewer"], tdp=51)

    assert response.status_code == 200
    assert response.context["form"].errors[f"review_{world['tdp'].pk}"]


def test_a_declined_volunteer_cannot_replace_the_numbers_sent_before(client, volunteer, world):
    _post(client, world, world["rescue_reviewer"], tdp=3, poster=3)
    person = Person.objects.get(user=volunteer)
    person.status = Person.Status.DECLINED
    person.save()

    page = client.get(_url(world["tournament"]))
    assert page.context["form"][f"review_{world['tdp'].pk}"].value() == 3  # starts from them

    _post(client, world, world["soccer_reviewer"], soccer_tdp=6)
    offers = dict(ReviewOffer.objects.filter(person=person).values_list("document__name", "count"))
    assert offers == {"TDP": 3, "Poster": 3}  # the refused application changes nothing


def test_an_auto_approve_link_giving_the_reviewer_role_asks_the_numbers(client, volunteer, world):
    link = JoinLink.create_for(
        world["tournament"], auto_approve=True, roles=[world["rescue_reviewer"]]
    )
    url = reverse("core:join_code", args=[link.code])

    form = client.get(url).context["form"]
    assert "wish_roles" not in form.fields
    assert {doc.name for doc in form.review_documents} == {"TDP", "Poster", "Maze TDP"}
    assert form.review_always == [world["rescue_reviewer"].pk]

    refused = client.post(url, {"first_name": "Grace", "last_name": "Hopper"})
    assert TOO_FEW in refused.content.decode()

    client.post(
        url,
        {"first_name": "Grace", "last_name": "Hopper", f"review_{world['maze_tdp'].pk}": "5"},
    )
    person = Person.objects.get(user=volunteer)
    assert person.status == Person.Status.APPROVED
    assert list(ReviewOffer.objects.filter(person=person).values_list("count", flat=True)) == [5]


def test_the_applications_page_shows_the_numbers(client, volunteer, world):
    _post(client, world, world["rescue_reviewer"], tdp=3, maze_tdp=4)
    login_host(client, world["tournament"])

    page = client.get(reverse("tournament:applications", kwargs={"slug": world["tournament"].slug}))

    assert "Can review: RL TDP: 3, RM Maze TDP: 4" in page.content.decode()


def test_a_committee_sees_only_its_sports_numbers_and_off_documents_drop_out(
    client, volunteer, world
):
    _post(
        client,
        world,
        world["rescue_reviewer"],
        world["soccer_reviewer"],
        tdp=3,
        poster=2,
        soccer_tdp=4,
    )
    world["poster"].requirement = "off"
    world["poster"].save()
    chair = UserFactory()
    give_permission(chair, world["tournament"], "soccer.committee")
    client.force_login(chair)
    url = reverse("tournament:applications", kwargs={"slug": world["tournament"].slug})

    html = client.get(url).content.decode()

    assert "Can review: SO Soccer TDP: 4" in html and "RL TDP" not in html
    login_host(client, world["tournament"])
    assert "Can review: RL TDP: 3, SO Soccer TDP: 4" in client.get(url).content.decode()


def test_the_person_form_shows_and_edits_the_numbers_of_their_reviewer_roles(host_client, world):
    person = PersonFactory(
        tournament=world["tournament"], email="ada@example.org", staff_roles=["rescue.reviewer"]
    )
    ReviewOffer.objects.create(person=person, document=world["tdp"], count=3)
    url = reverse(
        "tournament:person_edit", kwargs={"slug": world["tournament"].slug, "pk": person.pk}
    )

    page = host_client.get(url)

    form = page.context["form"]
    assert {doc.name for doc in form.review_documents} == {"TDP", "Poster", "Maze TDP"}
    assert form[f"review_{world['tdp'].pk}"].value() == 3
    assert "Documents they can review" in page.content.decode()

    data = {
        "first_name": person.first_name,
        "last_name": person.last_name,
        "email": person.email,
        "assigned_roles": form.fields["assigned_roles"].initial,
        "link_account": "on",
        f"review_{world['tdp'].pk}": "",
        f"review_{world['poster'].pk}": "7",
    }
    assert host_client.post(url, data).status_code == 302
    offers = dict(ReviewOffer.objects.filter(person=person).values_list("document__name", "count"))
    assert offers == {"Poster": 7}
