"""Volunteer groups (``core.people.groups``): the approval picks a league or General Volunteers,
and whoever runs the group gives its roles on the Groups page."""

import pytest
from django.test import Client
from django.urls import reverse

from core.models import JoinLink, RoleAssignment
from core.people.approval_models import ApprovalMode
from core.people.groups import GENERAL, NONE, suggested_group
from core.people.models import Person
from core.people.profile import VolunteerProfile
from core.people.service import permission_role, referee_role
from core.people.wish_groups import preferred_leagues
from core.tests.factories import (
    LeagueFactory,
    PersonFactory,
    RoleFactory,
    UserFactory,
    loc_member,
    make_applicant,
)
from core.tests.volunteer_form_helpers import SAID, TICK, volunteer_url, wishes
from core.tests.volunteer_form_helpers import volunteer as volunteer
from tests.helpers import decide_data, give_permission, make_caller

S = Person.Status


@pytest.fixture
def line(tournament):
    return LeagueFactory(tournament=tournament, name="Rescue Line", league_type="rescue")


def _login(user):
    client = Client()
    client.force_login(user)
    return client


def _url(tournament, group=""):
    url = reverse("tournament:volunteer_groups", kwargs={"slug": tournament.slug})
    return f"{url}?group={group}" if group else url


def _decide(client, person, decision, **data):
    url = reverse(
        "tournament:application_decide",
        kwargs={"slug": person.tournament.slug, "pk": person.pk},
    )
    response = client.post(url, decide_data(person, decision, **data))
    person.refresh_from_db()
    return response


def _page(client, tournament, tab):
    """What the page posts when Save is pressed with nothing changed."""
    data = {}
    for row in client.get(_url(tournament, tab)).context["rows"]:
        key = row["key"]
        data |= {f"{name}-{key}": row[name] for name in ("token", "shown", "group")}
        data[f"roles-{key}"] = row["ticked"]
    return data


def _save(client, tournament, tab, person, **picks):
    changes = {f"{name}-{person.pk}": value for name, value in {"roles": [], **picks}.items()}
    return client.post(_url(tournament, tab), _page(client, tournament, tab) | changes)


def _roles(person):
    return set(RoleAssignment.objects.filter(person=person).values_list("role__name", flat=True))


def _accepted(tournament, **fields):
    return PersonFactory(tournament=tournament, status=S.APPROVED, **fields)


@pytest.mark.django_db
def test_the_suggested_group_follows_the_best_wish_that_names_one(tournament, league, line):
    RoleFactory(tournament=tournament, name="Rescue helper", sport="rescue")
    leagues = [league, line]

    def suggested(*wishes):
        person = make_applicant(tournament=tournament, referee=False)
        person.preferred_roles = [
            {"rank": rank, "role_name": name, "league": of}
            for rank, (name, of) in enumerate(wishes, start=1)
        ]
        return suggested_group(person, leagues)

    assert suggested(("Judge", "Rescue Line"), ("First aid", None)) == str(line.pk)
    assert suggested(("First aid", None), ("Judge", "Rescue Line")) == GENERAL
    # A sport's role without a league: clear while the sport has one league, not with two.
    assert suggested(("Rescue helper", None)) == str(line.pk)
    leagues.append(LeagueFactory(tournament=tournament, name="Rescue Maze", league_type="rescue"))
    assert suggested(("Rescue helper", None)) == ""
    assert suggested(("Rescue helper", None), ("First aid", None)) == GENERAL


@pytest.mark.django_db
def test_the_leagues_are_asked_first_and_kept_and_roles_are_optional(
    client, volunteer, public_tournament
):
    line = LeagueFactory(tournament=public_tournament, name="Rescue Line", league_type="rescue")
    desk = RoleFactory(tournament=public_tournament, name="Registration desk")
    judge = permission_role(public_tournament, "rescue.judge")
    url, names = (
        volunteer_url(public_tournament),
        {**SAID, "first_name": "Grace", "last_name": "Hopper"},
    )

    page = client.get(url)
    groups = page.context["form"].fields["wish_roles"].widget.groups
    assert (groups[str(desk.pk)], groups[str(judge.pk)]) == (GENERAL, str(line.pk))

    refused = client.post(url, {**names, **TICK, **wishes(judge)})
    assert "preferred_groups" in refused.context["form"].errors, "a role does not stand in for it"

    assert client.post(url, {**names, **TICK, "preferred_groups": line.pk}).status_code == 302
    person = Person.objects.get(user=volunteer)
    assert (person.preferred_groups, person.preferred_roles) == ([str(line.pk)], [])
    assert person.wished_sports() == {"rescue"}, "the league alone sends it to its committee"
    assert suggested_group(person, [line]) == str(line.pk)

    def again(*groups):
        token = client.get(url).context["form"]["token"].value()
        data = {**names, **TICK, "token": token, "preferred_groups": groups}
        assert client.post(url, data).status_code == 302

    again(GENERAL)
    person = Person.objects.get(user=volunteer)
    assert person.preferred_groups == [GENERAL]
    assert person.wished_sports() == set() and person.wishes_general_only

    # Several may be chosen: every committee sees it, and the approver picks the group.
    ball = LeagueFactory(tournament=public_tournament, name="Soccer Open", league_type="soccer")
    again(line.pk, ball.pk, GENERAL)
    person = Person.objects.get(user=volunteer)
    assert person.wished_sports() == {"rescue", "soccer"}
    assert preferred_leagues(person) == ["Rescue Line", "Soccer Open", "General Volunteers"]
    assert suggested_group(person, [line, ball]) == ""

    # A join link does not require the question, so there the answer can be taken back.
    person.join_link = JoinLink.create_for(public_tournament, label="Helpers")
    person.save()
    again()
    assert Person.objects.get(user=volunteer).preferred_groups == []


@pytest.mark.django_db
def test_a_person_accepted_into_a_league_is_one_of_its_sports_people(host_client, tournament, line):
    person = make_applicant(tournament=tournament)
    _decide(host_client, person, "approve", group_shown="1", group=line.pk)
    assert (person.status, person.league_type) == (S.APPROVED, "rescue")


@pytest.mark.django_db
def test_a_committee_gives_its_leagues_roles_and_the_general_ones(tournament, league, line):
    RoleFactory(tournament=tournament, name="Line judge", league=line, sport="rescue")
    RoleFactory(tournament=tournament, name="First aid")
    ref = RoleFactory(tournament=tournament, name="Scorekeeper", league=league, sport="soccer")
    pks = dict(tournament.roles.values_list("name", "pk"))
    committee = _login(make_caller("rescue.committee", tournament))
    person = _accepted(tournament, group_league=line)

    picked = [pks["Line judge"], pks["First aid"]]
    _save(committee, tournament, line.pk, person, roles=picked)
    assert _roles(person) == {"Line judge", "First aid"}
    _save(committee, tournament, line.pk, person, roles=[pks["First aid"]])
    assert _roles(person) == {"First aid"}

    # Another sport's role, and a committee role, are not its to give here.
    for refused in (ref.pk, tournament.roles.get(permission="rescue.committee").pk):
        _save(committee, tournament, line.pk, person, roles=[refused])
        assert _roles(person) == {"First aid"}

    # It gives general roles to General Volunteers, but moves nobody and sees no soccer league.
    general = _accepted(tournament, general_volunteer=True)
    _save(committee, tournament, GENERAL, general, roles=[pks["First aid"]], group=line.pk)
    general.refresh_from_db()
    assert _roles(general) == {"First aid"} and general.general_volunteer
    # It reads the whole application of its league's volunteers, not of the general ones.
    shown = [
        "data-full-application"
        in committee.get(_url(tournament), {"group": group}).content.decode()
        for group in (line.pk, GENERAL)
    ]
    assert shown == [True, False]
    tabs = [tab["label"] for tab in committee.get(_url(tournament)).context["tabs"]]
    assert tabs == ["Rescue Line (1)", "General Volunteers (1)"]


@pytest.mark.django_db
def test_competition_roles_and_jobs_are_listed_apart_and_a_job_alone_is_flagged(
    host_client, tournament, line
):
    judge = permission_role(tournament, "rescue.judge")
    job = RoleFactory(tournament=tournament, name="Timekeeper", league=line, sport="rescue")
    person = _accepted(tournament, group_league=line)

    [row] = host_client.get(_url(tournament, line.pk)).context["rows"]
    roles, general = ({value for value, _ in row[key]} for key in ("roles", "general"))
    assert str(judge.pk) in roles and general == {str(job.pk)}

    _save(host_client, tournament, line.pk, person, roles=[job.pk])
    page = host_client.get(_url(tournament, line.pk))
    assert page.context["without_role"] == 1, "a job scores nothing"


@pytest.mark.django_db
def test_the_loc_places_people_and_gives_roles_but_no_committee_seat(tournament, line):
    tournament.approval_mode = ApprovalMode.INTERNATIONAL
    tournament.save(update_fields=["approval_mode"])
    judge = permission_role(tournament, "rescue.judge")
    aid = RoleFactory(tournament=tournament, name="First aid")
    approver = _login(loc_member(tournament))
    person = _accepted(tournament)

    _save(approver, tournament, NONE, person, group=line.pk)
    person.refresh_from_db()
    assert (person.group_league, person.league_type) == (line, "rescue")
    _save(approver, tournament, line.pk, person, roles=[judge.pk], group=line.pk)
    assert _roles(person) == {judge.name}
    committee = permission_role(tournament, "rescue.committee")
    _save(approver, tournament, line.pk, person, roles=[judge.pk, committee.pk], group=line.pk)
    assert _roles(person) == {judge.name}

    general = _accepted(tournament, general_volunteer=True)
    _save(approver, tournament, GENERAL, general, roles=[aid.pk], group=GENERAL)
    assert _roles(general) == {"First aid"}

    # Without a host region they read the applications, but place nobody and give no role.
    noter = _login(loc_member(tournament, region=""))
    assert noter.get(_url(tournament)).status_code == 403
    listed = noter.get(reverse("tournament:applications", kwargs={"slug": tournament.slug}))
    assert listed.status_code == 200 and _url(tournament) not in listed.content.decode()


@pytest.mark.django_db
def test_only_an_organizer_changes_their_own_row(host, host_client, tournament, line):
    tournament.approval_mode = ApprovalMode.INTERNATIONAL
    tournament.save(update_fields=["approval_mode"])
    judge = permission_role(tournament, "rescue.judge")
    chair, member = UserFactory(), loc_member(tournament)
    give_permission(chair, tournament, "rescue.committee")
    for user in (chair, member, host):
        person, _ = Person.objects.get_or_create(
            tournament=tournament, user=user, defaults={"status": S.APPROVED}
        )
        person.group_league = line
        person.save(update_fields=["group_league"])
        client, before = _login(user), _roles(person)
        row = next(
            row
            for row in client.get(_url(tournament, line.pk)).context["rows"]
            if row["person"] == person
        )
        picks = {"roles": [judge.pk], "group": GENERAL}
        response = _save(client, tournament, line.pk, person, **picks)
        person.refresh_from_db()
        if user == host:
            assert (row["own"], response.status_code) == (False, 302)
            assert person.general_volunteer and judge.name in _roles(person)
        else:
            assert (row["own"], row["roles"], response.status_code) == (True, [], 403)
            assert (person.group_league, _roles(person)) == (line, before)


@pytest.mark.django_db
def test_one_save_keeps_every_row_and_refuses_all_when_a_changed_row_is_out_of_date(
    host_client, tournament, line, mailoutbox, django_capture_on_commit_callbacks
):
    judge = RoleFactory(tournament=tournament, name="Line judge", league=line, sport="rescue")
    aid = RoleFactory(tournament=tournament, name="First aid")
    ada, ben, cy = (
        _accepted(tournament, group_league=line, email=f"{name}@example.test") for name in "abc"
    )
    page = _page(host_client, tournament, line.pk)
    RoleAssignment.objects.create(person=ben, role=aid)  # someone else's save meanwhile
    both = page | {f"roles-{ada.pk}": [judge.pk, aid.pk], f"roles-{ben.pk}": [judge.pk]}

    refused = host_client.post(_url(tournament, line.pk), both)

    assert refused.status_code == 409
    assert (_roles(ada), _roles(ben)) == (set(), {"First aid"})
    ticked = {row["person"]: set(row["ticked"]) for row in refused.context["rows"]}
    assert ticked[ada] == {str(judge.pk), str(aid.pk)} and ticked[ben] == {str(judge.pk)}

    # A row nobody touched here does not stand in the way, and keeps the other's change.
    ours = page | {f"roles-{ada.pk}": [judge.pk, aid.pk], f"roles-{cy.pk}": [aid.pk]}
    with django_capture_on_commit_callbacks(execute=True):
        assert host_client.post(_url(tournament, line.pk), ours).status_code == 302
    assert [_roles(who) for who in (ada, ben, cy)] == [
        {"Line judge", "First aid"},
        {"First aid"},
        {"First aid"},
    ]
    told = sorted(to for mail in mailoutbox for to in mail.to)
    assert told == ["a@example.test", "c@example.test"], "one message each"


@pytest.mark.django_db
def test_the_ticked_volunteers_get_one_role_on_top_of_their_own(host_client, tournament, line):
    judge = RoleFactory(tournament=tournament, name="Line judge", league=line, sport="rescue")
    aid = RoleFactory(tournament=tournament, name="First aid")
    ada, ben, cy = (_accepted(tournament, group_league=line) for _ in range(3))
    RoleAssignment.objects.create(person=ada, role=aid)
    data = _page(host_client, tournament, line.pk) | {
        "action": "give",
        "volunteers": [ada.pk, ben.pk],
        f"roles-{cy.pk}": [aid.pk],
    }

    assert host_client.post(_url(tournament, line.pk), data).status_code == 400
    assert _roles(cy) == set(), "no role was picked, so nothing is saved"
    host_client.post(_url(tournament, line.pk), data | {"give_role": judge.pk})

    assert [_roles(who) for who in (ada, ben, cy)] == [
        {"First aid", "Line judge"},
        {"Line judge"},
        {"First aid"},
    ]


@pytest.mark.django_db
def test_a_reviewer_role_is_not_taken_away_here(host_client, tournament, line):
    """Its reviews would go with it: Everyone says so first."""
    reviewer = tournament.roles.get(permission="rescue.reviewer")
    person = _accepted(tournament, group_league=line)
    _save(host_client, tournament, line.pk, person, roles=[reviewer.pk], group=line.pk)
    _save(host_client, tournament, line.pk, person, group=line.pk)
    assert _roles(person) == {reviewer.name}


@pytest.mark.django_db
def test_an_approver_reads_the_league_first_and_the_role_where_roles_are_given(tournament, line):
    """They open no person page, so the dashboard and the Groups page carry the application. The
    Groups page, which gives the roles, says in the row which ones they asked for."""
    tournament.approval_mode = ApprovalMode.INTERNATIONAL
    tournament.save(update_fields=["approval_mode"])
    approver = _login(loc_member(tournament))
    wishes = [{"rank": 1, "role_name": "Line judge", "league": "Rescue Line"}]
    waiting = make_applicant(tournament=tournament, referee=False, region="australia")
    placed = _accepted(tournament, group_league=line)
    for person in (waiting, placed):
        person.preferred_roles = wishes
        person.save(update_fields=["preferred_roles"])
    dashboard = reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
    for url in (dashboard, _url(tournament, line.pk)):
        listed, full = approver.get(url).content.decode().split("data-full-application", 1)
        assert "Rescue Line" in listed and "Line judge" not in listed, url
        assert "Line judge" in full, url
        asked = full.partition("Asked for:")[2].partition("</div>")[0]
        assert ("Line judge" in asked) == (url != dashboard)


@pytest.mark.django_db
@pytest.mark.parametrize("scores", ["rescue.judge", "referee"])
def test_only_a_role_used_signed_in_makes_an_account_for_someone_without_one(
    host_client, tournament, league, line, scores
):
    group = league if scores == "referee" else line
    person = _accepted(tournament, group_league=group, user=None, email="gus@example.test")
    desk = RoleFactory(tournament=tournament, name="Desk")
    _save(host_client, tournament, group.pk, person, roles=[desk.pk])
    person.refresh_from_db()
    assert _roles(person) == {"Desk"} and person.user is None
    role = referee_role(tournament) if scores == "referee" else permission_role(tournament, scores)
    _save(host_client, tournament, group.pk, person, roles=[desk.pk, role.pk])
    person.refresh_from_db()
    assert role.name in _roles(person) and person.user.email == "gus@example.test"
    assert not VolunteerProfile.objects.exists()
