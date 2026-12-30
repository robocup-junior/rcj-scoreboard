import re
from html import unescape
from urllib.parse import quote

import pytest
from django.contrib.auth import get_user_model
from django.test import Client
from django.urls import reverse

from core.forms.volunteer import VolunteerForm
from core.models import Person, RoleAssignment, TournamentMembership
from core.people.csv_import import COLUMN_ORDER
from core.people.service import give_role, permission_role, referee_by_name, referee_role
from core.tests.factories import (
    PersonFactory,
    RegionAdminFactory,
    RoleAssignmentFactory,
    RoleFactory,
    UserFactory,
)
from core.tests.people_views_helpers import _committee, _grid_save, _url
from core.tests.people_views_helpers import tour as tour
from core.tests.people_views_helpers import vocabulary as vocabulary
from tests.facets import run_facets
from tests.helpers import (
    give_permission,
    held_keys,
    make_caller,
    pick_rows,
    picked,
)

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _public_tournament(public_tournament):
    """Public on purpose: volunteer data must stay host-only even then."""


def facet_a_foreign_volunteer_pk_is_not_found(host_client, tournament):
    foreign = PersonFactory()
    assert host_client.get(_url("person_edit", tournament, pk=foreign.pk)).status_code == 404


# -- the Everyone page ---------------------------------------------------------------


def _organizer_role_holder(tournament, email, key):
    """An unlinked rescue person with ``email`` holding the role carrying ``key``, which a sport
    committee cannot give: whoever gets their account gets that role."""
    person = PersonFactory(tournament=tournament, email=email, league_type="rescue")
    RoleAssignment.objects.create(person=person, role=permission_role(tournament, key))
    return person


def facet_everyone_lists_hosts_committee_volunteers_and_referees(
    host_client, host, tournament, vocabulary
):
    from soccer.tests.factories import RefereeFactory

    region_admin = RegionAdminFactory(region=tournament.region).user
    chair = PersonFactory(
        tournament=tournament, last_name="Chair", staff_roles=["rescue.committee"]
    )
    helper = PersonFactory(tournament=tournament, last_name="Helper")
    RoleAssignmentFactory(person=helper, role=vocabulary["maze"])
    referee = RefereeFactory(tournament=tournament, person__last_name="Whistle").person
    RoleAssignmentFactory(person=referee, role=referee_role(tournament))
    PersonFactory(tournament=tournament, last_name="Waiting", status=Person.Status.APPLIED)

    response = host_client.get(_url("people", tournament))

    assert response.status_code == 200
    assert [m.user for m in response.context["memberships"]] == [host]
    assert [ra.user for ra in response.context["inherited_admins"]] == [region_admin]
    assert set(response.context["people"]) == {chair, helper, referee}
    html = response.content.decode()
    # Organizers come first, above the list of people.
    assert html.index(host.email) < html.index("Chair") < html.index("Whistle")
    assert region_admin.email in html


def facet_filter_is_saved_and_restored(host_client, tournament, roster):
    first = host_client.get(_url("people", tournament), {"q": "ada"})
    assert list(first.context["people"]) == [roster["judge"]]
    assert first.context["count_label"] == "1 of 4 people"

    again = host_client.get(_url("people", tournament))
    assert again.context["state"].restored
    assert list(again.context["people"]) == [roster["judge"]]
    assert "Showing your saved filter" in again.content.decode()

    cleared = host_client.get(_url("people", tournament), {"clear": "1"})
    assert len(cleared.context["people"]) == 4
    assert not cleared.context["state"].restored


def facet_a_sports_page_keeps_its_own_saved_filter(host_client, tournament, roster):
    host_client.get(_url("people", tournament), {"q": "ada"})
    sport_page = host_client.get(_sport_url("soccer", tournament))
    assert not sport_page.context["state"].restored
    assert list(sport_page.context["people"]) == [roster["wisher"]]


def facet_a_committee_opens_everyone_scoped_to_its_sport(client, tournament, roster):
    _committee(client, tournament, "rescue")
    response = client.get(_url("people", tournament))
    assert response.status_code == 200
    assert response.context["sport"] == "rescue"
    assert list(response.context["people"]) == [roster["judge"]]
    # Another sport's page stays shut, by URL or by ?sport=.
    assert client.get(_url("people", tournament), {"sport": "soccer"}).context["sport"] == "rescue"
    assert client.get(_sport_url("soccer", tournament)).status_code == 403


def facet_the_league_filter_finds_holders_of_its_roles_and_its_referees(
    host_client, tournament, roster, vocabulary
):
    from soccer.tests.factories import RefereeFactory

    referee = RefereeFactory(tournament=tournament, person__league_type="soccer").person
    referee.referee.league_eligibilities.create(league=vocabulary["soccer"])
    response = host_client.get(_url("people", tournament), {"league": vocabulary["rescue"].pk})
    assert list(response.context["people"]) == [roster["judge"]]
    response = host_client.get(_url("people", tournament), {"league": vocabulary["soccer"].pk})
    assert list(response.context["people"]) == [referee]


# -- organizers -------------------------------------------------------------------------


def facet_a_region_admin_appoints_the_organizers(host_client, host, tournament, mailoutbox):
    new = {"action": "add_organizer", "email": "New.Host@Example.org"}
    host_client.post(_url("people", tournament), new)
    assert not TournamentMembership.objects.filter(user__email="new.host@example.org").exists()
    host_client = Client()
    admin = make_caller("region_admin", tournament)
    TournamentMembership.objects.create(user=admin, tournament=tournament, role="host")
    host_client.force_login(admin)
    response = host_client.post(
        _url("people", tournament), {"action": "add_organizer", "email": "New.Host@Example.org"}
    )
    assert response.status_code == 302
    added = TournamentMembership.objects.get(
        tournament=tournament, user__email="new.host@example.org"
    )
    assert [m.to for m in mailoutbox] == [["new.host@example.org"]]
    host_client.post(
        _url("people", tournament), {"action": "add_organizer", "email": "new.host@example.org"}
    )
    assert len(mailoutbox) == 1, "an organizer already is one: no second mail"

    response = host_client.post(
        _url("people", tournament), {"action": "remove_organizer", "pk": added.pk}
    )
    assert response.status_code == 302
    assert not TournamentMembership.objects.filter(pk=added.pk).exists()
    own = TournamentMembership.objects.get(tournament=tournament, user=admin)
    host_client.post(_url("people", tournament), {"action": "remove_organizer", "pk": own.pk})
    assert TournamentMembership.objects.filter(pk=own.pk).exists(), "never your own"


def facet_organizer_changes_refuse_committees_deactivated_accounts_and_bad_pks(
    client, host_client, host, tournament
):
    admin = make_caller("region_admin", tournament)
    host_client = Client()
    host_client.force_login(admin)
    UserFactory(email="gone@example.org", is_active=False)
    response = host_client.post(
        _url("people", tournament), {"action": "add_organizer", "email": "Gone@Example.org"}
    )
    assert response.status_code == 302
    assert not TournamentMembership.objects.filter(user__email="gone@example.org").exists()
    bad = {"action": "remove_organizer", "pk": "abc"}
    assert host_client.post(_url("people", tournament), bad).status_code == 404

    _committee(client, tournament, "rescue")
    own = TournamentMembership.objects.get(tournament=tournament, user=host)
    for data in (
        {"action": "add_organizer", "email": "x@example.org"},
        {"action": "remove_organizer", "pk": own.pk},
    ):
        assert client.post(_url("people", tournament), data).status_code == 403
    assert TournamentMembership.objects.filter(pk=own.pk).exists()
    assert not get_user_model().objects.filter(email="x@example.org").exists()


# -- moving an account: committees forging a POST (Ruling AA) --------------------------


def facet_a_committee_cannot_add_a_person_over_an_existing_record(client, tournament, vocabulary):
    boss = _organizer_role_holder(tournament, "boss@example.org", "rescue.committee")
    _committee(client, tournament, "rescue")

    response = client.post(
        _url("person_create", tournament),
        {
            "first_name": "Boss",
            "last_name": "Again",
            "email": "BOSS@example.org",
            "assigned_roles": ["rescue.judge"],
            "link_account": "on",
        },
    )

    assert response.status_code == 400
    assert "email" in response.context["form"].errors
    boss.refresh_from_db()
    assert boss.user_id is None
    same = Person.objects.filter(tournament=tournament, email__iexact="boss@example.org")
    assert list(same) == [boss]


def facet_a_committee_cannot_change_an_email_on_the_person_page(client, tournament, vocabulary):
    boss = _organizer_role_holder(tournament, "boss@example.org", "rescue.committee")
    chair = _committee(client, tournament, "rescue")
    data = {"first_name": boss.first_name, "last_name": boss.last_name, "email": "mine@example.org"}

    response = client.post(_url("person_edit", tournament, pk=boss.pk), data)
    assert response.status_code == 400
    assert "only an organizer" in str(response.context["form"].errors["email"])
    boss.refresh_from_db()
    assert boss.email == "boss@example.org"
    # The form itself refuses it too, whoever reaches it (core.people.default_roles.may_move_account).
    form = VolunteerForm(data, instance=boss, tournament=tournament, actor=chair)
    assert not form.is_valid()
    assert "only an organizer" in str(form.errors["email"])


def facet_the_import_refuses_an_email_move_by_whoever_cannot_give_the_roles(tournament, host):
    """The confirm's own check (Ruling AA), whoever reaches it: the page itself is organizers'."""
    from django.core.exceptions import ValidationError
    from django.test import RequestFactory

    from core.views.people_import import PeopleImportConfirmView

    boss = _organizer_role_holder(tournament, "boss@example.org", "rescue.committee")
    chair = UserFactory()
    give_permission(chair, tournament, "rescue.committee")
    view = PeopleImportConfirmView()
    view.request = RequestFactory().post("/")
    view.kwargs = {"slug": tournament.slug}

    view.request.user = chair
    with pytest.raises(ValidationError, match="only an organizer"):
        view.check_email_move(boss, "mine@example.org")
    view.check_email_move(boss, "BOSS@example.org")  # the same address: no move
    view.check_email_move(boss, "")  # a blank cell leaves it alone
    view.request.user = host
    view.check_email_move(boss, "mine@example.org")


def facet_a_member_of_two_committees_adds_to_the_sport_shown(client, tournament, vocabulary):
    chair = UserFactory()
    give_permission(chair, tournament, "rescue.committee")
    give_permission(chair, tournament, "soccer.committee")
    client.force_login(chair)

    page = client.get(_url("people", tournament), {"sport": "soccer"})
    create = page.context["create_url"]
    assert create == f"{_url('person_create', tournament)}?sport=soccer"
    response = client.post(
        create,
        {
            "first_name": "Sam",
            "last_name": "Keeper",
            "email": "sam@example.org",
            "assigned_roles": ["soccer.inspector"],
            "link_account": "on",
        },
    )
    assert response.status_code == 302
    assert response["Location"] == f"{_url('people', tournament)}?sport=soccer"
    sam = Person.objects.get(tournament=tournament, email="sam@example.org")
    assert sam.discipline_list == ["soccer"]


def facet_add_person_from_a_sports_page_returns_to_it(client, tournament, vocabulary):
    _committee(client, tournament, "rescue")
    page = client.get(_sport_url("rescue", tournament))
    create = page.context["create_url"]
    assert create.startswith(f"{_url('person_create', tournament)}?sport=rescue&next=")
    response = client.post(
        create,
        {
            "first_name": "Ada",
            "last_name": "Judge",
            "email": "ada@example.org",
            "assigned_roles": ["rescue.judge"],
            "link_account": "on",
        },
    )
    assert response.status_code == 302, response.context["form"].errors
    assert response["Location"] == _sport_url("rescue", tournament)


@pytest.fixture
def roster(tournament, vocabulary):
    """Four volunteers, listed in this order: league type first, unset ones last."""
    judge = PersonFactory(
        tournament=tournament, first_name="Ada", last_name="Judge", league_type="rescue"
    )
    RoleAssignmentFactory(person=judge, role=vocabulary["maze"])
    return {
        "judge": judge,
        "wisher": PersonFactory(
            tournament=tournament,
            first_name="Grace",
            last_name="Wisher",
            league_type="soccer",
            preferences="Anything with a stopwatch",
        ),
        "bystander": PersonFactory(tournament=tournament, last_name="Bystander"),
        "scorer": PersonFactory(
            tournament=tournament, last_name="Scorer", staff_roles=["soccer.inspector"]
        ),
    }


FILTERS = [
    ({"role": "soccer.inspector"}, ["scorer"], "built-in role"),
    ({"unassigned": "1"}, ["wisher", "bystander"], "no role: built-in counts as one"),
    ({"league_type": "none"}, ["bystander", "scorer"], "league type not set"),
    (
        {"role": "abc", "league_type": "?"},
        ["judge", "wisher", "bystander", "scorer"],
        "garbage filters show all, presorted by league type",
    ),
]


def facet_list_filters_narrow_the_rows(host_client, tournament, vocabulary, roster):
    for params, expected, label in FILTERS:
        if params.get("role") in vocabulary:
            params = {**params, "role": vocabulary[params["role"]].pk}

        response = host_client.get(_url("people", tournament), params)

        assert response.status_code == 200, label
        assert list(response.context["people"]) == [roster[key] for key in expected], label


def facet_paging_bounds_the_rows_but_not_the_filter_the_count_or_the_badges(
    host_client, tournament, roster, monkeypatch
):
    url = _url("people", tournament)
    with monkeypatch.context() as patch:
        patch.setattr("core.views.people.PAGE_SIZE", 2)
        for layout in ({}, {"view": "grid"}):
            first = host_client.get(url, layout)
            assert first.context["people"] == [roster["judge"], roster["wisher"]], layout
            assert first.context["count_label"] == "4 people", layout
            second = host_client.get(url, {**layout, "page": "2"})
            assert second.context["people"] == [roster["bystander"], roster["scorer"]], layout
            beyond = host_client.get(url, {**layout, "page": "9"})  # a page that is gone: the last
            assert beyond.context["people"] == second.context["people"], layout

        # The filter searches every page, and the pager keeps it with the layout.
        found = host_client.get(url, {"role": "soccer.inspector"})
        assert found.context["people"] == [roster["scorer"]]
        params = {"league_type": ["soccer", "none"], "view": "grid"}
        html = host_client.get(url, params).content.decode()
        kept = "league_type=soccer&amp;league_type=none&amp;view=grid"
        assert f'href="?{kept}&amp;page=2&amp;from={roster["scorer"].pk}#people-list"' in html

        # The count and Print badges, on any page, take in all the filter leaves.
        last = host_client.get(url, {**params, "page": "2"})
        assert last.context["people"] == [roster["scorer"]]
        assert last.context["count_label"] == "3 of 4 people"
        badges = host_client.get(url, {**params, "page": "2", "badges": "1"})
        assert set(badges.context["people"]) == {
            roster["wisher"],
            roster["bystander"],
            roster["scorer"],
        }


def facet_next_skips_nobody_when_people_given_a_role_leave_the_filter(
    host_client, tournament, vocabulary, monkeypatch
):
    """Roles save as they are ticked, so people drop out of Without roles behind the open page."""
    people = [
        PersonFactory(tournament=tournament, league_type="onstage", last_name=f"Z{n}")
        for n in range(6)
    ]
    params = {"league_type": "onstage", "unassigned": "1"}
    with monkeypatch.context() as patch:
        patch.setattr("core.views.people.PAGE_SIZE", 2)
        opened = host_client.get(_url("people", tournament), params)
        assert opened.context["people"] == people[:2]
        next_link = re.search(r'href="([^"#]+)#people-list">Next', opened.content.decode())
        for person in people[:2]:
            RoleAssignmentFactory(person=person, role=vocabulary["maze"])
        next_url = _url("people", tournament) + unescape(next_link[1])
        followed = host_client.get(next_url, follow=True)
        assert followed.context["people"] == people[2:4]
        # The address keeps the page number alone: a reload or the return from Edit stays there,
        # also after the first person listed leaves the filter or moves to another discipline.
        address, _status = followed.redirect_chain[-1]
        assert address.endswith("page=1#people-list")
        RoleAssignmentFactory(person=people[2], role=vocabulary["maze"])
        assert host_client.get(address).context["people"] == people[3:5]


def _sport_url(sport, tournament):
    return reverse(f"{sport}:people", kwargs={"slug": tournament.slug})


def _committee_client(client, tournament, sport):
    user = UserFactory()
    give_permission(user, tournament, f"{sport}.committee")
    client.force_login(user)
    return client


def facet_a_sports_page_lists_and_counts_only_that_sports_volunteers(
    host_client, tournament, vocabulary
):
    judge = PersonFactory(tournament=tournament, league_type="rescue")
    RoleAssignmentFactory(person=judge, role=vocabulary["maze"])
    idle = PersonFactory(tournament=tournament, league_type="rescue")
    keeper = PersonFactory(tournament=tournament, league_type="soccer")
    RoleAssignmentFactory(person=keeper, role=vocabulary["timekeeper"])
    PersonFactory(tournament=tournament)

    response = host_client.get(_sport_url("rescue", tournament), {"league_type": "soccer"})

    assert set(response.context["people"]) == {judge, idle}, "the sport is not a filter"
    assert response.context["stats_totals"]["volunteers"] == 2
    assert response.context["stats_totals"]["without_role"] == 1
    counts = {
        (group["label"], role["name"]): role["volunteer_count"]
        for group in response.context["stats_groups"]
        if group["label"] == "RES · Rescue"
        for role in group["roles"]
    }
    assert counts == {("RES · Rescue", "Maze Judge"): 1}


def facet_the_soccer_page_lists_its_referees(host_client, tournament):
    by_name = referee_by_name(tournament, "Eddie", "Santos").person
    by_role = PersonFactory(tournament=tournament, league_type="rescue")
    give_role(by_role, referee_role(tournament))

    response = host_client.get(_sport_url("soccer", tournament))

    assert set(response.context["people"]) == {by_name, by_role}
    assert response.context["stats_totals"]["volunteers"] == 2


def facet_a_committee_save_stays_within_its_sport(client, tournament, vocabulary):
    ours = PersonFactory(
        tournament=tournament, league_type="rescue", staff_roles=["soccer.inspector"]
    )
    RoleAssignmentFactory(person=ours, role=vocabulary["timekeeper"])
    theirs = PersonFactory(tournament=tournament, league_type="soccer")
    _committee_client(client, tournament, "rescue").post(
        f"{_url('people_inline_assign', tournament)}?sport=rescue",
        {
            "row": [ours.pk, theirs.pk],
            f"row_type_{ours.pk}": "rescue",
            # The soccer roles left unticked do not count (a forged role is refused:
            # facet_grid_post_by_committee_for_committee_role_is_forbidden).
            f"row_roles_{ours.pk}": [vocabulary["maze"].pk],
            f"row_type_{theirs.pk}": "rescue",
        },
    )
    assert set(ours.assignments.filter(role__permission="").values_list("role", flat=True)) == {
        vocabulary["maze"].pk,
        vocabulary["timekeeper"].pk,
    }
    roles = held_keys(ours.tournament, ours.user)
    assert roles == {"soccer.inspector"}
    theirs.refresh_from_db()
    assert theirs.league_type == "soccer", "another sport's volunteer is out of reach"


def facet_a_committee_opens_the_person_page_but_sees_no_organizer_only_links(client, tournament):
    volunteer = PersonFactory(tournament=tournament, league_type="rescue", last_name="Lovelace")
    response = _committee_client(client, tournament, "rescue").get(_sport_url("rescue", tournament))
    html = response.content.decode()
    assert "Lovelace" in html
    assert _url("person_edit", tournament, pk=volunteer.pk) in html
    assert _url("person_delete", tournament, pk=volunteer.pk) not in html
    assert _url("people_import", tournament) not in html
    assert _url("person_create", tournament) in html, "a committee adds people of its sport"


def facet_a_save_from_a_sports_page_returns_to_it(host_client, tournament):
    volunteer = PersonFactory(tournament=tournament, league_type="rescue")
    url = f"{_url('people_inline_assign', tournament)}?sport=rescue"
    data = {"row": [volunteer.pk], f"row_type_{volunteer.pk}": "rescue", "query": "q=ada"}
    page = host_client.get(_sport_url("rescue", tournament)).content.decode()
    assert '<input type="hidden" name="page" value="tool">' in page

    response = host_client.post(url, {**data, "page": "tool"})
    assert response["Location"] == f"{_sport_url('rescue', tournament)}?q=ada"
    # From Everyone with ?sport=rescue, back to Everyone with it.
    response = host_client.post(url, data)
    assert response["Location"] == f"{_url('people', tournament)}?sport=rescue&q=ada"


def facet_the_statistics_cover_the_whole_tournament_whatever_the_filter(
    host_client, tournament, vocabulary
):
    desk = RoleFactory(tournament=tournament, league=None, name="Desk")
    busy = PersonFactory(tournament=tournament, league_type="rescue")
    RoleAssignmentFactory(person=busy, role=vocabulary["maze"])
    RoleAssignmentFactory(person=busy, role=desk)
    single = PersonFactory(tournament=tournament, league_type="soccer")
    RoleAssignmentFactory(person=single, role=vocabulary["maze"])
    PersonFactory(tournament=tournament, staff_roles=["rescue.judge"])
    PersonFactory(tournament=tournament)  # no role yet

    ctx = host_client.get(_url("people", tournament), {"league_type": "rescue"}).context

    assert list(ctx["people"]) == [busy]
    assert ctx["stats_totals"] == {
        "volunteers": 4,
        "assignments": 4,
        "without_role": 1,
        "several_roles": 1,
    }
    counts = {
        (group["label"], role["name"]): role["volunteer_count"]
        for group in ctx["stats_groups"]
        for role in group["roles"]
    }
    assert counts[("Rescue", "Rescue judge")] == 1, "built-in roles count too"
    assert [n for (group, name), n in counts.items() if name == "Soccer: Referee"] == [0]
    assert counts[("Soccer", "Soccer: Referee")] == 0, "the Referee role is a Soccer built-in"
    assert {
        key: n
        for key, n in counts.items()
        if key[0] not in ("Rescue", "OnStage", "Soccer") and key[1] != "Soccer: Referee"
    } == {
        ("RES · Rescue", "Maze Judge"): 2,
        ("SOC · Soccer", "Timekeeper"): 0,
        ("General Volunteers", "Desk"): 1,
    }


def facet_saving_an_edit_returns_to_the_page_that_linked_it(host_client, tournament):
    volunteer = PersonFactory(tournament=tournament, email="ada@example.org")
    back = f"{_url('people', tournament)}?league_type=rescue"
    response = host_client.post(
        f"{_url('person_edit', tournament, pk=volunteer.pk)}?next={quote(back)}",
        {"first_name": "Ada", "last_name": "Lovelace", "email": "ada@example.org", "notes": ""},
    )
    assert response.status_code == 302
    assert response["Location"] == back


def facet_create_writes_profile_preferences_and_assignments(host_client, tournament, vocabulary):
    response = host_client.post(
        _url("person_create", tournament),
        {
            "first_name": "Ada",
            "last_name": "Lovelace",
            "email": "ada@example.org",
            "gender": "female",
            "age": "31",
            "country": "GB",
            "english_proficiency": "native",
            "notes": "",
            "preferences": "Maze judge, else referee",
            "disciplines": ["rescue"],
            "past_tournaments": ["volunteer|2023|RoboCup Bordeaux"],
            "assigned_roles": [vocabulary["maze"].pk],
        },
    )
    assert response.status_code == 302
    volunteer = Person.objects.get(email="ada@example.org")
    assert (volunteer.gender, volunteer.age, volunteer.league_type) == ("female", 31, "rescue")
    assert volunteer.preferences == "Maze judge, else referee"
    assert [a.role for a in volunteer.assignments.all()] == [vocabulary["maze"]]
    assert volunteer.past_tournaments == [vocabulary["event"]]


HEADER = ",".join(COLUMN_ORDER)


def facet_the_list_links_edit_back_to_itself(host_client, tour, vocabulary):
    PersonFactory(tournament=tour, league_type="rescue")
    url = f"{_url('people', tour)}?league_type=rescue"
    body = host_client.get(url).content.decode()
    assert f"next={quote(url, safe='/')}" in body


def facet_a_committee_cannot_move_its_volunteer_to_another_sport(client, tour, vocabulary):
    volunteer = PersonFactory(tournament=tour, league_type="rescue", last_name="Lovelace")
    committee = _committee_client(client, tour, "rescue")
    for target in ("soccer", ""):
        response = committee.post(
            f"{_url('people_inline_assign', tour)}?sport=rescue",
            {"row": [volunteer.pk], f"row_type_{volunteer.pk}": target},
            headers={"x-requested-with": "fetch"},
        )
        assert response.status_code == 400
        assert "Only organizers can move" in response.json()["message"]
        volunteer.refresh_from_db()
        assert volunteer.league_type == "rescue"


def facet_a_committee_sees_the_league_select_read_only(client, host, tour, vocabulary):
    volunteer = PersonFactory(tournament=tour, league_type="rescue")
    name = f'name="row_type_{volunteer.pk}"'
    committee_html = _committee_client(client, tour, "rescue").get(_sport_url("rescue", tour))
    committee_html = committee_html.content.decode()
    # Read-only: the sport as text, no pick list; the hidden copy keeps the no-JS save working.
    assert not pick_rows(committee_html, f"row_type_{volunteer.pk}")
    hidden = f'<input type="hidden" {name} value="rescue">'
    assert hidden in committee_html
    host_client = Client()  # `client` is now logged in as the committee
    host_client.force_login(host)
    host_html = host_client.get(_sport_url("rescue", tour)).content.decode()
    assert picked(host_html, f"row_type_{volunteer.pk}") == "rescue"
    assert f'<input type="hidden" {name}' not in host_html


def facet_several_disciplines_and_roles_can_be_picked_in_the_filters(
    host_client, tournament, vocabulary, roster
):
    both = host_client.get(_url("people", tournament), {"league_type": ["soccer", "rescue"]})
    assert {roster["judge"], roster["wisher"]} <= set(both.context["people"])
    assert roster["bystander"] not in set(both.context["people"])
    assert both.context["filters"]["league_types"] == ["soccer", "rescue"]
    assert 'name="league_type"' in both.content.decode()
    roles = host_client.get(
        _url("people", tournament),
        {"role": [str(vocabulary["maze"].pk), "soccer.inspector"]},
    )
    assert {roster["judge"], roster["scorer"]} == set(roles.context["people"])


# -- permission roles on the grid (from the old staff roles page) ------------------------


def facet_a_committee_takes_a_judge_of_its_sport_but_not_another_committee(
    client, tournament, vocabulary
):
    judge = PersonFactory(tournament=tournament, league_type="rescue", staff_roles=["rescue.judge"])
    other = PersonFactory(
        tournament=tournament, league_type="rescue", staff_roles=["rescue.committee"]
    )
    _committee(client, tournament, "rescue")

    _grid_save(client, tournament, judge, [], shown=["rescue.judge"])
    # The committee column is not on its page; a forged "shown" takes nothing either.
    _grid_save(client, tournament, other, [], shown=["rescue.committee"])

    assert held_keys(tournament, judge.user) == set()
    assert held_keys(tournament, other.user) == {"rescue.committee"}


def facet_organizers_e_mail_fields_suggest_region_accounts_but_not_strangers(
    client, host_client, tournament
):
    from core.tests.factories import TournamentFactory

    sibling = TournamentFactory(region=tournament.region)
    colleague = UserFactory(email="colleague@example.org")
    give_permission(colleague, sibling, "soccer.inspector")
    stranger = UserFactory(email="stranger@example.org")
    other_region = "usa" if tournament.region != "usa" else "japan"
    give_permission(stranger, TournamentFactory(region=other_region), "soccer.inspector")

    page = host_client.get(_url("person_create", tournament))
    assert colleague in page.context["known_accounts"]
    assert stranger not in page.context["known_accounts"]
    assert 'list="known-accounts"' in page.content.decode()

    _committee(client, tournament, "soccer")
    page = client.get(_url("person_create", tournament))
    assert page.context["known_accounts"] == []
    assert "colleague@example.org" not in page.content.decode()


def test_the_everyone_page_filters_and_remembers_what_it_lists(
    host_client, tournament, roster, client, vocabulary, host, monkeypatch
):
    """One world, many facets, each rolled back (``run_facets``): the world is paid for once."""
    run_facets(
        locals(),
        facet_filter_is_saved_and_restored,
        facet_a_sports_page_keeps_its_own_saved_filter,
        facet_a_committee_opens_everyone_scoped_to_its_sport,
        facet_the_league_filter_finds_holders_of_its_roles_and_its_referees,
        facet_several_disciplines_and_roles_can_be_picked_in_the_filters,
        facet_list_filters_narrow_the_rows,
        facet_paging_bounds_the_rows_but_not_the_filter_the_count_or_the_badges,
        facet_next_skips_nobody_when_people_given_a_role_leave_the_filter,
    )


def test_the_people_pages_organizers_committees_and_sport_pages(
    host_client, tournament, host, vocabulary, mailoutbox, client, tour
):
    """One world, many facets, each rolled back (``run_facets``): the world is paid for once."""
    run_facets(
        locals(),
        facet_the_import_refuses_an_email_move_by_whoever_cannot_give_the_roles,
        facet_a_foreign_volunteer_pk_is_not_found,
        facet_everyone_lists_hosts_committee_volunteers_and_referees,
        facet_a_region_admin_appoints_the_organizers,
        facet_organizer_changes_refuse_committees_deactivated_accounts_and_bad_pks,
        facet_a_committee_cannot_add_a_person_over_an_existing_record,
        facet_a_committee_cannot_change_an_email_on_the_person_page,
        facet_a_member_of_two_committees_adds_to_the_sport_shown,
        facet_add_person_from_a_sports_page_returns_to_it,
        facet_a_sports_page_lists_and_counts_only_that_sports_volunteers,
        facet_the_soccer_page_lists_its_referees,
        facet_a_committee_save_stays_within_its_sport,
        facet_a_committee_opens_the_person_page_but_sees_no_organizer_only_links,
        facet_a_save_from_a_sports_page_returns_to_it,
        facet_the_statistics_cover_the_whole_tournament_whatever_the_filter,
        facet_saving_an_edit_returns_to_the_page_that_linked_it,
        facet_create_writes_profile_preferences_and_assignments,
        facet_the_list_links_edit_back_to_itself,
        facet_a_committee_cannot_move_its_volunteer_to_another_sport,
        facet_a_committee_sees_the_league_select_read_only,
        facet_a_committee_takes_a_judge_of_its_sport_but_not_another_committee,
        facet_organizers_e_mail_fields_suggest_region_accounts_but_not_strangers,
    )
