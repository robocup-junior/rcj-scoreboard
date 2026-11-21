import io
import re
from urllib.parse import quote

import pytest
from django.contrib.auth import get_user_model
from django.core import mail
from django.db import IntegrityError
from django.test import Client
from django.urls import reverse

from core.csv_import_volunteer import COLUMN_ORDER
from core.forms.volunteer import VolunteerForm
from core.models import Person, Role, RoleAssignment, TournamentMembership
from core.people import permission_role, referee_role
from core.roles import ROLES
from core.tests.factories import (
    LeagueFactory,
    PersonFactory,
    RegionAdminFactory,
    RoleAssignmentFactory,
    RoleFactory,
    UserFactory,
    VolunteerEventFactory,
    volunteer_csv,
)
from core.tests.volunteer_import_helpers import post_confirm
from tests.helpers import assert_access, give_permission, held_keys, permission_assignments

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _public_tournament(public_tournament):
    """Public on purpose: volunteer data must stay host-only even then."""


def _url(name, tour, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tour.slug, **kwargs})


def _upload(host_client, tournament, *rows):
    """Preview a file; the response carries the preview's context."""
    return host_client.post(_url("people_import", tournament), {"csv_file": volunteer_csv(*rows)})


def _confirm(host_client, tournament):
    return post_confirm(host_client, tournament, {"confirm_staff": "on"}, follow=True)


def test_a_foreign_volunteer_pk_is_not_found(host_client, tournament):
    foreign = PersonFactory()
    for name in ("person_edit", "person_delete"):
        assert host_client.get(_url(name, tournament, pk=foreign.pk)).status_code == 404


# -- the Everyone page ---------------------------------------------------------------


FETCH = {"X-Requested-With": "fetch"}


def _committee(client, tournament, sport="rescue"):
    chair = UserFactory()
    give_permission(chair, tournament, f"{sport}.committee")
    client.force_login(chair)
    return chair


def _organizer_role_holder(tournament, email, key):
    """An unlinked rescue person with ``email`` holding the role carrying ``key``, which a sport
    committee cannot give: whoever gets their account gets that role."""
    person = PersonFactory(tournament=tournament, email=email, league_type="rescue")
    RoleAssignment.objects.create(person=person, role=permission_role(tournament, key))
    return person


def test_everyone_lists_hosts_committee_volunteers_and_referees(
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


def test_grid_post_by_committee_for_committee_role_is_forbidden(client, tournament, vocabulary):
    person = PersonFactory(
        tournament=tournament, league_type="rescue", staff_roles=["rescue.judge"]
    )
    _committee(client, tournament, "rescue")
    base = _url("people_inline_assign", tournament)

    for url in (f"{base}?sport=rescue", base):
        for forged in ("rescue.committee", "soccer.scorekeeper"):
            response = client.post(
                url,
                {
                    "row": [person.pk],
                    f"row_type_{person.pk}": "rescue",
                    f"row_roles_{person.pk}": ["rescue.judge", forged],
                    f"shown_{person.pk}": ["rescue.judge"],
                },
                headers=FETCH,
            )
            assert response.status_code == 403, (url, forged)
            assert response.json()["ok"] is False
    assert held_keys(tournament, person.user) == {"rescue.judge"}
    # Nor can the committee give a role a permission it carries: the role pages are organizers'.
    custom = vocabulary["maze"]
    response = client.post(
        _url("role_edit", tournament, pk=custom.pk),
        {"name": custom.name, "position": 0, "league": custom.league_id, "sport": "rescue"},
    )
    assert response.status_code == 403


def test_add_person_by_email_with_roles(client, host_client, tournament, vocabulary, mailoutbox):
    response = host_client.post(
        _url("person_create", tournament),
        {
            "first_name": "Ada",
            "last_name": "Lovelace",
            "email": "Ada@Example.org",
            "assigned_roles": ["rescue.judge", "rescue.committee"],
            "link_account": "on",
        },
    )
    assert response.status_code == 302
    ada = Person.objects.get(tournament=tournament, email="ada@example.org")
    assert ada.status == Person.Status.APPROVED
    assert ada.user.email == "ada@example.org"
    assert held_keys(tournament, ada.user) == {"rescue.judge", "rescue.committee"}
    assert [m.to for m in mailoutbox] == [["ada@example.org"]]

    # A sport committee adds people too, with the roles it may give.
    chair = _committee(client, tournament, "rescue")
    form = client.get(_url("person_create", tournament)).context["form"]
    offered = {
        value for _group, choices in form.fields["assigned_roles"].choices for value, _ in choices
    }
    assert "rescue.judge" in offered and "rescue.committee" not in offered
    assert "soccer.scorekeeper" not in offered and "notes" not in form.fields
    response = client.post(
        _url("person_create", tournament),
        {
            "first_name": "Bea",
            "last_name": "Judge",
            "email": "bea@example.org",
            "assigned_roles": ["rescue.judge"],
            "link_account": "on",
        },
    )
    assert response.status_code == 302
    bea = Person.objects.get(tournament=tournament, email="bea@example.org")
    assert bea.discipline_list == ["rescue"], "added to the committee's own sport"
    assert permission_assignments(tournament, bea.user).get().granted_by == chair


@pytest.mark.parametrize("forged", ["rescue.committee", "soccer.scorekeeper"])
def test_a_committee_cannot_add_a_person_with_a_role_it_cannot_give(
    client, tournament, vocabulary, forged
):
    _committee(client, tournament, "rescue")
    response = client.post(
        _url("person_create", tournament),
        {
            "first_name": "Ghost",
            "last_name": "Writer",
            "email": "ghost@example.org",
            "assigned_roles": [forged],
            "link_account": "on",
        },
    )
    assert response.status_code == 400
    assert "assigned_roles" in response.context["form"].errors
    assert not Person.objects.filter(email="ghost@example.org").exists()
    assert not get_user_model().objects.filter(email="ghost@example.org").exists()


def test_filter_is_saved_and_restored(host_client, tournament, roster):
    first = host_client.get(_url("people", tournament), {"q": "ada"})
    assert list(first.context["people"]) == [roster["judge"]]
    assert first.context["count_label"] == "1 of 4 people"

    again = host_client.get(_url("people", tournament))
    assert again.context["state"].restored
    assert list(again.context["people"]) == [roster["judge"]]
    assert "Showing your saved filter" in again.content.decode()

    cleared = host_client.get(_url("people", tournament), {"clear": "1"})
    assert len(cleared.context["people"]) == 4
    assert cleared.context["count_label"] == "4 people"
    assert not host_client.get(_url("people", tournament)).context["state"].restored


def test_a_sports_page_keeps_its_own_saved_filter(host_client, tournament, roster):
    host_client.get(_url("people", tournament), {"q": "ada"})
    sport_page = host_client.get(_sport_url("soccer", tournament))
    assert not sport_page.context["state"].restored
    assert list(sport_page.context["people"]) == [roster["wisher"]]


def test_a_committee_opens_everyone_scoped_to_its_sport(client, tournament, roster):
    _committee(client, tournament, "rescue")
    response = client.get(_url("people", tournament))
    assert response.status_code == 200
    assert response.context["sport"] == "rescue"
    assert list(response.context["people"]) == [roster["judge"]]
    # Another sport's page stays shut, by URL or by ?sport=.
    assert client.get(_url("people", tournament), {"sport": "soccer"}).context["sport"] == "rescue"
    assert client.get(_sport_url("soccer", tournament)).status_code == 403


def test_the_league_filter_finds_holders_of_its_roles_and_its_referees(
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


def test_an_organizer_adds_and_removes_an_organizer(host_client, host, tournament, mailoutbox):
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
    own = TournamentMembership.objects.get(tournament=tournament, user=host)
    host_client.post(_url("people", tournament), {"action": "remove_organizer", "pk": own.pk})
    assert TournamentMembership.objects.filter(pk=own.pk).exists(), "never your own"


def test_organizer_changes_refuse_committees_deactivated_accounts_and_bad_pks(
    client, host_client, host, tournament
):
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


def test_a_committee_cannot_add_a_person_over_an_existing_record(client, tournament, vocabulary):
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


def test_a_committee_cannot_change_an_email_on_the_person_page(client, tournament, vocabulary):
    boss = _organizer_role_holder(tournament, "boss@example.org", "rescue.committee")
    chair = _committee(client, tournament, "rescue")
    data = {"first_name": boss.first_name, "last_name": boss.last_name, "email": "mine@example.org"}

    assert client.post(_url("person_edit", tournament, pk=boss.pk), data).status_code == 403
    boss.refresh_from_db()
    assert boss.email == "boss@example.org"
    # The form itself refuses it too, whoever reaches it (core.default_roles.may_move_account).
    form = VolunteerForm(data, instance=boss, tournament=tournament, actor=chair)
    assert not form.is_valid()
    assert "only an organizer" in str(form.errors["email"])


def test_a_committee_cannot_import_over_an_existing_email(client, tournament, vocabulary):
    boss = _organizer_role_holder(tournament, "boss@example.org", "rescue.committee")
    _committee(client, tournament, "rescue")
    row = {"first_name": boss.first_name, "last_name": boss.last_name, "email": "mine@example.org"}

    upload = client.post(_url("people_import", tournament), {"csv_file": volunteer_csv(row)})
    confirm = post_confirm(client, tournament, {"confirm_staff": "on"})

    assert upload.status_code == confirm.status_code == 403
    boss.refresh_from_db()
    assert boss.email == "boss@example.org"


def test_the_import_refuses_an_email_move_by_whoever_cannot_give_the_roles(tournament, host):
    """The confirm's own check (Ruling AA), whoever reaches it: the page itself is organizers'."""
    from django.core.exceptions import ValidationError
    from django.test import RequestFactory

    from core.views.people import PeopleImportConfirmView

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


def test_a_member_of_two_committees_adds_to_the_sport_shown(client, tournament, vocabulary):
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
            "assigned_roles": ["soccer.scorekeeper"],
            "link_account": "on",
        },
    )
    assert response.status_code == 302
    assert response["Location"] == f"{_url('people', tournament)}?sport=soccer"
    sam = Person.objects.get(tournament=tournament, email="sam@example.org")
    assert sam.discipline_list == ["soccer"]


def test_add_person_from_a_sports_page_returns_to_it(client, tournament, vocabulary):
    _committee(client, tournament, "rescue")
    page = client.get(_sport_url("rescue", tournament))
    create = page.context["create_url"]
    assert create.startswith(f"{_url('person_create', tournament)}?sport=rescue&next=")
    form = client.get(create).content.decode()
    assert f'name="next" value="{_sport_url("rescue", tournament)}"' in form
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


def test_the_import_never_creates_a_role_named_like_a_built_in(tournament, vocabulary):
    """A built-in renamed after the preview: the stashed custom role is refused, not made, in a
    league or not."""
    from django.core.exceptions import ValidationError

    from core.views.people import PeopleImportConfirmView

    keeper = permission_role(tournament, "soccer.scorekeeper")
    keeper.name = "Score desk"
    keeper.save(update_fields=["name"])
    view = PeopleImportConfirmView()
    view.kwargs = {"slug": tournament.slug}
    for league_pk in (None, vocabulary["soccer"].pk):
        spec = {"pk": None, "builtin": "", "league_pk": league_pk, "name": "score DESK"}
        with pytest.raises(ValidationError, match="built-in role"):
            view.ensure_roles([{"data": {"assigned_role_specs": [spec]}}])
    assert not Role.objects.filter(tournament=tournament, name__iexact="score desk", permission="")


def test_the_grid_mails_a_new_referee_role_once(host_client, tournament, mailoutbox):
    referee_role(tournament)
    person = PersonFactory(tournament=tournament, email="ada@example.org", league_type="soccer")
    data = {
        "row": [person.pk],
        f"row_type_{person.pk}": "soccer",
        f"row_roles_{person.pk}": ["soccer.scorekeeper"],
    }

    for _ in range(2):
        response = host_client.post(_url("people_inline_assign", tournament), data, headers=FETCH)
        assert response.json()["ok"]

    mails = [m for m in mailoutbox if m.to == ["ada@example.org"]]
    assert len(mails) == 1 and "Referee" in mails[0].subject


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
            tournament=tournament, last_name="Scorer", staff_roles=["soccer.scorekeeper"]
        ),
    }


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        pytest.param({}, ["judge", "wisher", "bystander", "scorer"], id="all, presorted"),
        pytest.param({"q": "ada"}, ["judge"], id="search name"),
        pytest.param({"q": "stopwatch"}, ["wisher"], id="search preferences"),
        pytest.param({"role": "maze"}, ["judge"], id="custom role"),
        pytest.param({"role": "soccer.scorekeeper"}, ["scorer"], id="built-in role"),
        pytest.param(
            {"unassigned": "1"}, ["wisher", "bystander"], id="no role: built-in counts as one"
        ),
        pytest.param({"league_type": "soccer"}, ["wisher"], id="league type"),
        pytest.param({"league_type": "none"}, ["bystander", "scorer"], id="league type not set"),
        pytest.param(
            {"role": "abc", "league_type": "?"},
            ["judge", "wisher", "bystander", "scorer"],
            id="garbage values filter nothing",
        ),
    ],
)
def test_list_filters_narrow_the_rows(
    host_client, tournament, vocabulary, roster, params, expected
):
    if params.get("role") in vocabulary:
        params = {**params, "role": vocabulary[params["role"]].pk}

    response = host_client.get(_url("people", tournament), params)

    assert response.status_code == 200
    assert list(response.context["people"]) == [roster[key] for key in expected]


def _sport_url(sport, tournament):
    return reverse(f"{sport}:people", kwargs={"slug": tournament.slug})


def _committee_client(client, tournament, sport):
    user = UserFactory()
    give_permission(user, tournament, f"{sport}.committee")
    client.force_login(user)
    return client


def test_a_sports_page_lists_and_counts_only_that_sports_volunteers(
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


def test_a_committee_save_stays_within_its_sport(client, tournament, vocabulary):
    ours = PersonFactory(
        tournament=tournament, league_type="rescue", staff_roles=["soccer.scorekeeper"]
    )
    RoleAssignmentFactory(person=ours, role=vocabulary["timekeeper"])
    theirs = PersonFactory(tournament=tournament, league_type="soccer")
    _committee_client(client, tournament, "rescue").post(
        f"{_url('people_inline_assign', tournament)}?sport=rescue",
        {
            "row": [ours.pk, theirs.pk],
            f"row_type_{ours.pk}": "rescue",
            # The soccer roles left unticked do not count (a forged role is refused:
            # test_grid_post_by_committee_for_committee_role_is_forbidden).
            f"row_roles_{ours.pk}": [vocabulary["maze"].pk],
            f"row_type_{theirs.pk}": "rescue",
        },
    )
    assert set(ours.assignments.filter(role__permission="").values_list("role", flat=True)) == {
        vocabulary["maze"].pk,
        vocabulary["timekeeper"].pk,
    }
    roles = held_keys(ours.tournament, ours.user)
    assert roles == {"soccer.scorekeeper"}
    theirs.refresh_from_db()
    assert theirs.league_type == "soccer", "another sport's volunteer is out of reach"


def test_a_committee_sees_names_but_no_organizer_only_links(client, tournament):
    volunteer = PersonFactory(tournament=tournament, league_type="rescue", last_name="Lovelace")
    response = _committee_client(client, tournament, "rescue").get(_sport_url("rescue", tournament))
    html = response.content.decode()
    assert "Lovelace" in html
    assert _url("person_edit", tournament, pk=volunteer.pk) not in html
    assert _url("people_import", tournament) not in html
    assert _url("person_create", tournament) in html, "a committee adds people of its sport"


def test_a_save_from_a_sports_page_returns_to_it(host_client, tournament):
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


def test_the_statistics_cover_the_whole_tournament_whatever_the_filter(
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
    assert counts[("Built-in roles", "Rescue judge")] == 1, "built-in roles count too"
    assert counts[("Built-in roles", "Soccer: Referee")] == 0
    assert {key: n for key, n in counts.items() if key[0] != "Built-in roles"} == {
        ("RES · Rescue", "Maze Judge"): 2,
        ("SOC · Soccer", "Timekeeper"): 0,
        ("General roles", "Desk"): 1,
    }


def test_the_grid_lays_out_filtered_rows_against_the_roles_that_matter(
    host_client, tournament, vocabulary
):
    general = RoleFactory(tournament=tournament, league=None, name="Registration")
    onstage = LeagueFactory(
        tournament=tournament, name="Dance", abbrev="OSD", order=3, league_type="onstage"
    )
    RoleFactory(tournament=tournament, league=onstage, name="Dance Judge")
    ada = PersonFactory(
        tournament=tournament, last_name="Ada", league_type="rescue", staff_roles=["rescue.judge"]
    )
    RoleAssignmentFactory(person=ada, role=general)
    RoleAssignmentFactory(person=ada, role=vocabulary["timekeeper"])
    PersonFactory(tournament=tournament, last_name="Fan", league_type="soccer")

    response = host_client.get(
        _url("people", tournament), {"view": "grid", "league_type": "rescue"}
    )

    assert list(response.context["people"]) == [ada], "the filters narrow the grid too"
    groups = response.context["grid_groups"]
    assert [g.label for g in groups] == [
        "Built-in roles",
        "General roles",
        "RES · Rescue",
        # Soccer stays because Ada holds a soccer role; OnStage is nobody's business here.
        "SOC · Soccer",
    ]
    assert len(groups[0].options) == len(ROLES), "every built-in role is a column"
    cells = {c["token"]: c["checked"] for c in response.context["people"][0].grid_cells}
    assert cells["rescue.judge"] is True
    assert cells["soccer.scorekeeper"] is False
    assert cells[str(general.pk)] is True
    assert cells[str(vocabulary["maze"].pk)] is False
    assert cells[str(vocabulary["timekeeper"].pk)] is True
    assert response.context["layout_queries"] == {
        "table": "league_type=rescue",
        "grid": "league_type=rescue&view=grid",
    }, "switching layout keeps the filters"


def test_the_inline_save_writes_only_the_posted_rows_with_their_roles_as_posted(
    host_client, tournament, vocabulary
):
    desk = RoleFactory(tournament=tournament, league=None, name="Desk")
    timekeeper = vocabulary["timekeeper"]
    changed = PersonFactory(tournament=tournament)
    cleared = PersonFactory(tournament=tournament, league_type="soccer")
    untouched = PersonFactory(tournament=tournament, league_type="soccer")
    for volunteer in (changed, cleared, untouched):
        RoleAssignmentFactory(person=volunteer, role=timekeeper)

    host_client.post(
        _url("people_inline_assign", tournament),
        {
            "row": [changed.pk, cleared.pk],
            f"row_type_{changed.pk}": "rescue",
            f"row_roles_{changed.pk}": [vocabulary["maze"].pk, desk.pk],
            # Back to "not set", and no role ticked: both really clear.
            f"row_type_{cleared.pk}": "",
        },
    )

    for volunteer in (changed, cleared, untouched):
        volunteer.refresh_from_db()
    assert changed.league_type == "rescue"
    assert {a.role for a in changed.assignments.all()} == {vocabulary["maze"], desk}
    assert cleared.league_type == ""
    assert cleared.assignments.count() == 0
    assert untouched.league_type == "soccer"
    assert untouched.assignments.count() == 1


@pytest.mark.parametrize("bad", ["league type", "row"])
def test_autosave_refuses_a_row_it_cannot_save(host_client, tournament, bad):
    volunteer = PersonFactory(tournament=tournament, league_type="soccer")
    posted = (
        {"row": [volunteer.pk], f"row_type_{volunteer.pk}": "curling"}
        if bad == "league type"
        else {"row": ["999999"]}
    )

    response = host_client.post(
        _url("people_inline_assign", tournament), posted, headers={"x-requested-with": "fetch"}
    )

    assert response.status_code == 400
    assert response.json()["ok"] is False
    volunteer.refresh_from_db()
    assert volunteer.league_type == "soccer"


def test_inline_save_ignores_foreign_rows_and_roles(host_client, tournament, vocabulary):
    foreign = PersonFactory()
    foreign_role = RoleFactory()
    volunteer = PersonFactory(tournament=tournament)

    host_client.post(
        _url("people_inline_assign", tournament),
        {
            "row": [volunteer.pk, foreign.pk],
            f"row_roles_{volunteer.pk}": [foreign_role.pk],
            f"row_roles_{foreign.pk}": [vocabulary["maze"].pk],
        },
    )
    assert volunteer.assignments.count() == 0
    assert foreign.assignments.count() == 0


def test_the_list_posts_back_the_staff_roles_each_row_shows(host_client, tournament):
    judge = PersonFactory(tournament=tournament, staff_roles=["rescue.judge"])

    for params in ({}, {"view": "grid"}):
        body = host_client.get(_url("people", tournament), params).content.decode()
        assert f'name="shown_{judge.pk}" value="rescue.judge"' in body


def test_the_layout_switch_sits_in_the_filter_bar_and_swaps_only_the_list(host_client, tournament):
    PersonFactory(tournament=tournament, last_name="Ada", league_type="rescue")
    path = _url("people", tournament)
    swapped = {"HTTP_X_REQUESTED_WITH": "tab-swap"}  # what tab_swap.js sends

    # Without a query first: the filtered request below becomes the saved filter.
    table = host_client.get(path, **swapped).content.decode()
    table_part = table.split('data-swap-part="people-list"', 1)[1]
    assert f'href="{path}"' in table_part and "data-volunteer-grid" not in table_part
    assert 'data-view-swap aria-current="page">Table</a>' in " ".join(table_part.split())

    body = host_client.get(path, {"view": "grid", "league_type": "rescue"}, **swapped)
    head, part = body.content.decode().split('data-swap-part="people-list"', 1)
    assert "data-view-swap" not in head, "the switch is not at the page top"
    bar = part.split('<span class="fbar-actions">', 1)[1].split("</form>", 1)[0]
    assert f'href="{path}?league_type=rescue"' in bar
    assert f'href="{path}?league_type=rescue&amp;view=grid"' in bar
    assert 'data-view-swap aria-current="page">Grid</a>' in " ".join(bar.split())
    assert "data-volunteer-grid" in part, "the URL's view=grid renders the grid in the part"
    assert 'name="view" value="grid"' in part, "a filter change keeps the layout"


def test_the_create_form_suggests_the_next_free_id_but_the_edit_form_keeps_the_stored_one(
    host_client, tournament
):
    PersonFactory(tournament=tournament, external_id="7")
    PersonFactory(tournament=tournament, external_id="not-a-number")
    stored = PersonFactory(tournament=tournament, external_id="3")

    create = host_client.get(_url("person_create", tournament)).context["form"]
    assert create.fields["external_id"].initial == "8"

    edit = host_client.get(_url("person_edit", tournament, pk=stored.pk)).context["form"]
    assert not edit.fields["external_id"].initial, "no suggestion overrides a stored id"
    assert edit.initial["external_id"] == "3"


def test_saving_an_edit_returns_to_the_page_that_linked_it(host_client, tournament):
    volunteer = PersonFactory(tournament=tournament, email="ada@example.org")
    back = f"{_url('people', tournament)}?league_type=rescue"
    response = host_client.post(
        f"{_url('person_edit', tournament, pk=volunteer.pk)}?next={quote(back)}",
        {"first_name": "Ada", "last_name": "Lovelace", "email": "ada@example.org", "notes": ""},
    )
    assert response.status_code == 302
    assert response["Location"] == back


def test_create_writes_profile_preferences_and_assignments(host_client, tournament, vocabulary):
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
            "experience": [vocabulary["event"].pk],
            "assigned_roles": [vocabulary["maze"].pk],
        },
    )
    assert response.status_code == 302
    volunteer = Person.objects.get(email="ada@example.org")
    assert (volunteer.gender, volunteer.age, volunteer.league_type) == ("female", 31, "rescue")
    assert volunteer.preferences == "Maze judge, else referee"
    assert [a.role for a in volunteer.assignments.all()] == [vocabulary["maze"]]
    assert list(volunteer.experience.all()) == [vocabulary["event"]]


def test_deleting_a_custom_role_drops_its_assignments(host_client, tournament, vocabulary):
    volunteer = PersonFactory(tournament=tournament)
    RoleAssignmentFactory(person=volunteer, role=vocabulary["maze"])

    response = host_client.post(_url("role_delete", tournament, pk=vocabulary["maze"].pk))

    assert response.status_code == 302
    assert not Role.objects.filter(pk=vocabulary["maze"].pk).exists()
    assert volunteer.assignments.count() == 0


@pytest.mark.parametrize(
    ("rows", "header"),
    [
        pytest.param(
            [{"first_name": "Bad", "last_name": "Row", "country": "XX"}], None, id="row errors"
        ),
        pytest.param([], "nonsense", id="whole-file errors"),
    ],
)
def test_a_failing_upload_discards_the_stash_of_the_earlier_clean_one(
    host_client, tournament, rows, header
):
    _upload(host_client, tournament, {"first_name": "Ada", "last_name": "Lovelace"})
    host_client.post(
        _url("people_import", tournament), {"csv_file": volunteer_csv(*rows, header=header)}
    )

    _confirm(host_client, tournament)

    assert Person.objects.count() == 0


def test_import_creates_and_updates_in_one_pass(host_client, tournament, vocabulary):
    existing = PersonFactory(
        tournament=tournament,
        first_name="Ada",
        last_name="Lovelace",
        email="ada@example.org",
        english_proficiency="fluent",
        country="GB",
        preferences="Keep me",
    )

    preview = _upload(
        host_client,
        tournament,
        {
            "first_name": "Grace",
            "last_name": "Hopper",
            "email": "grace@example.org",
            "country": "US",
            "english_proficiency": "native",
            "experience": "RoboCup Bordeaux (2023)",
            "preferences": "Anything outdoors",
            "assigned_roles": "Rescue · Maze Judge",
        },
        {
            "first_name": "Ada",
            "last_name": "L",
            "email": "ada@example.org",
            "english_proficiency": "basic",
        },
    )
    assert preview.context["summary"] == {
        "create": 1,
        "update": 1,
        "error": 0,
        "new_roles": 0,
        "staff_grants": 0,
        "new_accounts": 0,
        "emails": 0,
    }
    _confirm(host_client, tournament)

    grace = Person.objects.get(email="grace@example.org")
    assert grace.preferences == "Anything outdoors"
    assert [a.role for a in grace.assignments.all()] == [vocabulary["maze"]]
    assert list(grace.experience.all()) == [vocabulary["event"]]

    existing.refresh_from_db()
    assert existing.english_proficiency == "basic", "a filled cell updates"
    assert existing.last_name == "L"
    assert existing.country.code == "GB", "a blank cell leaves the stored value alone"
    assert existing.preferences == "Keep me", "a blank preferences cell leaves it alone"


def test_a_re_import_never_touches_the_assignments_made_here(host_client, tournament, vocabulary):
    """Who works where is decided in the scoreboard; the registration export must not undo it."""
    existing = PersonFactory(
        tournament=tournament, external_id="42", email="ada@example.org", league_type="soccer"
    )
    RoleAssignmentFactory(person=existing, role=vocabulary["timekeeper"])

    _upload(
        host_client,
        tournament,
        {
            "id": "42",
            "first_name": "Ada",
            "last_name": "Lovelace",
            "email": "ada@example.org",
            "assigned_roles": "Rescue · Maze Judge",
        },
    )
    _confirm(host_client, tournament)

    existing.refresh_from_db()
    assert existing.last_name == "Lovelace", "profile cells still update"
    assert existing.league_type == "soccer"
    assert [a.role for a in existing.assignments.all()] == [vocabulary["timekeeper"]]


def test_import_creates_the_roles_the_file_names_once(host_client, tournament, vocabulary):
    preview = _upload(
        host_client,
        tournament,
        {
            "first_name": "Grace",
            "last_name": "Hopper",
            "email": "grace@example.org",
            "assigned_roles": "Rescue · Ramp Judge;Runner",
        },
    )
    assert preview.context["summary"]["new_roles"] == 2
    _confirm(host_client, tournament)

    ramp = Role.objects.get(tournament=tournament, name="Ramp Judge")
    runner = Role.objects.get(tournament=tournament, name="Runner")
    assert ramp.league == vocabulary["rescue"]
    assert runner.league is None, "an unqualified role becomes a general role"
    grace = Person.objects.get(email="grace@example.org")
    assert {a.role for a in grace.assignments.all()} == {ramp, runner}

    # The role exists by now: the next file uses it instead of creating another.
    _upload(
        host_client,
        tournament,
        {
            "first_name": "Alan",
            "last_name": "Turing",
            "email": "alan@example.org",
            "assigned_roles": "Runner",
        },
    )
    _confirm(host_client, tournament)
    assert Role.objects.filter(tournament=tournament, name="Runner").count() == 1


def test_confirming_twice_imports_once(host_client, tournament):
    _upload(
        host_client,
        tournament,
        {"first_name": "Grace", "last_name": "Hopper", "email": "grace@example.org"},
    )
    _confirm(host_client, tournament)
    _confirm(host_client, tournament)
    assert Person.objects.count() == 1


def test_import_rolls_back_everything_when_a_row_dies(host_client, tournament, monkeypatch):
    """A row that fails at write time must not leave half an import behind."""
    _upload(
        host_client,
        tournament,
        {"first_name": "Grace", "last_name": "Hopper", "email": "grace@example.org"},
        {"first_name": "Alan", "last_name": "Turing", "email": "alan@example.org"},
    )

    from core.views import people as people_views

    original = people_views.PeopleImportConfirmView.apply_row

    def explode(self, row):
        if row["data"]["email"] == "alan@example.org":
            raise Person.DoesNotExist
        return original(self, row)

    monkeypatch.setattr(people_views.PeopleImportConfirmView, "apply_row", explode)
    _confirm(host_client, tournament)

    assert Person.objects.count() == 0


def test_sidebar_shows_people_only_to_managers(client_for, tournament):
    people = f'href="{_url("people", tournament)}"'
    host_page = client_for("host").get(_url("dashboard", tournament))
    assert people in host_page.content.decode()
    scorer_page = client_for("scorer").get(_url("dashboard", tournament))
    assert people not in scorer_page.content.decode()


HEADER = ",".join(COLUMN_ORDER)


def _csv_upload(*rows: dict):
    columns = HEADER.split(",")
    lines = [HEADER]
    for row in rows:
        lines.append(",".join(f'"{row.get(column, "")}"' for column in columns))
    upload = io.BytesIO(("\n".join(lines) + "\n").encode("utf-8"))
    upload.name = "volunteers.csv"
    return upload


@pytest.fixture
def tour(public_tournament):
    """Public on purpose: volunteer data must stay host-only even then.

    No default roles (#413): these tests are about the file's own roles, and a default
    would add staff grants and the staff confirmation to every import.
    """
    public_tournament.default_roles.clear()
    return public_tournament


@pytest.fixture
def vocabulary(tour):
    rescue = LeagueFactory(
        tournament=tour, name="Rescue", abbrev="RES", order=1, league_type="rescue"
    )
    soccer = LeagueFactory(tournament=tour, name="Soccer", abbrev="SOC", order=2)
    return {
        "rescue": rescue,
        "soccer": soccer,
        "maze": RoleFactory(tournament=tour, league=rescue, name="Maze Judge"),
        "timekeeper": RoleFactory(tournament=tour, league=soccer, name="Timekeeper"),
        "event": VolunteerEventFactory(tournament=tour, name="RoboCup Bordeaux", year=2023),
    }


@pytest.fixture
def volunteer(tour):
    return PersonFactory(tournament=tour, first_name="Ada", last_name="Lovelace")


def _listed(host_client, tour, **params):
    response = host_client.get(_url("people", tour), params)
    assert response.status_code == 200
    return list(response.context["people"])


def test_the_role_filter_and_no_role_filter_see_built_in_roles(host_client, tour, vocabulary):
    scorer = PersonFactory(tournament=tour, last_name="Scorer", user=UserFactory())
    give_permission(scorer.user, tour, "soccer.scorekeeper")
    nobody = PersonFactory(tournament=tour, last_name="Nobody")

    def listed(**params):
        return set(_listed(host_client, tour, **params))

    assert listed(role="soccer.scorekeeper") == {scorer}
    assert listed(role="rescue.judge") == set()
    assert listed(unassigned="1") == {nobody}, "holding a built-in role counts as having a role"


def test_the_league_type_filter_reads_the_hosts_pick(host_client, tour, vocabulary):
    soccer = PersonFactory(tournament=tour, last_name="Soccerly", league_type="soccer")
    rescue = PersonFactory(tournament=tour, last_name="Rescuely", league_type="rescue")
    unset = PersonFactory(tournament=tour, last_name="Unset")

    def listed(**params):
        return set(_listed(host_client, tour, **params))

    assert listed(league_type="soccer") == {soccer}
    assert listed(league_type="rescue") == {rescue}
    assert listed(league_type="none") == {unset}
    assert listed(league_type="nonsense") == {soccer, rescue, unset}


def test_a_sports_page_lists_only_that_sports_volunteers(host_client, tour, vocabulary):
    soccer = PersonFactory(tournament=tour, last_name="Soccerly", league_type="soccer")
    rescue = PersonFactory(tournament=tour, last_name="Rescuely", league_type="rescue")
    PersonFactory(tournament=tour, last_name="Unset")

    def listed(sport, **params):
        return set(host_client.get(_sport_url(sport, tour), params).context["people"])

    assert listed("rescue") == {rescue}
    assert listed("soccer") == {soccer}
    assert listed("rescue", league_type="soccer") == {rescue}, "the sport is not a filter"


def test_a_sports_page_counts_only_that_sport(host_client, tour, vocabulary):
    judge = PersonFactory(tournament=tour, league_type="rescue")
    RoleAssignmentFactory(person=judge, role=vocabulary["maze"])
    PersonFactory(tournament=tour, league_type="rescue")
    keeper = PersonFactory(tournament=tour, league_type="soccer")
    RoleAssignmentFactory(person=keeper, role=vocabulary["timekeeper"])

    ctx = host_client.get(_sport_url("rescue", tour)).context
    assert ctx["stats_totals"]["volunteers"] == 2
    assert ctx["stats_totals"]["without_role"] == 1
    # The Referee role has no league but is a soccer role, so the rescue page leaves it out.
    assert _role_counts(ctx["stats_groups"]) == {("RES · Rescue", "Maze Judge"): 1}


@pytest.mark.parametrize("sport", ["rescue", "soccer"])
def test_sport_pages_are_for_hosts_and_that_sports_committee(client_for, client, tour, sport):
    assert_access(
        client_for, _sport_url(sport, tour), anon="login", viewer=403, scorer=403, host=200
    )
    other = "soccer" if sport == "rescue" else "rescue"
    _committee_client(client, tour, sport)
    assert client.get(_sport_url(sport, tour)).status_code == 200
    assert client.get(_sport_url(other, tour)).status_code == 403
    assert client.get(_url("people", tour)).context["sport"] == sport, "Everyone, of its sport"


def test_a_committee_save_keeps_the_other_sports_roles(client, tour, vocabulary):
    volunteer = PersonFactory(tournament=tour, league_type="rescue", user=UserFactory())
    RoleAssignmentFactory(person=volunteer, role=vocabulary["timekeeper"])
    give_permission(volunteer.user, tour, "soccer.scorekeeper")
    _committee_client(client, tour, "rescue").post(
        f"{_url('people_inline_assign', tour)}?sport=rescue",
        {
            "row": [volunteer.pk],
            f"row_type_{volunteer.pk}": "rescue",
            # The soccer roles left unticked do not count.
            f"row_roles_{volunteer.pk}": [vocabulary["maze"].pk],
        },
    )
    assert set(
        volunteer.assignments.filter(role__permission="").values_list("role", flat=True)
    ) == {
        vocabulary["maze"].pk,
        vocabulary["timekeeper"].pk,
    }
    roles = held_keys(volunteer.tournament, volunteer.user)
    assert roles == {"soccer.scorekeeper"}


def test_a_committee_cannot_save_another_sports_volunteer(client, tour, vocabulary):
    volunteer = PersonFactory(tournament=tour, league_type="soccer")
    response = _committee_client(client, tour, "rescue").post(
        f"{_url('people_inline_assign', tour)}?sport=rescue",
        {"row": [volunteer.pk], f"row_type_{volunteer.pk}": "rescue"},
    )
    assert response.status_code == 302
    volunteer.refresh_from_db()
    assert volunteer.league_type == "soccer"


def test_the_list_shows_preferences_and_every_held_role(host_client, tour, vocabulary):
    volunteer = PersonFactory(
        tournament=tour, preferences="Maze judge, else referee", user=UserFactory()
    )
    RoleAssignmentFactory(person=volunteer, role=vocabulary["maze"])
    give_permission(volunteer.user, tour, "rescue.judge")

    body = host_client.get(_url("people", tour)).content.decode()
    assert "Maze judge, else referee" in body
    assert "Rescue judge, RES Maze Judge" in body, "built-in roles first, then custom ones"


def test_the_list_is_presorted_by_league_type(host_client, tour, vocabulary):
    unsorted = PersonFactory(tournament=tour, first_name="X", last_name="Zulu")
    soccer = PersonFactory(tournament=tour, first_name="X", last_name="Alpha", league_type="soccer")
    rescue = PersonFactory(tournament=tour, first_name="X", last_name="Bravo", league_type="rescue")
    rescue_too = PersonFactory(
        tournament=tour, first_name="X", last_name="Charlie", league_type="rescue"
    )

    assert _listed(host_client, tour) == [rescue, rescue_too, soccer, unsorted], (
        "rescue before soccer, both before the volunteers with no league set"
    )


def test_each_row_offers_not_set_and_the_picked_type(host_client, tour, vocabulary):
    PersonFactory(tournament=tour)
    PersonFactory(tournament=tour, league_type="onstage")

    body = host_client.get(_url("people", tour)).content.decode()
    assert '<option value="">— not set —</option>' in body
    assert '<option value="onstage" selected>OnStage</option>' in body


def test_the_statistics_count_assignments_and_volunteers(host_client, tour, vocabulary):
    desk = RoleFactory(tournament=tour, league=None, name="Desk")
    busy = PersonFactory(tournament=tour)
    RoleAssignmentFactory(person=busy, role=vocabulary["maze"])
    RoleAssignmentFactory(person=busy, role=desk)
    single = PersonFactory(tournament=tour)
    RoleAssignmentFactory(person=single, role=vocabulary["maze"])
    PersonFactory(tournament=tour)  # no role yet

    ctx = host_client.get(_url("people", tour)).context
    assert ctx["stats_totals"] == {
        "volunteers": 3,
        "assignments": 3,
        "without_role": 1,
        "several_roles": 1,
    }
    assert _role_counts(ctx["stats_groups"]) == {
        ("RES · Rescue", "Maze Judge"): 2,
        ("SOC · Soccer", "Timekeeper"): 0,
        ("General roles", "Desk"): 1,
    }


def test_the_statistics_count_built_in_roles_too(host_client, tour, vocabulary):
    judge = PersonFactory(tournament=tour, user=UserFactory())
    give_permission(judge.user, tour, "rescue.judge")
    RoleAssignmentFactory(person=judge, role=vocabulary["maze"])
    scorer = PersonFactory(tournament=tour, user=UserFactory())
    give_permission(scorer.user, tour, "soccer.scorekeeper")
    PersonFactory(tournament=tour)

    ctx = host_client.get(_url("people", tour)).context
    assert ctx["stats_totals"] == {
        "volunteers": 3,
        "assignments": 3,
        "without_role": 1,
        "several_roles": 1,
    }
    builtin = next(g for g in ctx["stats_groups"] if g["label"] == "Built-in roles")
    counts = {role["name"]: role["volunteer_count"] for role in builtin["roles"]}
    # Built-in roles go by the name they have here (core.people.role_names).
    assert counts["Rescue judge"] == 1
    assert counts["Soccer: Referee"] == 1
    assert counts["Rescue: Robot inspector"] == counts["Soccer: Robot inspector"] == 0


def _role_counts(groups) -> dict:
    """Role counts for the custom roles; the built-in roles group is not what these tests pin."""
    return {
        (group["label"], role["name"]): role["volunteer_count"]
        for group in groups
        if group["label"] != "Built-in roles"
        for role in group["roles"]
    }


def test_the_statistics_ignore_the_filters(host_client, tour, vocabulary):
    """Filtering to one league must not hide how much of the rest is still unstaffed."""
    rescue = PersonFactory(tournament=tour, league_type="rescue")
    RoleAssignmentFactory(person=rescue, role=vocabulary["maze"])
    soccer = PersonFactory(tournament=tour, league_type="soccer")
    RoleAssignmentFactory(person=soccer, role=vocabulary["timekeeper"])

    ctx = host_client.get(_url("people", tour), {"league_type": "rescue"}).context
    assert list(ctx["people"]) == [rescue]
    assert ctx["stats_totals"]["volunteers"] == 2
    assert _role_counts(ctx["stats_groups"]) == {
        ("RES · Rescue", "Maze Judge"): 1,
        ("SOC · Soccer", "Timekeeper"): 1,
    }


@pytest.mark.parametrize(
    ("stored", "posted", "expected"),
    [
        ([], ["maze"], 1),  # adding a role
        (["maze"], [], 0),  # removing the last one
    ],
)
def test_a_role_only_autosave_hands_back_refreshed_statistics(
    host_client, tour, vocabulary, stored, posted, expected
):
    volunteer = PersonFactory(tournament=tour)
    for name in stored:
        RoleAssignmentFactory(person=volunteer, role=vocabulary[name])

    response = host_client.post(
        _url("people_inline_assign", tour),
        {
            "row": [volunteer.pk],
            f"row_roles_{volunteer.pk}": [vocabulary[name].pk for name in posted],
        },
        headers={"x-requested-with": "fetch"},
    )
    stats = response.json()["stats"]
    maze_row = stats[stats.index("Maze Judge") :].split("</tr>")[0]
    assert f">{expected}<" in maze_row
    assert f"No role <strong>{1 - expected}</strong>" in stats


def test_inline_save_writes_the_league_type_and_roles(host_client, tour, vocabulary):
    volunteer = PersonFactory(tournament=tour)
    RoleAssignmentFactory(person=volunteer, role=vocabulary["timekeeper"])
    desk = RoleFactory(tournament=tour, league=None, name="Desk")

    host_client.post(
        _url("people_inline_assign", tour),
        {
            "row": [volunteer.pk],
            f"row_type_{volunteer.pk}": "rescue",
            # A general role goes with any league type.
            f"row_roles_{volunteer.pk}": [vocabulary["maze"].pk, desk.pk],
        },
    )
    volunteer.refresh_from_db()
    assert volunteer.league_type == "rescue"
    assert {a.role for a in volunteer.assignments.all()} == {vocabulary["maze"], desk}, (
        "the posted roles are authoritative: an unticked role is removed"
    )


def test_inline_save_back_to_not_set_clears_the_league_type(host_client, tour, vocabulary):
    volunteer = PersonFactory(tournament=tour, league_type="soccer")
    RoleAssignmentFactory(person=volunteer, role=vocabulary["timekeeper"])

    host_client.post(
        _url("people_inline_assign", tour),
        {"row": [volunteer.pk], f"row_type_{volunteer.pk}": ""},
    )
    volunteer.refresh_from_db()
    assert volunteer.league_type == ""
    assert volunteer.assignments.count() == 0


def test_inline_save_refuses_an_unknown_league_type(host_client, tour, vocabulary):
    volunteer = PersonFactory(
        tournament=tour, first_name="Ada", last_name="Lovelace", league_type="soccer"
    )
    response = host_client.post(
        _url("people_inline_assign", tour),
        {"row": [volunteer.pk], f"row_type_{volunteer.pk}": "curling"},
        headers={"x-requested-with": "fetch"},
    )
    assert response.status_code == 400
    assert (
        response.json()["message"]
        == "Unknown choice of Soccer, Rescue or OnStage for Ada Lovelace."
    )
    volunteer.refresh_from_db()
    assert volunteer.league_type == "soccer"


def test_autosave_reports_an_unknown_row_as_an_error(host_client, tour):
    response = host_client.post(
        _url("people_inline_assign", tour),
        {"row": ["999999"]},
        headers={"x-requested-with": "fetch"},
    )
    assert response.status_code == 400
    payload = response.json()
    assert (payload["ok"], payload["message"]) == (False, "Nothing to save.")


def test_inline_save_answers_a_database_conflict_as_json(host_client, tour, monkeypatch):
    volunteer = PersonFactory(tournament=tour)

    def collide(*args, **kwargs):
        raise IntegrityError("duplicate")

    monkeypatch.setattr("core.views.people.assign_roles", collide)
    response = host_client.post(
        _url("people_inline_assign", tour),
        {"row": [volunteer.pk]},
        headers={"x-requested-with": "fetch"},
    )
    assert response.status_code == 400
    assert response.json()["ok"] is False


def test_a_new_volunteer_form_suggests_the_next_free_id(host_client, tour):
    PersonFactory(tournament=tour, external_id="7")
    PersonFactory(tournament=tour, external_id="not-a-number")
    form = host_client.get(_url("person_create", tour)).context["form"]
    assert form.fields["external_id"].initial == "8"


def test_the_edit_form_keeps_the_stored_id(host_client, tour):
    volunteer = PersonFactory(tournament=tour, external_id="3")
    form = host_client.get(_url("person_edit", tour, pk=volunteer.pk)).context["form"]
    assert not form.fields["external_id"].initial, "no suggestion overrides a stored id"
    assert form.initial["external_id"] == "3"


def test_inline_save_leaves_rows_that_were_not_shown(host_client, tour, vocabulary):
    shown = PersonFactory(tournament=tour)
    hidden = PersonFactory(tournament=tour, league_type="soccer")
    RoleAssignmentFactory(person=hidden, role=vocabulary["timekeeper"])

    host_client.post(
        _url("people_inline_assign", tour),
        {"row": [shown.pk], f"row_type_{shown.pk}": "rescue"},
    )
    hidden.refresh_from_db()
    assert hidden.league_type == "soccer"
    assert hidden.assignments.count() == 1


def test_the_list_links_edit_back_to_itself(host_client, tour, vocabulary):
    PersonFactory(tournament=tour, league_type="rescue")
    url = f"{_url('people', tour)}?league_type=rescue"
    body = host_client.get(url).content.decode()
    assert f"next={quote(url, safe='/')}" in body


def test_garbage_filter_values_do_not_break_the_page(host_client, tour):
    response = host_client.get(_url("people", tour), {"role": "abc", "league_type": "?"})
    assert response.status_code == 200
    assert response.context["filters"]["role"] == ""


def test_creating_a_role_across_leagues_returns_to_setup(host_client, tour, vocabulary):
    response = host_client.post(
        _url("role_create", tour),
        {
            "name": "Judge",
            "position": 1,
            "leagues": [vocabulary["rescue"].pk, vocabulary["soccer"].pk],
        },
        follow=True,
    )
    assert response.redirect_chain[-1][0] == _url("roles", tour)
    assert "Created RES Judge, SOC Judge." in str(next(iter(response.context["messages"])))
    assert set(
        Role.objects.filter(tournament=tour, name="Judge").values_list("league__abbrev", flat=True)
    ) == {"RES", "SOC"}


def _bad_header_upload():
    upload = io.BytesIO(b"nonsense\nvalue\n")
    upload.name = "volunteers.csv"
    return upload


def test_import_creates_the_roles_the_file_names(host_client, tour, vocabulary):
    upload = _csv_upload(
        {
            "first_name": "Grace",
            "last_name": "Hopper",
            "email": "grace@example.org",
            "assigned_roles": "Rescue · Ramp Judge;Runner",
        }
    )
    preview = host_client.post(_url("people_import", tour), {"csv_file": upload})
    assert preview.context["summary"]["new_roles"] == 2
    assert b"will be created" in preview.content

    response = post_confirm(host_client, tour, follow=True)
    assert "2 new role(s) created" in str(next(iter(response.context["messages"])))

    ramp = Role.objects.get(tournament=tour, name="Ramp Judge")
    runner = Role.objects.get(tournament=tour, name="Runner")
    assert ramp.league == vocabulary["rescue"]
    assert runner.league is None, "an unqualified role becomes a general role"

    grace = Person.objects.get(email="grace@example.org")
    assert {a.role for a in grace.assignments.all()} == {ramp, runner}


def test_reimporting_the_same_new_role_does_not_duplicate_it(host_client, tour, vocabulary):
    for email in ("a@example.org", "b@example.org"):
        upload = _csv_upload(
            {"first_name": "A", "last_name": email[0], "email": email, "assigned_roles": "Runner"}
        )
        host_client.post(_url("people_import", tour), {"csv_file": upload})
        post_confirm(host_client, tour)
    assert Role.objects.filter(tournament=tour, name="Runner").count() == 1


def test_the_csv_template_downloads_as_a_file(host_client, tour, vocabulary):
    response = host_client.get(_url("people_import_template", tour))
    assert response.status_code == 200
    assert response["Content-Type"] == "text/csv"
    assert "volunteers-template.csv" in response["Content-Disposition"]
    body = response.content.decode("utf-8")
    assert body.splitlines()[0] == HEADER
    assert "Rescue" in body, "the example row uses this tournament's own leagues"


def test_a_committee_cannot_move_its_volunteer_to_another_sport(client, tour, vocabulary):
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


def test_a_committee_sees_the_league_select_read_only(client, host, tour, vocabulary):
    volunteer = PersonFactory(tournament=tour, league_type="rescue")
    name = f'name="row_type_{volunteer.pk}"'
    committee_html = _committee_client(client, tour, "rescue").get(_sport_url("rescue", tour))
    committee_html = committee_html.content.decode()
    select = committee_html[committee_html.index(name) :].split(">", 1)[0]
    assert "disabled" in select
    # A disabled select is not submitted: the hidden copy keeps the no-JS save working.
    hidden = f'<input type="hidden" {name} value="rescue">'
    assert hidden in committee_html
    host_client = Client()  # `client` is now logged in as the committee
    host_client.force_login(host)
    host_html = host_client.get(_sport_url("rescue", tour)).content.decode()
    assert "disabled" not in host_html[host_html.index(name) :].split(">", 1)[0]
    assert f'<input type="hidden" {name}' not in host_html


def test_preview_confirm_names_the_volunteers_it_overwrites(host_client, tournament, vocabulary):
    PersonFactory(
        tournament=tournament,
        first_name="Ada",
        last_name="Lovelace",
        email="ada@example.org",
        age=31,
        english_proficiency="fluent",
        country="GB",
    )
    preview = _upload(
        host_client,
        tournament,
        {
            "first_name": "Ada",
            "last_name": "Lovelace",
            "email": "ada@example.org",
            "gender": "female",
            "age": "32",
            "country": "GB",
            "english_proficiency": "native",
        },
        {
            "first_name": "Grace",
            "last_name": "Hopper",
            "email": "grace@example.org",
            "country": "US",
            "english_proficiency": "native",
        },
    )
    html = preview.content.decode()
    assert "<strong>Replaces:</strong>" in html
    assert "1 existing volunteer: Ada Lovelace (" in html
    assert "English fluent to native" in html
    assert "age 31 to 32" in html
    assert "assigned roles are left as they are; 1 new volunteer added" in html


def test_several_disciplines_and_roles_can_be_picked_in_the_filters(
    host_client, tournament, vocabulary, roster
):
    both = host_client.get(_url("people", tournament), {"league_type": ["soccer", "rescue"]})
    assert {roster["judge"], roster["wisher"]} <= set(both.context["people"])
    assert roster["bystander"] not in set(both.context["people"])
    assert both.context["filters"]["league_types"] == ["soccer", "rescue"]
    assert 'name="league_type"' in both.content.decode()
    roles = host_client.get(
        _url("people", tournament),
        {"role": [str(vocabulary["maze"].pk), "soccer.scorekeeper"]},
    )
    assert {roster["judge"], roster["scorer"]} == set(roles.context["people"])


# -- permission roles on the grid (from the old staff roles page) ------------------------


def _grid_save(client, tournament, person, tokens, *, shown=None):
    return client.post(
        _url("people_inline_assign", tournament),
        {
            "row": [person.pk],
            f"row_type_{person.pk}": person.league_type,
            f"row_roles_{person.pk}": tokens,
            f"shown_{person.pk}": tokens if shown is None else shown,
        },
        headers=FETCH,
    )


def test_the_grid_gives_and_takes_a_reviewer_role_with_its_league_rows(
    host_client, tournament, vocabulary
):
    from documents.models import Reviewer

    person = PersonFactory(
        tournament=tournament, league_type="rescue", staff_roles=["rescue.judge"]
    )
    _grid_save(
        host_client, tournament, person, ["rescue.judge", "rescue.reviewer"], shown=["rescue.judge"]
    )
    rows = Reviewer.objects.filter(user=person.user)
    assert set(rows.values_list("league", flat=True)) == {vocabulary["rescue"].pk}

    _grid_save(
        host_client, tournament, person, ["rescue.judge"], shown=["rescue.judge", "rescue.reviewer"]
    )
    assert not rows.exists()
    assert held_keys(tournament, person.user) == {"rescue.judge"}


def test_the_grid_adds_no_role_to_a_deactivated_account(host_client, tournament, vocabulary):
    person = PersonFactory(
        tournament=tournament, league_type="rescue", user=UserFactory(is_active=False)
    )
    give_permission(person.user, tournament, "rescue.judge")
    give_permission(person.user, tournament, "rescue.reviewer")
    both = ["rescue.judge", "rescue.reviewer"]

    added = _grid_save(host_client, tournament, person, [*both, "soccer.scorekeeper"], shown=both)
    assert (added.status_code, added.json()["ok"]) == (400, False)
    assert held_keys(tournament, person.user) == set(both)

    _grid_save(host_client, tournament, person, ["rescue.judge"], shown=both)
    assert held_keys(tournament, person.user) == {"rescue.judge"}


def _submitted_reviews_by(user, league, count):
    from django.utils import timezone

    from core.tests.factories import TeamFactory
    from documents.tests.factories import DocumentFactory, ReviewFactory, SubmissionFactory

    config = DocumentFactory(league=league, name="TDP")
    for _ in range(count):
        submission = SubmissionFactory(
            team=TeamFactory(league=league), document=config, submitted_at=timezone.now()
        )
        ReviewFactory(submission=submission, reviewer=user, submitted_at=timezone.now())


@pytest.mark.parametrize("layout", [{}, {"view": "grid"}])
def test_the_grid_warns_before_a_reviewer_role_drops_reviews(
    host_client, tournament, vocabulary, layout
):
    counted = PersonFactory(
        tournament=tournament, league_type="rescue", staff_roles=["rescue.reviewer"]
    )
    PersonFactory(tournament=tournament, league_type="rescue", staff_roles=["rescue.reviewer"])
    _submitted_reviews_by(counted.user, vocabulary["rescue"], 3)

    html = host_client.get(_url("people", tournament), layout).content.decode()

    assert html.count("will no longer count") == 1
    assert "3 submitted reviews will no longer count" in html


def test_unticking_a_reviewer_role_on_the_grid_drops_the_scores(
    host_client, tournament, vocabulary
):
    from documents.coverage import counting_reviews
    from documents.models import Review

    person = PersonFactory(
        tournament=tournament, league_type="rescue", staff_roles=["rescue.reviewer"]
    )
    _submitted_reviews_by(person.user, vocabulary["rescue"], 2)

    _grid_save(host_client, tournament, person, [], shown=["rescue.reviewer"])

    assert Review.objects.filter(reviewer=person.user).count() == 2  # kept, no longer counted
    assert counting_reviews(person.user, tournament, "rescue") == 0


def test_unlinking_a_reviewer_on_the_person_form_asks_first(host_client, tournament, vocabulary):
    """I4 (Ruling AL): unlinking the account drops the review assignments it holds; the form
    says what that costs and saves only with the box ticked."""
    from documents.coverage import counting_reviews
    from documents.models import Reviewer

    person = PersonFactory(
        tournament=tournament,
        first_name="Rita",
        last_name="Reviewer",
        league_type="rescue",
        staff_roles=["rescue.reviewer"],
    )
    account = person.user
    _submitted_reviews_by(account, vocabulary["rescue"], 2)
    data = {"first_name": "Rita", "last_name": "Reviewer", "email": person.email}
    url = _url("person_edit", tournament, pk=person.pk)

    refused = host_client.post(url, data)

    assert refused.status_code == 400
    html = refused.content.decode()
    assert (
        "This drops Rita Reviewer&#x27;s document review assignments; 2 submitted reviews "
        "will no longer count."
    ) in html
    assert 'name="confirm_reviews"' in html
    person.refresh_from_db()
    assert person.user_id == account.pk
    assert counting_reviews(account, tournament, "rescue") == 2

    saved = host_client.post(url, {**data, "confirm_reviews": "on"})

    assert saved.status_code == 302
    person.refresh_from_db()
    assert person.user_id is None
    assert not Reviewer.objects.filter(user=account).exists()


def test_the_person_form_hides_the_confirm_box_until_it_is_needed(host_client, tournament):
    person = PersonFactory(tournament=tournament)
    html = host_client.get(_url("person_edit", tournament, pk=person.pk)).content.decode()
    assert 'name="confirm_reviews"' not in html


def test_a_committee_takes_a_judge_of_its_sport_but_not_another_committee(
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


@pytest.mark.parametrize("layout", [{}, {"view": "grid"}])
def test_a_ticked_box_names_who_gave_it(host_client, host, tournament, vocabulary, layout):
    person = PersonFactory(tournament=tournament, league_type="rescue", user=UserFactory())
    give_permission(person.user, tournament, "rescue.judge", by=host)

    html = host_client.get(_url("people", tournament), layout).content.decode()

    assert f'title="Given by {host.email}"' in html


def test_organizers_e_mail_fields_suggest_region_accounts_but_not_strangers(
    client, host_client, tournament
):
    from core.tests.factories import TournamentFactory

    sibling = TournamentFactory(region=tournament.region)
    colleague = UserFactory(email="colleague@example.org")
    give_permission(colleague, sibling, "soccer.scorekeeper")
    stranger = UserFactory(email="stranger@example.org")
    other_region = "usa" if tournament.region != "usa" else "japan"
    give_permission(stranger, TournamentFactory(region=other_region), "soccer.scorekeeper")

    for name in ("people", "person_create"):
        page = host_client.get(_url(name, tournament))
        assert colleague in page.context["known_accounts"], name
        assert stranger not in page.context["known_accounts"], name
        assert 'list="known-accounts"' in page.content.decode(), name

    _committee(client, tournament, "soccer")
    page = client.get(_url("person_create", tournament))
    assert page.context["known_accounts"] == []
    assert "colleague@example.org" not in page.content.decode()


def test_an_organizer_renames_a_built_in_role_but_not_what_it_carries(
    client, host_client, tournament
):
    scorekeeper = permission_role(tournament, "soccer.scorekeeper")
    permission_role(tournament, "rescue.judge")
    url = _url("role_edit", tournament, pk=scorekeeper.pk)
    assert f'href="{url}"' in host_client.get(_url("roles", tournament)).content.decode()
    # An organizer's form offers the name and position only, never what it carries.
    assert set(host_client.get(url).context["form"].fields) == {"name", "position"}

    response = host_client.post(
        url,
        {"name": "Score desk", "position": 3, "permission": "soccer.committee", "is_referee": "on"},
    )
    assert response.status_code == 302
    scorekeeper.refresh_from_db()
    assert (scorekeeper.name, scorekeeper.position) == ("Score desk", 3)
    assert (scorekeeper.permission, scorekeeper.is_referee) == ("soccer.scorekeeper", True)

    # The new name is the role's name everywhere: Everyone, its filter, the Roles table, mail.
    person = PersonFactory(tournament=tournament, email="ada@example.org", league_type="soccer")
    everyone = host_client.get(_url("people", tournament))
    assert ("soccer.scorekeeper", "Score desk") in everyone.context["role_pick"]
    assert ">Score desk</span>" in everyone.content.decode()
    assert ">Score desk</th>" in host_client.get(_url("roles", tournament)).content.decode()
    mail.outbox.clear()
    _grid_save(host_client, tournament, person, ["soccer.scorekeeper"], shown=[])
    assert [m.subject for m in mail.outbox] == [f"You are now Score desk at {tournament.name}"]

    for taken in ("Rescue judge", "RESCUE JUDGE", "Soccer: Robot inspector"):
        response = host_client.post(url, {"name": taken, "position": 0})
        assert response.status_code == 400, taken
        assert "name" in response.context["form"].errors, taken
    scorekeeper.refresh_from_db()
    assert scorekeeper.name == "Score desk"
    # Its own label, and the name it had before, are fine again.
    assert host_client.post(url, {"name": "Scorekeeper", "position": 0}).status_code == 302
    assert host_client.post(url, {"name": "Referee", "position": 0}).status_code == 302

    _committee(client, tournament, "soccer")
    assert client.post(url, {"name": "Mine", "position": 0}).status_code == 403


def test_everyone_puts_its_actions_in_the_filter_bar(host_client, tour):
    body = host_client.get(_url("people", tour)).content.decode()
    bar = body.split('class="fbar-actions"', 1)[1].split("</form>", 1)[0]
    assert "Add person" in bar and "Import CSV" in bar
    # No button row at the top right any more; the sidebar links Roles.
    assert not re.search(r'<a class="btn[^"]*"\s+href="' + re.escape(_url("roles", tour)), body)
    assert body.count(f'href="{_url("people_import", tour)}"') == 1


def test_roles_page_orders_built_in_custom_then_permissions(host_client, tour):
    body = host_client.get(_url("roles", tour)).content.decode()
    assert "Back to Everyone" not in body and "Past tournaments" not in body
    built_in = body.index(">Built-in roles<")
    custom = body.index(">Custom roles<")
    permissions = body.index("What each built-in role can do")
    assert built_in < custom < body.index("New custom role") < permissions
