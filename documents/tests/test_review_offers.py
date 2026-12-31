"""How many of each document a Document reviewer can review (Ruling AX): the volunteer form asks
it when a Document reviewer role is wished, the applications page and the person form show it,
and organizers edit it on the person form."""

import pytest
from django.core.cache import cache
from django.urls import reverse

from core.models import JoinLink
from core.people.groups import GENERAL
from core.people.models import Person
from core.people.service import permission_role
from core.tests.factories import (
    LeagueFactory,
    PersonFactory,
    RoleFactory,
    TournamentFactory,
    UserFactory,
)
from core.tests.volunteer_form_helpers import TICK, with_profile
from documents.models import ReviewOffer
from documents.tests.factories import DocumentFactory, ReviewBlockFactory, login_host
from tests.helpers import give_permission
from tests.world import module_world

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _clear_ratelimit_cache():
    cache.clear()
    yield
    cache.clear()


def build_world():
    """Rescue Line and Maze, a soccer league; the documents and the roles to wish."""
    t = TournamentFactory(is_public=True, committees_accept=True)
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


world = module_world(build_world)


def _url(tournament):
    return reverse("tournament:volunteer_form", kwargs={"slug": tournament.slug})


def _post(client, world, *roles, group=GENERAL, **counts):
    """Send the volunteer form wishing ``roles`` with ``counts`` (``tdp=3``: the number for the
    world's ``tdp`` document)."""
    data = {"first_name": "Grace", "last_name": "Hopper", "preferred_groups": group, **TICK}
    data.update({f"wish_roles_{role.pk}": str(n) for n, role in enumerate(roles, start=1)})
    data.update({f"review_{world[key].pk}": str(value) for key, value in counts.items()})
    return client.post(_url(world["tournament"]), data)


def _volunteer(client):
    user = with_profile(UserFactory(first_name="Grace", last_name="Hopper"))
    client.force_login(user)
    return user


def _offers(person):
    return dict(ReviewOffer.objects.filter(person=person).values_list("document__name", "count"))


def test_a_waiting_application_keeps_the_numbers_asked_by_its_join_link(client, world):
    volunteer = _volunteer(client)
    link = JoinLink.create_for(
        world["tournament"], auto_approve=False, roles=[world["rescue_reviewer"]]
    )
    names = {"first_name": "Grace", "last_name": "Hopper", **TICK}
    url = reverse("core:join_code", args=[link.code])
    client.post(url, {**names, f"review_{world['maze_tdp'].pk}": "5"})
    person = Person.objects.get(user=volunteer)
    assert (person.status, _offers(person)) == (Person.Status.APPLIED, {"Maze TDP": 5})

    form = client.get(_url(world["tournament"])).context["form"]
    assert form.review_always == [world["rescue_reviewer"].pk]
    shown = {name: form[name].value() for name in form.review_names}
    shown = {name: value for name, value in shown.items() if value is not None}
    answers = {**names, **shown, "token": form["token"].value(), "application_note": "Hi"}
    assert client.post(_url(world["tournament"]), answers).status_code == 302
    person.refresh_from_db()
    assert (person.application_note, _offers(person)) == ("Hi", {"Maze TDP": 5})
    assert person.preferred_roles == []


def test_organizers_see_and_edit_the_numbers_a_committee_only_its_sports(client, world):
    """Slow: two volunteer posts, then the applications page for host and committee and the person form."""
    _volunteer(client)
    _post(client, world, world["rescue_reviewer"], tdp=3, maze_tdp=4)
    _volunteer(client)
    _post(
        client,
        world,
        world["rescue_reviewer"],
        world["soccer_reviewer"],
        group=world["soccer_tdp"].league_id,
        tdp=3,
        poster=2,
        soccer_tdp=4,
    )
    sent = world["tournament"].people.latest("pk")  # an organizer sent them to the committee
    sent.group_league = world["soccer_tdp"].league
    sent.save(update_fields=["group_league"])
    login_host(client, world["tournament"])
    person = PersonFactory(
        tournament=world["tournament"], email="ada@example.org", staff_roles=["rescue.reviewer"]
    )
    ReviewOffer.objects.create(person=person, document=world["tdp"], count=3)
    url = reverse(
        "tournament:person_edit", kwargs={"slug": world["tournament"].slug, "pk": person.pk}
    )

    page = client.get(url)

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
    assert client.post(url, data).status_code == 302
    assert _offers(person) == {"Poster": 7}

    world["poster"].requirement = "off"
    world["poster"].save()
    chair = UserFactory()
    give_permission(chair, world["tournament"], "soccer.committee")
    client.force_login(chair)
    url = reverse("tournament:applications", kwargs={"slug": world["tournament"].slug})

    html = client.get(url).content.decode()

    assert "<dt>Can review</dt><dd>SO Soccer TDP: 4</dd>" in html and "RL TDP" not in html
    login_host(client, world["tournament"])
    html = client.get(url).content.decode()
    url = reverse("tournament:applications_committee", kwargs={"slug": world["tournament"].slug})
    html += client.get(url).content.decode()
    assert "<dt>Can review</dt><dd>RL TDP: 3, RM Maze TDP: 4</dd>" in html
    assert "<dt>Can review</dt><dd>RL TDP: 3, SO Soccer TDP: 4</dd>" in html, "the off one is gone"
