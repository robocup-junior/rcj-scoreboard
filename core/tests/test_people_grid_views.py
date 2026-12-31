"""The Everyone grid and the Roles page: inline saves and the roles a committee may or may not give
(``people_inline_assign``, ``role_edit``, the reviewer rows a role carries)."""

import re

import pytest
from django.contrib.auth import get_user_model
from django.core import mail

from core.models import Person, Role
from core.people.service import permission_role, referee_role
from core.roles import ROLES
from core.tests.factories import (
    LeagueFactory,
    PersonFactory,
    RoleAssignmentFactory,
    RoleFactory,
    UserFactory,
)
from core.tests.people_views_helpers import FETCH, _committee, _grid_save, _url
from core.tests.people_views_helpers import tour as tour
from core.tests.people_views_helpers import vocabulary as vocabulary
from core.tests.person_page_helpers import person_page_data
from tests.facets import run_facets
from tests.helpers import give_permission, held_keys, permission_assignments

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _public_tournament(public_tournament):
    """Public on purpose: volunteer data must stay host-only even then."""


def facet_grid_post_by_committee_for_committee_role_is_forbidden(client, tournament, vocabulary):
    person = PersonFactory(
        tournament=tournament, league_type="rescue", staff_roles=["rescue.judge"]
    )
    _committee(client, tournament, "rescue")
    base = _url("people_inline_assign", tournament)

    # Each forged role on one of the two URLs of the grid's save (one request per rule).
    for url, forged in ((f"{base}?sport=rescue", "rescue.committee"), (base, "soccer.inspector")):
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


def facet_add_person_by_email_with_roles(client, host_client, tournament, vocabulary, mailoutbox):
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


def facet_add_person_asks_before_adding_a_second_person_of_a_name(client, host_client, tournament):
    url = _url("person_create", tournament)
    assert host_client.get(url).context["form"]["external_id"].value() in (None, "")
    first = PersonFactory(tournament=tournament, first_name="Sample", last_name="Helper")
    PersonFactory(first_name="Other", last_name="Tournament")  # elsewhere: never asked about

    def names():
        return sorted(tournament.people.values_list("first_name", "last_name"))

    before = names()
    twin = {"first_name": " sample ", "last_name": "HELPER"}
    held = host_client.post(url, twin)
    assert held.status_code == 400 and names() == before
    error = str(held.context["form"].errors["confirm_same_name"])
    assert _url("person_edit", tournament, pk=first.pk) in error and 'target="_blank"' in error

    assert host_client.post(url, {**twin, "confirm_same_name": "on"}).status_code == 302
    assert names() == sorted([*before, ("sample", "HELPER")])
    for other in ({"first_name": "Sample", "last_name": "Else"}, twin | {"first_name": "Other"}):
        assert host_client.post(url, other).status_code == 302  # another name saves directly
    assert len(names()) == len(before) + 3

    # Editing never asks, not even a person whose name another one has.
    data = {**person_page_data(first), "notes": "seen"}
    assert host_client.post(_url("person_edit", tournament, pk=first.pk), data).status_code == 302
    first.refresh_from_db()
    assert first.notes == "seen"

    # A sport's committee is asked only about a person whose page it may open: nothing tells
    # it that another sport has someone of the name it typed, and the link it gets opens.
    _committee(client, tournament, "soccer")
    for sport, last_name in (("rescue", "Marshal"), ("soccer", "Scorer")):
        PersonFactory(
            tournament=tournament, first_name="Sample", last_name=last_name, league_type=sport
        )
    assert client.post(url, {"first_name": "Sample", "last_name": "Marshal"}).status_code == 302
    held = client.post(url, {"first_name": "Sample", "last_name": "Scorer"})
    assert held.status_code == 400
    link = re.search(r'href="([^"]+)"', str(held.context["form"].errors["confirm_same_name"]))
    assert client.get(link[1]).status_code == 200


def facet_a_committee_cannot_add_a_person_with_a_role_it_cannot_give(
    client, tournament, vocabulary
):
    _committee(client, tournament, "rescue")
    # Another sport's role is not offered to it either (facet_add_person_by_email_with_roles).
    response = client.post(
        _url("person_create", tournament),
        {
            "first_name": "Ghost",
            "last_name": "Writer",
            "email": "ghost@example.org",
            "assigned_roles": ["rescue.committee"],
            "link_account": "on",
        },
    )
    assert response.status_code == 400
    assert "assigned_roles" in response.context["form"].errors
    assert not Person.objects.filter(email="ghost@example.org").exists()
    assert not get_user_model().objects.filter(email="ghost@example.org").exists()


def facet_the_grid_sends_no_sign_in_mail_for_the_referee_role(host_client, tournament, mailoutbox):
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


def facet_the_grid_lays_out_filtered_rows_against_the_roles_that_matter(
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
        "General Volunteers",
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
        "onsite": "league_type=rescue&view=onsite",
    }, "switching layout keeps the filters"


def facet_the_inline_save_writes_only_the_posted_rows_with_their_roles_as_posted(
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


def facet_autosave_refuses_a_row_it_cannot_save(host_client, tournament):
    volunteer = PersonFactory(
        tournament=tournament, first_name="Ada", last_name="Lovelace", league_type="soccer"
    )
    for posted, message in (
        (
            {"row": [volunteer.pk], f"row_type_{volunteer.pk}": "curling"},
            "Unknown choice of Soccer, Rescue or OnStage for Ada Lovelace.",
        ),
        ({"row": ["999999"]}, "Nothing to save."),
    ):
        response = host_client.post(
            _url("people_inline_assign", tournament), posted, headers={"x-requested-with": "fetch"}
        )

        assert response.status_code == 400, message
        assert (response.json()["ok"], response.json()["message"]) == (False, message)
        volunteer.refresh_from_db()
        assert volunteer.league_type == "soccer", message


def facet_inline_save_ignores_foreign_rows_and_roles(host_client, tournament, vocabulary):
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


def facet_the_list_posts_back_the_staff_roles_each_row_shows(host_client, tournament):
    judge = PersonFactory(tournament=tournament, staff_roles=["rescue.judge"])

    for params in ({}, {"view": "grid"}):
        body = host_client.get(_url("people", tournament), params).content.decode()
        assert f'name="shown_{judge.pk}" value="rescue.judge"' in body


def facet_a_table_row_carries_the_roles_held_and_the_page_lists_the_others_once(
    host_client, tournament, vocabulary
):
    """However many roles and people there are; people.js fills a picker when it opens."""
    maze = str(vocabulary["maze"].pk)
    judge = PersonFactory(tournament=tournament, staff_roles=["rescue.judge"])
    RoleAssignmentFactory(person=judge, role=vocabulary["maze"])
    PersonFactory(tournament=tournament)

    response = host_client.get(_url("people", tournament))

    rows, choices = response.content.decode().split("<template data-role-choices>")
    boxes = re.findall(r'value="([^"]*)" data-role-type="[^"]*"([^>]*)>', rows)
    assert {value for value, _ in boxes} == {"rescue.judge", maze}
    assert all(f'name="row_roles_{judge.pk}"' in rest and "checked" in rest for _, rest in boxes)
    offered = re.findall(r'value="([^"]*)" data-role-type', choices)
    assert offered == [option.token for option in response.context["role_options"]]
    assert maze in offered and "name=" not in choices.split("</template>")[0]


def facet_deleting_a_custom_role_drops_its_assignments(host_client, tournament, vocabulary):
    volunteer = PersonFactory(tournament=tournament)
    RoleAssignmentFactory(person=volunteer, role=vocabulary["maze"])

    response = host_client.post(_url("role_delete", tournament, pk=vocabulary["maze"].pk))

    assert response.status_code == 302
    assert not Role.objects.filter(pk=vocabulary["maze"].pk).exists()
    assert volunteer.assignments.count() == 0


def facet_a_role_only_autosave_hands_back_refreshed_statistics(host_client, tour, vocabulary):
    volunteer = PersonFactory(tournament=tour)
    for posted, expected in (([vocabulary["maze"].pk], 1), ([], 0)):  # adding, then removing
        response = host_client.post(
            _url("people_inline_assign", tour),
            {"row": [volunteer.pk], f"row_roles_{volunteer.pk}": posted},
            headers={"x-requested-with": "fetch"},
        )
        stats = response.json()["stats"]
        maze_row = stats[stats.index("Maze Judge") :].split("</tr>")[0]
        assert f">{expected}<" in maze_row, expected
        assert f"No role <strong>{1 - expected}</strong>" in stats, expected


def facet_creating_a_role_across_leagues_returns_to_setup(host_client, tour, vocabulary):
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


def facet_the_grid_gives_and_takes_a_reviewer_role_with_its_league_rows(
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


def facet_the_grid_adds_no_role_to_a_deactivated_account(host_client, tournament, vocabulary):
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


def facet_the_grid_warns_before_a_reviewer_role_drops_reviews(host_client, tournament, vocabulary):
    counted = PersonFactory(
        tournament=tournament, league_type="rescue", staff_roles=["rescue.reviewer"]
    )
    PersonFactory(tournament=tournament, league_type="rescue", staff_roles=["rescue.reviewer"])
    _submitted_reviews_by(counted.user, vocabulary["rescue"], 3)

    for layout in ({}, {"view": "grid"}):
        html = host_client.get(_url("people", tournament), layout).content.decode()

        assert html.count("will no longer count") == 1, layout
        assert "3 submitted reviews will no longer count" in html, layout


def facet_unticking_a_reviewer_role_on_the_grid_drops_the_scores(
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


def facet_unlinking_a_reviewer_on_the_person_form_asks_first(host_client, tournament, vocabulary):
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


def facet_a_ticked_box_names_who_gave_it(host_client, host, tournament, vocabulary):
    person = PersonFactory(tournament=tournament, league_type="rescue", user=UserFactory())
    give_permission(person.user, tournament, "rescue.judge", by=host)

    for layout in ({}, {"view": "grid"}):
        html = host_client.get(_url("people", tournament), layout).content.decode()
        assert f'title="Given by {host.email}"' in html, layout


def facet_an_organizer_renames_a_built_in_role_but_not_what_it_carries(
    client, host_client, tournament
):
    desk = permission_role(tournament, "soccer.inspector")
    permission_role(tournament, "rescue.judge")
    url = _url("role_edit", tournament, pk=desk.pk)
    # An organizer's form offers the name, the position, the description and the role's own
    # acceptance e-mail, never what it carries; the requirements are their own rows.
    fields = "name position description acceptance_subject acceptance_body"
    form = host_client.get(url).context["form"]
    assert {field.name for field in form.visible_fields()} == set(fields.split())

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
    mail.outbox.clear()
    _grid_save(host_client, tournament, person, ["soccer.inspector"], shown=[])
    [message] = mail.outbox  # the mail names the role as this tournament calls it
    assert "You have a role at" in message.subject and "Score desk" in message.body

    for taken in ("RESCUE JUDGE", "Soccer committee", "soccer: referee"):
        response = host_client.post(url, {"name": taken, "position": 0})
        assert response.status_code == 400, taken
        assert "name" in response.context["form"].errors, taken
    desk.refresh_from_db()
    assert desk.name == "Score desk"
    # Its own label, and the name it had before, are fine again.
    assert (
        host_client.post(url, {"name": "Soccer: Robot inspector", "position": 0}).status_code == 302
    )

    _committee(client, tournament, "soccer")
    desk.refresh_from_db()
    name = desk.name
    age_row = f"req-{tournament.qualifications.get(name='Age').pk}-minimum"
    response = client.post(url, {"name": "Mine", "position": 0, age_row: 16})
    assert response.status_code == 302
    desk.refresh_from_db()
    assert desk.name == name
    assert list(desk.requirements.values_list("qualification__name", "minimum")) == [("Age", "16")]


def facet_renaming_a_role_keeps_the_wishes_that_name_it(host_client, tournament):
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


def facet_the_referee_role_is_a_general_token_on_the_forms_and_needs_no_email(
    host_client, tour, vocabulary
):
    referee = referee_role(tour)
    token = str(referee.pk)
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


def facet_roles_page_lists_the_referee_role_among_the_built_ins_only(host_client, tour):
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


def facet_picker_offers_the_referee_role_to_a_soccer_committee_only(client, tournament):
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


def facet_the_inline_save_takes_the_tournament_lock(host_client, tournament, monkeypatch):
    import core.mixins as core_mixins

    locked = []
    real = core_mixins.lock_tournament
    person = PersonFactory(tournament=tournament)

    with monkeypatch.context() as patch:
        patch.setattr(
            core_mixins, "lock_tournament", lambda pk, **kw: locked.append(pk) or real(pk, **kw)
        )
        host_client.post(_url("people_inline_assign", tournament), {"row": [person.pk]})

    assert locked == [tournament.pk]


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


def test_the_people_grid_and_roles_page(
    client, tournament, vocabulary, host_client, mailoutbox, tour, host, monkeypatch
):
    """One world, many facets, each rolled back (``run_facets``): the world is paid for once."""
    run_facets(
        locals(),
        facet_grid_post_by_committee_for_committee_role_is_forbidden,
        facet_add_person_by_email_with_roles,
        facet_add_person_asks_before_adding_a_second_person_of_a_name,
        facet_a_committee_cannot_add_a_person_with_a_role_it_cannot_give,
        facet_the_grid_sends_no_sign_in_mail_for_the_referee_role,
        facet_the_grid_lays_out_filtered_rows_against_the_roles_that_matter,
        facet_the_inline_save_writes_only_the_posted_rows_with_their_roles_as_posted,
        facet_autosave_refuses_a_row_it_cannot_save,
        facet_inline_save_ignores_foreign_rows_and_roles,
        facet_the_list_posts_back_the_staff_roles_each_row_shows,
        facet_a_table_row_carries_the_roles_held_and_the_page_lists_the_others_once,
        facet_deleting_a_custom_role_drops_its_assignments,
        facet_a_role_only_autosave_hands_back_refreshed_statistics,
        facet_creating_a_role_across_leagues_returns_to_setup,
        facet_the_grid_gives_and_takes_a_reviewer_role_with_its_league_rows,
        facet_the_grid_adds_no_role_to_a_deactivated_account,
        facet_the_grid_warns_before_a_reviewer_role_drops_reviews,
        facet_unticking_a_reviewer_role_on_the_grid_drops_the_scores,
        facet_unlinking_a_reviewer_on_the_person_form_asks_first,
        facet_a_ticked_box_names_who_gave_it,
        facet_an_organizer_renames_a_built_in_role_but_not_what_it_carries,
        facet_renaming_a_role_keeps_the_wishes_that_name_it,
        facet_the_referee_role_is_a_general_token_on_the_forms_and_needs_no_email,
        facet_roles_page_lists_the_referee_role_among_the_built_ins_only,
        facet_picker_offers_the_referee_role_to_a_soccer_committee_only,
        facet_the_inline_save_takes_the_tournament_lock,
    )
