import io
from urllib.parse import quote

import pytest
from django.contrib.auth import get_user_model
from django.core import mail
from django.test import Client
from django.urls import reverse

from core.forms.volunteer import VolunteerForm
from core.models import Person, Role, RoleAssignment, TournamentMembership
from core.people.csv_import import COLUMN_ORDER
from core.people.service import give_role, permission_role, referee_by_name, referee_role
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
from core.tests.people_views_helpers import _url
from core.tests.people_views_helpers import tour as tour
from core.tests.volunteer_import_helpers import post_confirm
from tests.helpers import (
    give_permission,
    held_keys,
    permission_assignments,
    pick_rows,
    picked,
)

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _public_tournament(public_tournament):
    """Public on purpose: volunteer data must stay host-only even then."""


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
        for forged in ("rescue.committee", "soccer.inspector"):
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
    # The committee sets a role's rules; its form never renames or moves the role.
    custom = vocabulary["maze"]
    before = (custom.name, custom.sport)
    response = client.post(
        _url("role_edit", tournament, pk=custom.pk),
        {"name": "Renamed", "position": 0, "sport": "soccer", "description": "Keeps the maze log."},
    )
    assert response.status_code == 302
    custom.refresh_from_db()
    assert (custom.name, custom.sport, custom.description) == (*before, "Keeps the maze log.")


def test_add_person_by_email_with_roles(client, host_client, tournament, vocabulary, mailoutbox):
    response = host_client.post(
        _url("person_create", tournament),
        {
            "first_name": "Ada",
            "last_name": "Lovelace",
            "email": "Ada@Example.org",
            "assigned_roles": ["rescue.judge", "rescue.committee"],
            "no_limit_rescue_committee": "on",  # ticked on the page unless a limit is chosen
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
    assert "soccer.inspector" not in offered and "notes" not in form.fields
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


@pytest.mark.parametrize("forged", ["rescue.committee", "soccer.inspector"])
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

    response = client.post(_url("person_edit", tournament, pk=boss.pk), data)
    assert response.status_code == 400
    assert "only an organizer" in str(response.context["form"].errors["email"])
    boss.refresh_from_db()
    assert boss.email == "boss@example.org"
    # The form itself refuses it too, whoever reaches it (core.people.default_roles.may_move_account).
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
            "assigned_roles": ["soccer.inspector"],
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

    keeper = permission_role(tournament, "soccer.inspector")
    keeper.name = "Score desk"
    keeper.save(update_fields=["name"])
    view = PeopleImportConfirmView()
    view.kwargs = {"slug": tournament.slug}
    for league_pk in (None, vocabulary["soccer"].pk):
        spec = {"pk": None, "builtin": "", "league_pk": league_pk, "name": "score DESK"}
        with pytest.raises(ValidationError, match="built-in role"):
            view.ensure_roles([{"data": {"assigned_role_specs": [spec]}}])
    assert not Role.objects.filter(tournament=tournament, name__iexact="score desk", permission="")


def test_the_grid_sends_no_sign_in_mail_for_the_referee_role(host_client, tournament, mailoutbox):
    referee = referee_role(tournament)
    person = PersonFactory(tournament=tournament, email="ada@example.org", league_type="soccer")
    data = {
        "row": [person.pk],
        f"row_type_{person.pk}": "soccer",
        f"row_roles_{person.pk}": [str(referee.pk)],
    }

    for _ in range(2):
        response = host_client.post(_url("people_inline_assign", tournament), data, headers=FETCH)
        assert response.json()["ok"]

    # It grants no permissions, so there is nothing to sign in for: no mail.
    assert [m for m in mailoutbox if m.to == ["ada@example.org"]] == []
    assert [a.role for a in person.assignments.all()] == [referee]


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


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        pytest.param({}, ["judge", "wisher", "bystander", "scorer"], id="all, presorted"),
        pytest.param({"q": "ada"}, ["judge"], id="search name"),
        pytest.param({"q": "stopwatch"}, ["wisher"], id="search preferences"),
        pytest.param({"role": "maze"}, ["judge"], id="custom role"),
        pytest.param({"role": "soccer.inspector"}, ["scorer"], id="built-in role"),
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


def _seeded_referee(tournament):
    return referee_by_name(tournament, "Eddie", "Santos").person


def _referee_by_role(tournament):
    person = PersonFactory(tournament=tournament, league_type="rescue")
    give_role(person, referee_role(tournament))
    return person


@pytest.mark.parametrize("make", [_seeded_referee, _referee_by_role], ids=["by name", "by role"])
def test_the_soccer_page_lists_its_referees(host_client, tournament, make):
    referee = make(tournament)

    response = host_client.get(_sport_url("soccer", tournament))

    assert list(response.context["people"]) == [referee]
    assert response.context["stats_totals"]["volunteers"] == 1


def test_a_committee_save_stays_within_its_sport(client, tournament, vocabulary):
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
    assert roles == {"soccer.inspector"}
    theirs.refresh_from_db()
    assert theirs.league_type == "soccer", "another sport's volunteer is out of reach"


def test_a_committee_opens_the_person_page_but_sees_no_organizer_only_links(client, tournament):
    volunteer = PersonFactory(tournament=tournament, league_type="rescue", last_name="Lovelace")
    response = _committee_client(client, tournament, "rescue").get(_sport_url("rescue", tournament))
    html = response.content.decode()
    assert "Lovelace" in html
    assert _url("person_edit", tournament, pk=volunteer.pk) in html
    assert _url("person_delete", tournament, pk=volunteer.pk) not in html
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
        "General roles",
        "Rescue",
        "OnStage",
        "Soccer",
        "RES · Rescue",
        # Soccer stays because Ada holds a soccer role; OnStage is nobody's business here.
        "SOC · Soccer",
    ]
    assert sum(option.builtin for g in groups for option in g.options) == len(ROLES), (
        "every built-in role is a column"
    )
    soccer = next(g for g in groups if g.label == "Soccer")
    assert [o.label for o in soccer.options][-1] == "Soccer: Referee", (
        "the Referee role is Soccer's"
    )
    cells = {c["token"]: c["checked"] for c in response.context["people"][0].grid_cells}
    assert cells["rescue.judge"] is True
    assert cells["soccer.inspector"] is False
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


@pytest.mark.parametrize(
    ("bad", "message"),
    [
        ("league type", "Unknown choice of Soccer, Rescue or OnStage for Ada Lovelace."),
        ("row", "Nothing to save."),
    ],
)
def test_autosave_refuses_a_row_it_cannot_save(host_client, tournament, bad, message):
    volunteer = PersonFactory(
        tournament=tournament, first_name="Ada", last_name="Lovelace", league_type="soccer"
    )
    posted = (
        {"row": [volunteer.pk], f"row_type_{volunteer.pk}": "curling"}
        if bad == "league type"
        else {"row": ["999999"]}
    )

    response = host_client.post(
        _url("people_inline_assign", tournament), posted, headers={"x-requested-with": "fetch"}
    )

    assert response.status_code == 400
    assert (response.json()["ok"], response.json()["message"]) == (False, message)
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
    assert b"will be created" in preview.content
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
    referee_page = client_for("referee").get(_url("dashboard", tournament))
    assert people not in referee_page.content.decode()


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


@pytest.mark.parametrize("sport", ["rescue", "soccer"])
def test_sport_pages_are_for_hosts_and_that_sports_committee(client, tour, sport):
    other = "soccer" if sport == "rescue" else "rescue"
    _committee_client(client, tour, sport)
    assert client.get(_sport_url(sport, tour)).status_code == 200
    assert client.get(_sport_url(other, tour)).status_code == 403
    assert client.get(_url("people", tour)).context["sport"] == sport, "Everyone, of its sport"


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
    rows = pick_rows(
        body, f"row_type_{PersonFactory._meta.model.objects.get(league_type='onstage').pk}"
    )
    assert ("", "— not set —", False) in rows
    assert ("onstage", "OnStage", True) in rows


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


def test_the_list_links_edit_back_to_itself(host_client, tour, vocabulary):
    PersonFactory(tournament=tour, league_type="rescue")
    url = f"{_url('people', tour)}?league_type=rescue"
    body = host_client.get(url).content.decode()
    assert f"next={quote(url, safe='/')}" in body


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
    # Read-only: the sport as text, no pick list; the hidden copy keeps the no-JS save working.
    assert not pick_rows(committee_html, f"row_type_{volunteer.pk}")
    hidden = f'<input type="hidden" {name} value="rescue">'
    assert hidden in committee_html
    host_client = Client()  # `client` is now logged in as the committee
    host_client.force_login(host)
    host_html = host_client.get(_sport_url("rescue", tour)).content.decode()
    assert picked(host_html, f"row_type_{volunteer.pk}") == "rescue"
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
        {"role": [str(vocabulary["maze"].pk), "soccer.inspector"]},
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

    added = _grid_save(host_client, tournament, person, [*both, "soccer.inspector"], shown=both)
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


def test_the_grid_warns_before_a_reviewer_role_drops_reviews(host_client, tournament, vocabulary):
    counted = PersonFactory(
        tournament=tournament, league_type="rescue", staff_roles=["rescue.reviewer"]
    )
    PersonFactory(tournament=tournament, league_type="rescue", staff_roles=["rescue.reviewer"])
    _submitted_reviews_by(counted.user, vocabulary["rescue"], 3)

    for layout in ({}, {"view": "grid"}):
        html = host_client.get(_url("people", tournament), layout).content.decode()

        assert html.count("will no longer count") == 1, layout
        assert "3 submitted reviews will no longer count" in html, layout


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


def test_a_ticked_box_names_who_gave_it(host_client, host, tournament, vocabulary):
    person = PersonFactory(tournament=tournament, league_type="rescue", user=UserFactory())
    give_permission(person.user, tournament, "rescue.judge", by=host)

    for layout in ({}, {"view": "grid"}):
        html = host_client.get(_url("people", tournament), layout).content.decode()
        assert f'title="Given by {host.email}"' in html, layout


def test_organizers_e_mail_fields_suggest_region_accounts_but_not_strangers(
    client, host_client, tournament
):
    from core.tests.factories import TournamentFactory

    sibling = TournamentFactory(region=tournament.region)
    colleague = UserFactory(email="colleague@example.org")
    give_permission(colleague, sibling, "soccer.inspector")
    stranger = UserFactory(email="stranger@example.org")
    other_region = "usa" if tournament.region != "usa" else "japan"
    give_permission(stranger, TournamentFactory(region=other_region), "soccer.inspector")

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
    desk = permission_role(tournament, "soccer.inspector")
    permission_role(tournament, "rescue.judge")
    url = _url("role_edit", tournament, pk=desk.pk)
    assert f'href="{url}"' in host_client.get(_url("roles", tournament)).content.decode()
    # An organizer's form offers the name, the position and the description, never what it
    # carries; the requirements are their own rows.
    assert set(host_client.get(url).context["form"].fields) == {"name", "position", "description"}

    response = host_client.post(
        url,
        {"name": "Score desk", "position": 3, "permission": "soccer.committee", "is_referee": "on"},
    )
    assert response.status_code == 302
    desk.refresh_from_db()
    assert (desk.name, desk.position) == ("Score desk", 3)
    assert (desk.permission, desk.is_referee) == ("soccer.inspector", False)

    # The new name is the role's name everywhere: Everyone, its filter, the Roles table, mail.
    person = PersonFactory(tournament=tournament, email="ada@example.org", league_type="soccer")
    everyone = host_client.get(_url("people", tournament))
    assert ("soccer.inspector", "Score desk") in [
        row for _group, rows in everyone.context["role_pick"] for row in rows
    ]
    assert ">Score desk</span>" in everyone.content.decode()
    assert (
        ">Score desk</th>" in host_client.get(_url("role_permissions", tournament)).content.decode()
    )
    mail.outbox.clear()
    _grid_save(host_client, tournament, person, ["soccer.inspector"], shown=[])
    assert [m.subject for m in mail.outbox] == [f"You are now Score desk at {tournament.name}"]

    taken_names = ("RESCUE JUDGE", "Soccer: League organizer", "Soccer committee", "Referee")
    for taken in (*taken_names, "soccer: referee"):
        response = host_client.post(url, {"name": taken, "position": 0})
        assert response.status_code == 400, taken
        assert "name" in response.context["form"].errors, taken
    desk.refresh_from_db()
    assert desk.name == "Score desk"
    # Its own label, and the name it had before, are fine again.
    assert host_client.post(url, {"name": "Robot inspector", "position": 0}).status_code == 302
    assert (
        host_client.post(url, {"name": "Soccer: Robot inspector", "position": 0}).status_code == 302
    )
    # The league organizer role may keep or take back the name it had before the rename.
    committee = permission_role(tournament, "soccer.committee")
    committee_url = _url("role_edit", tournament, pk=committee.pk)
    response = host_client.post(committee_url, {"name": "Soccer committee", "position": 0})
    assert response.status_code == 302

    _committee(client, tournament, "soccer")
    desk.refresh_from_db()
    name = desk.name
    age_row = f"req-{tournament.qualifications.get(name='Age').pk}-minimum"
    response = client.post(url, {"name": "Mine", "position": 0, age_row: 16})
    assert response.status_code == 302
    desk.refresh_from_db()
    assert desk.name == name
    assert list(desk.requirements.values_list("qualification__name", "minimum")) == [("Age", "16")]


def test_renaming_a_role_keeps_the_wishes_that_name_it(host_client, tournament):
    reviewer = permission_role(tournament, "rescue.reviewer")
    applicant = PersonFactory(
        tournament=tournament,
        status=Person.Status.APPLIED,
        preferred_roles=[{"rank": 1, "role_name": reviewer.name, "league": None}],
    )
    assert applicant.wished_sports() == {"rescue"}

    url = _url("role_edit", tournament, pk=reviewer.pk)
    assert host_client.post(url, {"name": "Paper checker", "position": 0}).status_code == 302

    applicant = Person.objects.get(pk=applicant.pk)
    assert applicant.preferred_roles == [{"rank": 1, "role_name": "Paper checker", "league": None}]
    assert applicant.wished_sports() == {"rescue"}


def test_roles_page_orders_built_in_then_custom_then_new(host_client, tour):
    body = host_client.get(_url("roles", tour)).content.decode()
    assert "Back to Everyone" not in body and "Past tournaments" not in body
    built_in = body.index(">Built-in roles<")
    custom = body.index(">Custom roles<")
    assert built_in < custom < body.index("New custom role")


def test_the_referee_role_is_a_general_token_on_the_forms_and_needs_no_email(
    host_client, tour, vocabulary
):
    referee = referee_role(tour)
    token = str(referee.pk)
    form = host_client.get(_url("person_create", tour)).context["form"]
    offered = {v for _group, choices in form.fields["assigned_roles"].choices for v, _ in choices}
    assert token in offered
    response = host_client.post(
        _url("person_create", tour),
        {"first_name": "Rae", "last_name": "Ferry", "email": "", "assigned_roles": [token]},
    )
    assert response.status_code == 302, response.context["form"].errors
    rae = Person.objects.get(tournament=tour, last_name="Ferry")
    assert rae.user_id is None
    assert [a.role for a in rae.assignments.all()] == [referee]
    grid = PersonFactory(tournament=tour, email="", league_type="soccer")
    response = _grid_save(host_client, tour, grid, [token], shown=[])
    assert response.json()["ok"]
    assert [a.role for a in grid.assignments.all()] == [referee]


def test_roles_page_lists_the_referee_role_among_the_built_ins_only(host_client, tour):
    referee = referee_role(tour)
    response = host_client.get(_url("roles", tour))
    body = response.content.decode()
    entry = next(e for e in response.context["builtin_roles"] if e["role"] == referee)
    assert entry["name"] == "Soccer: Referee"
    assert len(response.context["builtin_roles"]) == len(ROLES) + 1
    assert referee not in response.context["volunteer_roles"]
    assert 'aria-label="Modify Soccer: Referee"' in body
    delete = _url("role_delete", tour, pk=referee.pk)
    assert f'href="{delete}"' not in body
    assert host_client.get(delete).status_code == 404
    assert host_client.post(delete).status_code == 404
    assert Role.objects.filter(pk=referee.pk).exists()


def test_picker_offers_the_referee_role_to_a_soccer_committee_only(client, tournament):
    from core.people.service import assignable_roles

    referee = referee_role(tournament)
    soccer = UserFactory()
    give_permission(soccer, tournament, "soccer.committee")
    rescue = UserFactory()
    give_permission(rescue, tournament, "rescue.committee")
    assert referee in assignable_roles(soccer, tournament)
    assert referee not in assignable_roles(rescue, tournament)
    person = PersonFactory(tournament=tournament, email="", league_type="rescue")
    client.force_login(rescue)
    response = client.post(
        f"{_url('people_inline_assign', tournament)}?sport=rescue",
        {
            "row": [person.pk],
            f"row_type_{person.pk}": "rescue",
            f"row_roles_{person.pk}": [str(referee.pk)],
        },
        headers=FETCH,
    )
    assert response.status_code == 403
    assert not person.assignments.exists()


def test_the_inline_save_takes_the_tournament_lock(host_client, tournament, monkeypatch):
    import core.archive_views as archive_views

    locked = []
    real = archive_views.lock_tournament
    monkeypatch.setattr(
        archive_views, "lock_tournament", lambda pk, **kw: locked.append(pk) or real(pk, **kw)
    )
    person = PersonFactory(tournament=tournament)

    host_client.post(_url("people_inline_assign", tournament), {"row": [person.pk]})

    assert locked == [tournament.pk]


def test_a_sport_filter_keeps_every_sport_group_and_only_that_types_league_groups(
    host_client, tournament, vocabulary
):
    onstage = LeagueFactory(
        tournament=tournament, name="Dance", abbrev="OSD", order=3, league_type="onstage"
    )
    RoleFactory(tournament=tournament, league=onstage, name="Dance Judge")

    response = host_client.get(
        _url("people", tournament), {"view": "grid", "league_type": "rescue"}
    )

    labels = [g.label for g in response.context["grid_groups"]]
    assert labels[:3] == ["Rescue", "OnStage", "Soccer"]
    assert "OSD · Dance" not in labels
    assert "RES · Rescue" in labels


def test_only_organizers_get_the_qualifications_tab(client, host_client, tournament):
    from tests.helpers import give_permission

    organizer_tabs = host_client.get(_url("roles", tournament)).context["tabs"]
    assert [t["key"] for t in organizer_tabs] == ["roles", "qualifications", "permissions"]
    chair = UserFactory()
    give_permission(chair, tournament, "rescue.committee")
    client.force_login(chair)
    tabs = client.get(_url("role_permissions", tournament)).context["tabs"]
    assert [t["key"] for t in tabs] == ["roles", "permissions"]
