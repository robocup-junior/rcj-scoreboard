"""The Volunteer applications page: three tabs, the decision with its role picker."""

import datetime
import logging
import re
import zoneinfo
from urllib.parse import urlsplit

import pytest
from django.core import mail
from django.core.cache import cache
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from core.models import JoinLink, PendingToast, RoleAssignment
from core.people import applications
from core.people.applications import record_application
from core.people.default_roles import default_roles_for
from core.people.models import REFEREE_WISH, Person
from core.people.service import permission_role, referee_role, set_status, take_referee_roles
from core.scopes import staff_snapshot
from core.tests.factories import (
    LeagueFactory,
    PersonFactory,
    RoleFactory,
    TournamentFactory,
    UserFactory,
    VolunteerEventFactory,
    make_applicant,
)
from core.views import applications as application_views
from documents.models import Reviewer
from soccer.models import Referee
from soccer.tests.factories import RefereeFactory
from tests.helpers import (
    assert_access,
    give_permission,
    held_keys,
    make_caller,
    permission_assignments,
)

pytestmark = pytest.mark.django_db


def _url(name, tournament, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tournament.slug, **kwargs})


def _decide(client, person, **data):
    return client.post(_url("application_decide", person.tournament, pk=person.pk), data)


def _client(user):
    client = Client()
    client.force_login(user)
    return client


def _names(response):
    return {person.full_name for person in response.context["people"]}


def test_tabs_are_separate_urls_and_waiting_is_default(host_client, tournament):
    make_applicant(tournament=tournament, first_name="Wanda", last_name="Waiting")
    make_applicant(tournament=tournament, first_name="Abe", last_name="Approved", status="approved")
    make_applicant(
        tournament=tournament, first_name="Dora", last_name="Declined", status="declined"
    )
    # Added by an organizer, never applied: not an application.
    make_applicant(
        tournament=tournament,
        first_name="Hal",
        last_name="Added",
        status="approved",
        applied_at=None,
    )
    make_applicant(first_name="Olga", last_name="Elsewhere")

    waiting = host_client.get(_url("applications", tournament))
    assert waiting.status_code == 200
    assert _names(waiting) == {"Wanda Waiting"}
    tabs = waiting.context["tabs"]
    assert [(tab["label"], tab["url"], tab["active"]) for tab in tabs] == [
        ("Waiting for approval", _url("applications", tournament), True),
        ("Approved", _url("applications_approved", tournament), False),
        ("Declined", _url("applications_declined", tournament), False),
        ("Settings", _url("applications_settings", tournament), False),
    ]
    html = waiting.content.decode()
    assert f'href="{_url("applications_declined", tournament)}"' in html
    assert _names(host_client.get(_url("applications_approved", tournament))) == {"Abe Approved"}
    assert _names(host_client.get(_url("applications_declined", tournament))) == {"Dora Declined"}


def test_approve_assigns_picked_roles_in_one_step(host_client, host, tournament):
    helper = RoleFactory(tournament=tournament, name="Helper")
    referee = referee_role(tournament)
    person = make_applicant(
        tournament=tournament, user=UserFactory(email="grace@example.test"), first_name="Grace"
    )
    person.preferred_roles = [
        {"rank": 1, "role_name": "Helper", "league": None},
        {"rank": 2, "role_name": "Volunteer", "league": None},
    ]
    person.save(update_fields=["preferred_roles"])

    page = host_client.get(_url("applications", tournament))
    [row] = page.context["people"]
    picks = {tick.key: tick for tick in row.role_picks}
    assert picks[str(helper.pk)].checked  # pre-filled with the first wish
    html = page.content.decode()
    assert 'name="roles"' in html and 'name="decision"' in html
    # The roles are a filter-style drop-down in their own column; Approve submits its form.
    assert "Assigned roles" in html and 'data-label="Roles" data-empty="none"' in html
    form_id = f"application-{person.pk}-role-form"
    assert f'id="{form_id}"' in html and f'form="{form_id}" name="decision"' in html
    assert re.search(rf'name="roles" value="{helper.pk}"[^>]*checked', html)

    response = _decide(
        host_client, person, decision="approve", roles=[helper.pk, referee.pk], roles_shown="1"
    )
    assert response.status_code == 302
    person.refresh_from_db()
    assert (person.status, person.decided_by) == ("approved", host)
    assert person.decided_at is not None
    assert set(RoleAssignment.objects.filter(person=person).values_list("role", flat=True)) == {
        helper.pk,
        referee.pk,
    }
    to_them = [m for m in mail.outbox if m.to == ["grace@example.test"]]
    # The approval mail and one mail naming every new role (Ruling W).
    assert len(to_them) == 2
    [grant] = [m for m in to_them if m.subject == f"Your roles at {tournament.name}"]
    assert "Helper" in grant.body and referee.name in grant.body


def test_link_roles_are_preticked_whatever_the_wishes_which_only_add(host_client, tournament):
    helper = RoleFactory(tournament=tournament, name="Helper")
    inspector = permission_role(tournament, "soccer.inspector")
    link = JoinLink.create_for(tournament, label="Inspectors", roles=[inspector])
    record_application(
        tournament, UserFactory(), first_name="A", last_name="B", wishes=[helper], join_link=link
    )
    page = host_client.get(_url("applications", tournament))
    [row] = page.context["people"]
    assert {tick.key for tick in row.role_picks if tick.checked} == {
        str(inspector.pk),
        str(helper.pk),
    }


def _apply(tournament, last_name, *roles, user=None):
    """An application as the volunteer form records it: wishes for ``roles``, best first (a
    built-in role or the referee role is a wish of no league)."""
    return record_application(
        tournament,
        user or UserFactory(),
        first_name="Ada",
        last_name=last_name,
        wishes=list(roles),
    )


def test_committee_decides_only_own_sport_wishes(tournament):
    # The committee rule alone: with the peer switches on, every committee member also decides
    # as a peer (Ruling P), on the dashboard (TestPageScope).
    tournament.volunteers_may_decide_requests = False
    tournament.save()
    mine = _apply(tournament, "Soccerfan", referee_role(tournament))
    theirs = _apply(tournament, "Rescuefan", permission_role(tournament, "rescue.judge"))
    chair = _client(make_caller("soccer.committee", tournament))
    page = chair.get(_url("applications", tournament))
    assert page.status_code == 200
    assert [p.pk for p in page.context["people"]] == [mine.pk]
    assert page.context["nav_application_count"] == 1
    [row] = page.context["people"]
    offered = {int(tick.key) for tick in row.role_picks}
    rescue_judge = permission_role(tournament, "rescue.judge")
    committee = permission_role(tournament, "soccer.committee")
    assert rescue_judge.pk not in offered and committee.pk not in offered

    assert _decide(chair, theirs, decision="approve").status_code == 403
    theirs.refresh_from_db()
    assert theirs.status == "applied"

    # Forged: a role of another sport and a committee role are never given.
    _decide(
        chair,
        mine,
        decision="approve",
        roles_shown="1",
        roles=[rescue_judge.pk, committee.pk, referee_role(tournament).pk],
    )
    mine.refresh_from_db()
    assert mine.status == "approved"
    given = set(RoleAssignment.objects.filter(person=mine).values_list("role", flat=True))
    assert given == {referee_role(tournament).pk}


class TestPageScope:
    """With the volunteers' switch at its default (on) and wishes as the volunteer form stores
    them: Volunteer applications, its badge and the dashboard list what a committee member
    decides for their sport; holding a soccer role, they decide no other sport as a volunteer
    either (Ruling AW)."""

    @pytest.fixture
    def rescue(self, tournament):
        assert tournament.volunteers_may_decide_requests
        judge = permission_role(tournament, "rescue.judge")
        approved = _apply(tournament, "Rescueapproved", judge)
        set_status(approved, Person.Status.APPROVED, by=None)
        approved.wishes_changed_at = timezone.now()  # changed wishes wait on the Approved tab
        approved.save(update_fields=["wishes_changed_at"])
        declined = _apply(tournament, "Rescuedeclined", judge)
        set_status(declined, Person.Status.DECLINED, by=None)
        return {
            "waiting": _apply(tournament, "Rescuewaiting", judge),
            "approved": approved,
            "declined": declined,
        }

    @pytest.fixture
    def soccer(self, tournament):
        return _apply(tournament, "Soccerfan", referee_role(tournament))

    @pytest.fixture
    def chair(self, tournament):
        return make_caller("soccer.committee", tournament)

    def test_the_page_never_lists_another_sport_s_application(
        self, tournament, rescue, soccer, chair
    ):
        client = _client(chair)
        for name in ("applications", "applications_approved", "applications_declined"):
            page = client.get(_url(name, tournament))
            assert page.status_code == 200
            listed = {person.pk for person in page.context["people"]}
            assert not listed & {person.pk for person in rescue.values()}, name
        waiting = client.get(_url("applications", tournament))
        assert [person.pk for person in waiting.context["people"]] == [soccer.pk]
        assert waiting.context["changed_count"] == 0
        assert "Rescuewaiting" not in waiting.content.decode()

    def test_the_badge_counts_what_the_page_lists(self, tournament, rescue, soccer, chair):
        page = _client(chair).get(_url("applications", tournament))
        assert page.context["nav_application_count"] == len(page.context["people"]) == 1

    def test_another_sport_s_application_is_not_theirs_on_the_dashboard_either(
        self, tournament, rescue, soccer, chair
    ):
        client = _client(chair)
        page = client.get(_url("dashboard", tournament))
        assert [person.pk for person in page.context["decidable_requests"]] == [soccer.pk]
        assert _decide(client, rescue["waiting"], decision="approve").status_code == 403
        rescue["waiting"].refresh_from_db()
        assert rescue["waiting"].status == "applied"

    def test_the_page_and_badge_leave_out_the_viewer_s_own_application(
        self, tournament, soccer, chair
    ):
        own = tournament.people.get(user=chair)
        own.add_wishes([{"role_name": REFEREE_WISH, "league": None}])
        own.wishes_changed_at = timezone.now()
        own.save(update_fields=["preferred_roles", "wishes_changed_at"])
        other = _apply(tournament, "Otherref", referee_role(tournament))
        set_status(other, Person.Status.APPROVED, by=None)
        other.wishes_changed_at = timezone.now()
        other.save(update_fields=["wishes_changed_at"])

        client = _client(chair)
        approved = client.get(_url("applications_approved", tournament))
        assert [person.pk for person in approved.context["people"]] == [other.pk]
        assert approved.context["changed_count"] == 1
        # The waiting soccer application and the other's changed wishes; never their own.
        assert approved.context["nav_application_count"] == 2

    def test_the_dashboard_asks_for_their_volunteer_sports_once_per_list(
        self, tournament, rescue, chair, monkeypatch
    ):
        _apply(tournament, "Rescuetwo", permission_role(tournament, "rescue.judge"))
        calls = []
        real = applications.peer_sports
        monkeypatch.setattr(
            applications, "peer_sports", lambda *args: calls.append(args) or real(*args)
        )
        page = _client(chair).get(_url("dashboard", tournament))
        assert page.context["decidable_requests"] == []
        assert len(calls) == 2  # once for the list, once for the sidebar badge


class TestWishedSports:
    """A wish for a role of no league belongs to the role's sport (I1)."""

    def _listed(self, tournament, committee):
        page = _client(make_caller(committee, tournament)).get(_url("applications", tournament))
        return {person.last_name for person in page.context["people"]}

    def test_each_committee_lists_the_wishes_of_its_sport(self, tournament):
        _apply(tournament, "Judge", permission_role(tournament, "rescue.judge"))
        _apply(tournament, "Whistle", referee_role(tournament))
        _apply(tournament, "Keeper", permission_role(tournament, "soccer.inspector"))
        assert self._listed(tournament, "rescue.committee") == {"Judge"}
        assert self._listed(tournament, "soccer.committee") == {"Whistle", "Keeper"}

    def test_wishes_only_for_roles_of_no_sport_are_the_organizers(self, host_client, tournament):
        """Ruling AM: no committee decides them, the organizers do."""
        _apply(tournament, "Helper", RoleFactory(tournament=tournament, name="Helper"))
        assert self._listed(tournament, "rescue.committee") == set()
        assert self._listed(tournament, "soccer.committee") == set()
        assert _names(host_client.get(_url("applications", tournament))) == {"Ada Helper"}

    def test_a_role_of_no_sport_beside_a_rescue_role_stays_with_rescue(self, tournament):
        helper = RoleFactory(tournament=tournament, name="Helper")
        _apply(tournament, "Mixed", permission_role(tournament, "rescue.judge"), helper)
        assert self._listed(tournament, "rescue.committee") == {"Mixed"}
        assert self._listed(tournament, "soccer.committee") == set()

    def test_no_wishes_and_no_link_discipline_go_to_every_committee(self, tournament):
        make_applicant(tournament=tournament, last_name="Open", referee=False)
        assert self._listed(tournament, "rescue.committee") == {"Open"}
        assert self._listed(tournament, "soccer.committee") == {"Open"}

    def test_approval_gives_the_sport_of_a_role_wish(self, host_client, tournament):
        person = _apply(tournament, "Judge", permission_role(tournament, "rescue.judge"))
        _decide(host_client, person, decision="approve", roles_shown="1")
        person.refresh_from_db()
        assert (person.status, person.discipline_list) == ("approved", ["rescue"])

    def test_the_sport_filter_reads_role_wishes(self, host_client, tournament):
        _apply(tournament, "Judge", permission_role(tournament, "rescue.judge"))
        _apply(tournament, "Whistle", referee_role(tournament))
        page = host_client.get(_url("applications", tournament), {"sport": "rescue"})
        assert _names(page) == {"Ada Judge"}


def test_a_referee_wish_naming_no_league_makes_them_a_referee_of_every_soccer_league(
    host_client, tournament
):
    """I2: as giving the referee role on Everyone does."""
    soccer = {
        LeagueFactory(tournament=tournament, league_type="soccer", abbrev="SO1").pk,
        LeagueFactory(tournament=tournament, league_type="soccer", abbrev="SO2").pk,
    }
    LeagueFactory(tournament=tournament, league_type="rescue", abbrev="RES")
    role = referee_role(tournament)
    person = _apply(tournament, "Whistle", role)

    _decide(host_client, person, decision="approve", roles_shown="1", roles=[role.pk])

    referee = Referee.objects.get(person=person)
    rows = set(referee.league_eligibilities.values_list("league_id", "wants"))
    assert rows == {(pk, True) for pk in soccer}


@pytest.mark.parametrize("decision", ["approve", "decline"])
def test_deciding_an_applicant_whose_account_was_deleted_mails_their_email(
    host_client, tournament, decision
):
    """I5: the decision is saved and said by mail; there is no account for a toast."""
    person = make_applicant(tournament=tournament, user=UserFactory(email="gone@example.test"))
    person.user.delete()
    person.refresh_from_db()
    assert person.user_id is None

    response = _decide(host_client, person, decision=decision)

    assert response.status_code == 302
    person.refresh_from_db()
    assert person.status == ("approved" if decision == "approve" else "declined")
    assert not PendingToast.objects.exists()
    assert any(m.to == ["gone@example.test"] for m in mail.outbox)


def test_saved_filter_never_hides_status(host_client, tournament):
    rescue = LeagueFactory(tournament=tournament, league_type="rescue", abbrev="RES")
    day = tournament.start_date.isoformat()
    make_applicant(tournament=tournament, first_name="Ada", last_name="Waiting", leagues=[rescue])
    declined = make_applicant(
        tournament=tournament, first_name="Ada", last_name="Declined", status="declined"
    )
    make_applicant(tournament=tournament, first_name="Bob", last_name="Declined", status="declined")
    declined.days_available = [day]
    declined.save(update_fields=["days_available"])

    filtered = host_client.get(_url("applications", tournament), {"q": "Ada", "sport": "rescue"})
    assert _names(filtered) == {"Ada Waiting"}
    assert "1 of 1 application" in filtered.content.decode()

    # The saved filter comes back on the other tab, and the tab still chooses the status.
    restored = host_client.get(_url("applications_declined", tournament))
    assert restored.context["state"].restored
    assert _names(restored) == set()  # nobody declined wishes for a rescue league
    by_name = host_client.get(_url("applications_declined", tournament), {"q": "Ada"})
    assert _names(by_name) == {"Ada Declined"}
    by_day = host_client.get(_url("applications_declined", tournament), {"day": day})
    assert _names(by_day) == {"Ada Declined"}
    cleared = host_client.get(_url("applications", tournament), {"clear": "1"})
    assert _names(cleared) == {"Ada Waiting"}


def test_filter_by_wished_role(host_client, tournament):
    RoleFactory(tournament=tournament, name="Helper")
    helper = make_applicant(tournament=tournament, last_name="Helper")
    helper.preferred_roles = [{"rank": 1, "role_name": "Helper", "league": None}]
    helper.save(update_fields=["preferred_roles"])
    make_applicant(tournament=tournament, last_name="Referee")
    response = host_client.get(_url("applications", tournament), {"role": "Helper"})
    assert _names(response) == {"Ada Helper"}


def test_filter_pick_lists_match_any_picked_value(host_client, tournament):
    for name in ("Helper", "Runner", "Driver"):
        RoleFactory(tournament=tournament, name=name)
    for name in ("Helper", "Runner", "Driver"):
        person = make_applicant(tournament=tournament, last_name=name)
        person.preferred_roles = [{"rank": 1, "role_name": name, "league": None}]
        person.save(update_fields=["preferred_roles"])
    response = host_client.get(_url("applications", tournament), {"role": ["Helper", "Runner"]})
    assert _names(response) == {"Ada Helper", "Ada Runner"}
    assert "data-picklist" in response.content.decode()


class TestWishesChanged:
    """Ruling G: an approved person who sends new wishes or follows another join link stays
    approved; the change waits on the Approved tab, counted in the badge."""

    @pytest.fixture
    def changed(self, tournament, host):
        user = UserFactory(email="grace@example.test")
        decided = timezone.now() - datetime.timedelta(days=1)
        person = make_applicant(
            tournament=tournament,
            user=user,
            first_name="Grace",
            last_name="Hopper",
            status="approved",
            applied_at=decided,
            decided_at=decided,
            decided_by=host,
        )
        link = JoinLink.objects.create(
            tournament=tournament, label="Inspectors", code="INSP2345", created_by=host
        )
        link.roles.set([permission_role(tournament, "soccer.inspector")])
        record_application(
            tournament,
            user,
            first_name="Grace",
            last_name="Hopper",
            leagues=[],
            referee=False,
            join_link=link,
        )
        person.refresh_from_db()
        return person

    def test_marked_on_the_approved_tab_with_the_link_roles_requested(
        self, host_client, tournament, changed
    ):
        page = host_client.get(_url("applications_approved", tournament))
        [row] = page.context["people"]
        assert row.wishes_changed
        inspector = permission_role(tournament, "soccer.inspector")
        picks = {tick.key: tick for tick in row.role_picks}
        assert picks[str(inspector.pk)].checked
        html = page.content.decode()
        assert "Wishes changed" in html and "Inspectors" in html
        assert page.context["nav_application_count"] == 1
        assert changed.status == "approved"

    def test_saving_gives_the_roles_once_and_clears_the_marker(
        self, host_client, host, tournament, changed
    ):
        inspector = permission_role(tournament, "soccer.inspector")
        response = _decide(
            host_client, changed, decision="approve", roles_shown="1", roles=[inspector.pk]
        )
        assert response["Location"] == _url("applications_approved", tournament)
        changed.refresh_from_db()
        assert changed.status == "approved"
        assert RoleAssignment.objects.filter(person=changed, role=inspector).exists()
        assert [m.subject for m in mail.outbox] == [
            f"You are now {inspector.label} at {tournament.name}"
        ]
        page = host_client.get(_url("applications_approved", tournament))
        [row] = page.context["people"]
        assert not row.wishes_changed
        assert page.context["nav_application_count"] == 0

    def test_an_auto_approve_link_leaves_nothing_to_decide(self, rf, tournament, host):
        from core.views.volunteer_form import approve_without_decider

        user = UserFactory()
        make_applicant(tournament=tournament, user=user, status="approved")
        link = JoinLink.objects.create(
            tournament=tournament, label="Now", code="AUTO2345", created_by=host, auto_approve=True
        )
        link.roles.set([permission_role(tournament, "soccer.inspector")])
        request = rf.post("/")
        request.user = user
        approve_without_decider(request, link, "Ada", "Lovelace", [], [], referee=False)
        person = tournament.people.get(user=user)
        assert person.status == "approved"
        assert person.wishes_changed_at is None  # nothing waits on the Approved tab

    def test_an_organizer_added_person_following_a_waiting_link_is_a_change(
        self, client_for, public_tournament, host
    ):
        user = UserFactory()
        added = PersonFactory(tournament=public_tournament, user=user, email=user.email)
        assert (added.status, added.applied_at) == ("approved", None)
        link = JoinLink.objects.create(
            tournament=public_tournament, label="Helpers", code="HELP2345", created_by=host
        )
        link.roles.set([permission_role(public_tournament, "soccer.inspector")])
        record_application(
            public_tournament,
            user,
            first_name="A",
            last_name="B",
            leagues=[],
            referee=False,
            join_link=link,
        )
        added.refresh_from_db()
        assert (added.status, added.applied_at) == ("approved", None)
        # Their own status page does not claim a decision on no date.
        html = _client(user).get(_form_url(public_tournament)).content.decode()
        assert "approved your request on" not in html
        host_client = client_for("host")
        waiting = host_client.get(_url("applications", public_tournament))
        assert waiting.context["people"] == []
        assert "1 approved person changed their wishes" in waiting.content.decode()
        approved = host_client.get(_url("applications_approved", public_tournament))
        [row] = approved.context["people"]
        assert row.pk == added.pk and row.wishes_changed
        labels = [tab["label"] for tab in approved.context["tabs"]]
        assert labels[1] == "Approved (1 changed)"

    def test_a_forged_post_on_changed_wishes_gives_only_what_was_offered(self, tournament, changed):
        peer = make_caller("soccer.inspector", tournament)  # an approved person: a peer
        inspector = permission_role(tournament, "soccer.inspector")
        forged = [
            inspector.pk,
            permission_role(tournament, "soccer.committee").pk,
            referee_role(tournament).pk,
        ]
        _decide(_client(peer), changed, decision="approve", roles_shown="1", roles=forged)
        given = set(RoleAssignment.objects.filter(person=changed).values_list("role", flat=True))
        # Only the role the peer holds: no committee role, nor the referee role they cannot give.
        assert given == {inspector.pk}
        changed.refresh_from_db()
        assert changed.wishes_changed_at is None

    def test_an_unchanged_approved_person_is_not_decided_again(self, host_client, tournament):
        person = make_applicant(tournament=tournament, status="approved")
        person.decided_at = timezone.now()
        person.save(update_fields=["decided_at"])
        _decide(host_client, person, decision="approve")
        assert not RoleAssignment.objects.filter(person=person).exists()
        assert not mail.outbox

    def test_a_declined_person_cannot_be_approved(self, host_client, tournament):
        person = make_applicant(tournament=tournament, status="declined")
        _decide(host_client, person, decision="approve")
        person.refresh_from_db()
        assert person.status == "declined"


# -- moved from test_volunteer_request_views.py -------------------------------------------


def _decide_url(req):
    return reverse(
        "tournament:application_decide", kwargs={"slug": req.tournament.slug, "pk": req.pk}
    )


def _approval_mails():
    return [m for m in mail.outbox if m.subject.startswith("You are a referee at")]


def _form_url(tournament):
    return _url("volunteer_form", tournament)


class TestDecide:
    @pytest.fixture
    def req(self, tournament):
        return make_applicant(
            tournament=tournament,
            user=UserFactory(email="grace@example.test"),
            first_name="Grace",
            last_name="Hopper",
        )

    def test_deciders_only_and_post_only(self, client_for, tournament, req):
        url = _decide_url(req)
        assert_access(
            client_for,
            url,
            method="post",
            data={"decision": "decline"},
            anon="login",
            viewer=404,
            referee=403,  # a referee decides only holding a role of the sport (Ruling AW)
            scorer=302,  # the results desk holds the Soccer committee, which decides soccer
            host=302,
            region_admin=302,
        )
        assert client_for("host").get(url).status_code == 405

    def test_a_foreign_request_404s(self, host_client, tournament):
        foreign = make_applicant()
        url = reverse(
            "tournament:application_decide",
            kwargs={"slug": tournament.slug, "pk": foreign.pk},
        )
        assert host_client.post(url, {"decision": "approve"}).status_code == 404
        foreign.refresh_from_db()
        assert foreign.status == "applied"

    def test_an_unknown_action_changes_nothing(self, host_client, req):
        response = host_client.post(_decide_url(req), {"decision": "maybe"})
        assert response["Location"] == reverse(
            "tournament:applications", kwargs={"slug": req.tournament.slug}
        )
        req.refresh_from_db()
        assert req.status == "applied"

    def test_approve_gives_availability_only_on_the_days_they_can_help(
        self, host_client, tournament, req
    ):
        tournament.day_starts_at, tournament.day_ends_at = datetime.time(9), datetime.time(17)
        tournament.save(update_fields=["day_starts_at", "day_ends_at"])
        ir = LeagueFactory(tournament=tournament, abbrev="IR")
        req.set_referee_wishes([ir])
        req.days_available = [tournament.start_date.isoformat()]
        req.save()

        host_client.post(_decide_url(req), {"decision": "approve"})

        referee = Referee.objects.get(tournament=tournament, person__user=req.user)
        tz = zoneinfo.ZoneInfo(tournament.timezone)
        days = [w.starts_at.astimezone(tz).date() for w in referee.availability.all()]
        assert days == [tournament.start_date]

    def test_approve_enlists_the_requester(self, host_client, host, tournament, req):
        tournament.day_starts_at, tournament.day_ends_at = datetime.time(9), datetime.time(17)
        tournament.save(update_fields=["day_starts_at", "day_ends_at"])
        ir = LeagueFactory(tournament=tournament, abbrev="IR")
        LeagueFactory(tournament=tournament, abbrev="VIS")
        req.set_referee_wishes([ir])
        req.save()
        response = host_client.post(_decide_url(req), {"decision": "approve"})
        assert response["Location"] == reverse(
            "tournament:applications", kwargs={"slug": tournament.slug}
        )

        req.refresh_from_db()
        assert (req.status, req.decided_by) == ("approved", host)
        assert req.decided_at is not None
        referee = Referee.objects.get(tournament=tournament, person__user=req.user)
        person = referee.person
        assert (person.first_name, person.last_name, referee.active) == ("Grace", "Hopper", True)
        assert list(referee.league_eligibilities.values_list("league_id", flat=True)) == [ir.pk]
        tz = zoneinfo.ZoneInfo(tournament.timezone)
        windows = referee.availability.order_by("starts_at")
        assert [
            (w.starts_at.astimezone(tz).hour, w.ends_at.astimezone(tz).hour) for w in windows
        ] == [(9, 17)] * 3

        toast = PendingToast.objects.get(recipient=req.user)
        assert toast.level == "success"
        assert toast.text == f"You are now a referee at {tournament.name}."
        [message] = _approval_mails()
        assert message.to == ["grace@example.test"]
        assert message.subject == f"You are a referee at {tournament.name}"
        assert f"http://testserver{_url('my_matches', tournament)}" in message.body

    def test_approving_keeps_an_existing_staff_grant(self, host_client, tournament, req):

        RoleAssignment.objects.create(
            person=req, role=permission_role(tournament, "soccer.inspector")
        )
        host_client.post(_decide_url(req), {"decision": "approve"})
        assert Referee.objects.filter(tournament=tournament, person__user=req.user).exists()
        assert permission_assignments(tournament, req.user, "soccer.inspector").count() == 1

    def test_approving_an_existing_referee_just_marks_it_approved(
        self, host_client, tournament, req
    ):
        """E.g. they used the join link, or a host linked them, while the request waited."""
        LeagueFactory(tournament=tournament)
        req.set_referee_wishes([LeagueFactory(tournament=tournament)])
        req.save()
        referee = RefereeFactory(tournament=tournament, person=req)
        host_client.post(_decide_url(req), {"decision": "approve"})
        req.refresh_from_db()
        assert req.status == "approved"
        assert list(Referee.objects.filter(person__user=req.user)) == [referee]
        referee.refresh_from_db()
        assert not referee.league_eligibilities.exists()
        assert len(_approval_mails()) == 1

    def test_a_double_click_approves_once(self, host_client, tournament, req):
        host_client.post(_decide_url(req), {"decision": "approve"})
        response = host_client.post(_decide_url(req), {"decision": "approve"}, follow=True)
        assert b"was already decided" in response.content
        assert Referee.objects.filter(person__user=req.user).count() == 1
        assert len(_approval_mails()) == 1
        assert PendingToast.objects.filter(recipient=req.user).count() == 1

    def test_a_denied_request_cannot_be_approved(self, host_client, tournament, req):
        host_client.post(_decide_url(req), {"decision": "decline"})
        host_client.post(_decide_url(req), {"decision": "approve"})
        req.refresh_from_db()
        assert req.status == "declined"
        assert not Referee.objects.exists()

    def test_approval_is_one_transaction(self, host_client, tournament, req, monkeypatch):
        def fail(referee, leagues, **kwargs):
            raise RuntimeError("boom")

        monkeypatch.setattr("soccer.models.referee.fill_availability_from_time_window", fail)
        with pytest.raises(RuntimeError):
            host_client.post(_decide_url(req), {"decision": "approve"})
        req.refresh_from_db()
        assert req.status == "applied"
        assert not Referee.objects.exists()
        assert not mail.outbox

    def test_deny_creates_nothing_and_tells_the_requester(self, host_client, host, tournament, req):
        response = host_client.post(_decide_url(req), {"decision": "decline"})
        assert response["Location"] == reverse(
            "tournament:applications", kwargs={"slug": tournament.slug}
        )
        req.refresh_from_db()
        assert (req.status, req.decided_by) == ("declined", host)
        assert req.decided_at is not None
        assert not Referee.objects.exists()
        assert not RoleAssignment.objects.filter(person=req).exists()
        assert PendingToast.objects.get(recipient=req.user).level == "warning"
        [message] = mail.outbox
        assert message.to == ["grace@example.test"]
        assert "declined" in message.subject

    def test_the_denial_email_invites_a_new_request(self, host_client, public_tournament):
        req = make_applicant(
            tournament=public_tournament, user=UserFactory(email="grace@example.test")
        )
        host_client.post(_decide_url(req), {"decision": "decline"})
        [message] = mail.outbox
        assert "send a new request" in message.body
        assert f"http://testserver{_form_url(public_tournament)}" in message.body

    def test_the_denial_email_has_no_link_once_requests_are_closed(
        self, host_client, public_tournament
    ):
        req = make_applicant(
            tournament=public_tournament, user=UserFactory(email="grace@example.test")
        )
        public_tournament.accept_volunteer_requests = False
        public_tournament.save()
        host_client.post(_decide_url(req), {"decision": "decline"})
        [message] = mail.outbox
        assert "send a new request" not in message.body
        assert _form_url(public_tournament) not in message.body
        assert "Contact the organizers" in message.body

    @pytest.mark.parametrize(
        ("decision", "toast", "inline"),
        [
            ("decline", "was declined.", "declined your request"),
            ("approve", "You are now a referee", "approved your request"),
        ],
    )
    def test_the_status_page_shows_the_decision_once(
        self, host_client, public_tournament, decision, toast, inline
    ):
        user = UserFactory()
        req = make_applicant(tournament=public_tournament, user=user)
        host_client.post(_decide_url(req), {"decision": decision})
        requester = Client()
        requester.force_login(user)
        html = requester.get(_form_url(public_tournament)).content.decode()
        assert inline in html
        assert toast not in html
        # Consumed by the page, so it does not pop up on the next one either.
        assert toast not in requester.get(reverse("core:home")).content.decode()

    def test_the_decision_toast_still_shows_on_other_pages(self, host_client, public_tournament):
        user = UserFactory()
        req = make_applicant(tournament=public_tournament, user=user)
        host_client.post(_decide_url(req), {"decision": "decline"})
        requester = Client()
        requester.force_login(user)
        html = requester.get(reverse("core:home")).content.decode()
        assert f"Your request to volunteer at {public_tournament.name} was declined." in html

    def test_after_a_denial_the_user_may_ask_again(self, host_client, public_tournament):
        user = UserFactory()
        req = make_applicant(tournament=public_tournament, user=user)
        host_client.post(_decide_url(req), {"decision": "decline"})
        requester = Client()
        requester.force_login(user)
        requester.post(
            _form_url(public_tournament),
            {
                "first_name": "Grace",
                "last_name": "Hopper",
                f"wish_roles_{referee_role(public_tournament).pk}": "1",
            },
        )
        req.refresh_from_db()
        assert (req.status, req.decided_by, req.decided_at) == ("applied", None, None)

    @pytest.mark.parametrize("decision", ["approve", "decline"])
    def test_a_mail_outage_is_logged_not_raised(
        self, host_client, tournament, req, monkeypatch, caplog, decision
    ):
        def dead_send_mail(**_kwargs):
            raise OSError("simulated outage")

        monkeypatch.setattr(application_views, "send_mail", dead_send_mail)
        with caplog.at_level(logging.WARNING, logger="core.views.applications"):
            response = host_client.post(_decide_url(req), {"decision": decision})
        assert response.status_code == 302
        req.refresh_from_db()
        assert req.status == {"approve": "approved", "decline": "declined"}[decision]
        assert PendingToast.objects.filter(recipient=req.user).exists()
        assert any("simulated outage" in r.getMessage() for r in caplog.records)


class TestHostSection:
    def _html(self, client, tournament):
        return client.get(
            reverse("tournament:applications", kwargs={"slug": tournament.slug})
        ).content.decode()

    def test_hosts_see_pending_requests(self, client_for, tournament):
        ir = LeagueFactory(tournament=tournament, abbrev="IR")
        pending = make_applicant(
            tournament=tournament,
            user=UserFactory(email="pending@example.test"),
            last_name="Pending",
            application_note="Free on Saturday",
            leagues=[ir],
        )
        make_applicant(tournament=tournament, last_name="Decided", status="declined")
        make_applicant(last_name="Elsewhere")
        page = client_for("host").get(_url("applications", tournament))
        html = page.content.decode()
        assert [person.pk for person in page.context["people"]] == [pending.pk]
        assert "Ada Pending" in html and "pending@example.test" in html
        assert "Free on Saturday" in html and ir.name in html
        assert f'action="{_decide_url(pending)}"' in html
        assert 'value="approve"' in html and 'value="decline"' in html
        assert "Decided" not in html and "Elsewhere" not in html

    def test_no_rows_without_pending_requests(self, client_for, tournament):
        assert "Nobody is waiting for approval." in self._html(client_for("host"), tournament)


class TestApprovingMakesAVolunteer:
    """#354: approving an application approves the person (and makes a referee if ticked)."""

    @pytest.fixture
    def pending(self, tournament):
        league = LeagueFactory(tournament=tournament, abbrev="SIR")
        return make_applicant(
            tournament=tournament, user=UserFactory(email="grace@example.test"), leagues=[league]
        )

    def test_a_volunteer_row_and_a_referee_with_the_default_roles(self, host_client, pending):
        host_client.post(_decide_url(pending), {"decision": "approve"})
        volunteer = pending.tournament.people.get(user=pending.user)
        assert (volunteer.status, volunteer.email, volunteer.league_type) == (
            "approved",
            "grace@example.test",
            "soccer",
        )
        assert Referee.objects.filter(
            tournament=pending.tournament, person__user=pending.user
        ).exists()
        keys = held_keys(pending.tournament, pending.user)
        defaults = default_roles_for(pending.tournament, self_added=False)
        # The Referee wish pre-ticks the referee role (Ruling AO); it is no default.
        assert keys == {role.permission for role in defaults}
        assert RoleAssignment.objects.filter(person=pending, role__is_referee=True).exists()

    def test_not_ticking_refereeing_makes_only_the_volunteer(self, host_client, pending):
        pending.set_referee_wishes([], offer=False)
        pending.save()
        host_client.post(_decide_url(pending), {"decision": "approve"})
        assert pending.tournament.people.filter(user=pending.user).exists()
        assert not Referee.objects.filter(person__user=pending.user).exists()

    def test_a_wished_permission_role_is_not_pre_ticked(self, host_client, pending):
        """An applicant cannot pre-tick a permission for the decider: a pickerless approve
        gives a wished permission role only if the tournament's defaults do."""
        tournament = pending.tournament
        tournament.default_roles.clear()
        inspector = permission_role(tournament, "soccer.inspector")
        pending.preferred_roles = [{"rank": 1, "role_name": inspector.name, "league": None}]
        pending.save()
        host_client.post(_decide_url(pending), {"decision": "approve"})
        assert pending.tournament.people.get(user=pending.user).status == "approved"
        assert not RoleAssignment.objects.filter(person=pending, role__permission__gt="").exists()

    def test_a_referee_wish_gives_the_referee_role_with_results_entry(self, host_client, pending):
        """Ruling AO: a Referee wish pre-ticks the referee role: a pickerless approve gives it, and
        it grants no capability (a referee edits only their own matches)."""
        tournament = pending.tournament
        tournament.default_roles.clear()
        host_client.post(_decide_url(pending), {"decision": "approve"})
        assert held_keys(tournament, pending.user) == set()
        assert RoleAssignment.objects.get(person=pending).role == referee_role(tournament)
        referee = Referee.objects.get(person=pending)
        assert referee.active
        assert list(referee.league_eligibilities.values_list("league__abbrev", flat=True)) == [
            "SIR"
        ]
        assert not staff_snapshot(pending.user, tournament).caps(None, "soccer")


class TestWhoMayDecide:
    @pytest.fixture
    def pending(self, tournament):
        soccer = LeagueFactory(tournament=tournament, abbrev="SIR", league_type="soccer")
        return make_applicant(tournament=tournament, leagues=[soccer])

    def _as(self, tournament, role=None, *, volunteer=False):
        user = make_caller(role, tournament) if role else UserFactory()
        if volunteer:
            # A role holder already is an approved person here.
            Person.objects.get_or_create(
                tournament=tournament,
                user=user,
                defaults={"first_name": "V", "last_name": "V", "email": f"v{user.pk}@example.test"},
            )
        client = Client()
        client.force_login(user)
        return client

    @pytest.mark.parametrize(
        ("role", "allowed"),
        [
            ("host", True),
            ("region_admin", True),
            ("soccer.committee", True),
            ("rescue.committee", False),
            ("soccer.inspector", False),
            ("viewer", False),
            ("referee", False),  # no referee switch any more (Ruling AW)
        ],
    )
    def test_roles(self, tournament, pending, role, allowed):
        # Committee scope alone: a role holder is an approved person, so the volunteers'
        # setting would let every one of them decide.
        tournament.volunteers_may_decide_requests = False
        tournament.save(update_fields=["volunteers_may_decide_requests"])
        response = self._as(tournament, role).post(_decide_url(pending), {"decision": "approve"})
        assert response.status_code == (302 if allowed else 404 if role == "viewer" else 403)
        pending.refresh_from_db()
        assert (pending.status == "approved") is allowed

    def test_a_committee_decides_a_request_naming_no_league(self, tournament):
        req = make_applicant(tournament=tournament, referee=False)  # no wishes at all
        client = self._as(tournament, "rescue.committee")
        assert client.post(_decide_url(req), {"decision": "decline"}).status_code == 302

    def test_a_volunteer_of_the_sport_may_decide_while_the_setting_is_on(self, tournament, pending):
        assert tournament.volunteers_may_decide_requests is True
        client = self._as(tournament, "soccer.inspector")
        assert client.post(_decide_url(pending), {"decision": "approve"}).status_code == 302
        pending.refresh_from_db()
        assert pending.status == "approved"

    def test_a_volunteer_without_a_role_of_a_sport_may_not(self, tournament, pending):
        client = self._as(tournament, volunteer=True)
        assert client.post(_decide_url(pending), {"decision": "approve"}).status_code == 403

    def test_not_when_the_setting_is_off(self, tournament, pending):
        tournament.volunteers_may_decide_requests = False
        tournament.save()
        client = self._as(tournament, "soccer.inspector")
        assert client.post(_decide_url(pending), {"decision": "approve"}).status_code == 403
        pending.refresh_from_db()
        assert pending.status == "applied"

    def test_a_volunteer_of_another_tournament_may_not(self, tournament, pending):
        other = TournamentFactory()
        client = self._as(other, volunteer=True)
        # Linked only to another tournament: this private one is a 404 to them.
        assert client.post(_decide_url(pending), {"decision": "approve"}).status_code == 404

    def test_nobody_decides_their_own_request(self, tournament, pending):
        RefereeFactory(tournament=tournament, person=pending)  # referees decide (Q11)
        client = Client()
        client.force_login(pending.user)
        assert client.post(_decide_url(pending), {"decision": "approve"}).status_code == 403

    def test_a_peer_acceptance_follows_the_self_added_setting(self, tournament, pending):
        # The peer holds a role, so there is something to pass on (Q11a).
        peer = self._as(tournament, volunteer=True)
        give_permission(
            Person.objects.get(tournament=tournament, status="approved").user,
            tournament,
            "soccer.inspector",
        )
        peer.post(_decide_url(pending), {"decision": "approve"})
        assert held_keys(tournament, pending.user)
        other = make_applicant(tournament=tournament)
        tournament.default_roles_for_self_added = False
        tournament.save()
        self._as(tournament, "soccer.inspector", volunteer=True).post(
            _decide_url(other), {"decision": "approve"}
        )
        assert not held_keys(tournament, other.user)
        assert tournament.people.filter(user=other.user).exists()  # still a volunteer

    def test_a_peer_grants_only_the_roles_they_hold(self, tournament, pending):
        # V5-1: no committee roles and no roles the approver lacks.
        self._as(tournament, "soccer.inspector", volunteer=True).post(
            _decide_url(pending), {"decision": "approve"}
        )
        roles = held_keys(tournament, pending.user)
        assert roles <= {"soccer.inspector"}
        assert not RoleAssignment.objects.filter(person=pending, role__is_referee=True).exists()

    def test_a_peer_cannot_post_a_role_without_permission_they_do_not_hold(
        self, tournament, pending
    ):
        helper = RoleFactory(tournament=tournament, name="Helper")
        self._as(tournament, "soccer.inspector").post(
            _decide_url(pending), {"decision": "approve", "roles_shown": "1", "roles": [helper.pk]}
        )
        pending.refresh_from_db()
        assert pending.status == "approved"
        assert not RoleAssignment.objects.filter(person=pending).exists()

    def test_approved_without_refereeing_sees_the_approval(self, tournament, pending):
        """A peer who is no referee approves someone who offered to referee: no referee seat,
        and their status page says they are approved (not the form again)."""
        tournament.is_public = True
        tournament.save(update_fields=["is_public"])
        self._as(tournament, "soccer.inspector").post(_decide_url(pending), {"decision": "approve"})
        assert not Referee.objects.filter(person=pending).exists()
        response = _client(pending.user).get(_form_url(tournament))
        html = response.content.decode()
        assert "approved your request" in html and 'name="first_name"' not in html
        assert "You are now a volunteer" in html
        toast = PendingToast.objects.get(recipient=pending.user)
        assert toast.delivered_at is not None

    def test_a_referee_role_given_to_someone_who_did_not_offer_is_mailed(
        self, tournament, host_client
    ):
        req = make_applicant(tournament=tournament, referee=False)
        role = referee_role(tournament)
        _decide(host_client, req, decision="approve", roles_shown="1", roles=[role.pk])
        grants = [
            m for m in mail.outbox if m.subject == f"You are now Referee at {tournament.name}"
        ]
        assert len(grants) == 1

    def test_a_host_acceptance_ignores_the_self_added_setting(
        self, tournament, pending, host_client
    ):
        tournament.default_roles_for_self_added = False
        tournament.save()
        host_client.post(_decide_url(pending), {"decision": "approve"})
        assert held_keys(tournament, pending.user)

    def test_deciders_see_their_requests_on_the_dashboard(self, tournament, pending):
        # Committee scope alone: a role holder is an approved person, so the volunteers'
        # setting would make the rescue committee a peer decider (Ruling P).
        tournament.volunteers_may_decide_requests = False
        tournament.save(update_fields=["volunteers_may_decide_requests"])
        page = self._as(tournament, "soccer.committee").get(
            reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
        )
        assert [r.pk for r in page.context["decidable_requests"]] == [pending.pk]
        page = self._as(tournament, "rescue.committee").get(
            reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
        )
        assert page.context["decidable_requests"] == []


# -- moved from test_volunteer_nonref_approval.py: approving a volunteer who unticked refereeing
# must not claim or require a referee seat.


@pytest.fixture
def approve(public_tournament):
    cache.clear()
    runner = RoleFactory(tournament=public_tournament, name="Runner")
    requester = Client()
    user = UserFactory()
    requester.force_login(user)
    host = Client()
    host.force_login(make_caller("host", public_tournament))
    path = reverse("tournament:volunteer_form", kwargs={"slug": public_tournament.slug})

    def action(referee=False):
        # A wish of the referee role is the offer to referee.
        wish = referee_role(public_tournament) if referee else runner
        data = {
            "first_name": "Grace",
            "last_name": "Hopper",
            f"wish_roles_{wish.pk}": "1",
            "application_note": "Happy to help",
        }
        assert requester.post(path, data).status_code == 302
        request = Person.objects.get(tournament=public_tournament, user=user)
        assert request.offers_to_referee is referee
        decision = reverse(
            "tournament:application_decide",
            kwargs={"slug": public_tournament.slug, "pk": request.pk},
        )
        assert host.post(decision, {"decision": "approve"}).status_code == 302
        request.refresh_from_db()
        assert request.status == "approved"
        assert public_tournament.people.filter(user=user).exists()
        assert public_tournament.referees.filter(person__user=user).exists() is referee
        return requester, request, path

    yield action
    cache.clear()


@pytest.mark.parametrize("referee", [False, True])
def test_approval_status_does_not_offer_another_request(approve, referee):
    requester, request, path = approve(referee)
    response = requester.get(path)
    assert response.status_code == 200
    assert response.context.get("volunteer_request") == request
    assert b"approved your request" in response.content
    assert b'name="first_name"' not in response.content
    if not referee:
        assert b"You are on the\n            referee list" not in response.content


@pytest.mark.parametrize("referee", [False, True])
def test_approval_mail_names_the_actual_role(approve, referee):
    _requester, request, _path = approve(referee)
    message = approval_mail(request)
    toast = PendingToast.objects.get(recipient=request.user)
    assert (
        toast.text
        == f"You are now a {'referee' if referee else 'volunteer'} at {request.tournament.name}."
    )
    if referee:
        assert "referee" in message.subject.lower()
    else:
        assert "volunteer" in message.subject.lower()
        assert "now on its referee list" not in message.body


def approval_mail(request):
    (message,) = [
        row
        for row in mail.outbox
        if row.to == [request.user.email]
        and "Your request to volunteer" in row.body
        and "was approved" in row.body
    ]
    return message


@pytest.mark.parametrize("referee", [False, True])
def test_approval_mail_destination_is_reachable_for_the_actual_role(approve, referee):
    requester, request, _path = approve(referee)
    message = approval_mail(request)
    links = re.findall(r"https?://[^\s]+", message.body)
    assert links
    for link in links:
        url = urlsplit(link)
        assert url.netloc == "testserver"
        assert (
            requester.get(
                url.path + ("?" + url.query if url.query else ""), follow=True
            ).status_code
            == 200
        )


def test_an_approved_former_referee_can_still_request_after_role_removal(approve):
    requester, request, path = approve(True)
    # Their referee role is taken away (their add-on goes inactive): they may offer again.
    take_referee_roles(request)
    assert not request.tournament.referees.get(person__user=request.user).active
    response = requester.get(path)
    assert response.status_code == 200
    assert b'name="first_name"' in response.content


def test_a_former_referee_who_offers_again_waits_on_the_approved_tab(approve):
    requester, request, path = approve(True)
    take_referee_roles(request)
    data = {
        "first_name": "Grace",
        "last_name": "Hopper",
        f"wish_roles_{referee_role(request.tournament).pk}": "1",
    }
    assert requester.post(path, data).status_code == 302
    request.refresh_from_db()
    assert request.status == "approved" and request.wishes_changed_at is not None
    host = Client()
    host.force_login(make_caller("host", request.tournament))
    page = host.get(_url("applications_approved", request.tournament))
    [row] = page.context["people"]
    assert row.pk == request.pk and row.wishes_changed
    assert page.context["nav_application_count"] == 1


def test_an_inactive_referee_who_still_holds_the_role_sees_the_approval(approve):
    requester, request, path = approve(True)
    referee = request.tournament.referees.get(person__user=request.user)
    referee.active = False
    referee.save(update_fields=["active"])
    response = requester.get(path)
    assert b"approved your request" in response.content
    assert b'name="first_name"' not in response.content


@pytest.mark.parametrize("referee", [False, True])
def test_current_approved_member_cannot_create_a_duplicate_request(approve, referee):
    requester, request, path = approve(referee)
    response = requester.post(path, {"first_name": "Again", "last_name": "Again"})
    assert response.status_code == 200
    assert response.context.get("volunteer_request") == request
    assert Person.objects.filter(tournament=request.tournament, user=request.user).count() == 1
    toast = PendingToast.objects.get(recipient=request.user)
    assert toast.delivered_at is not None


def test_an_approved_nonreferee_can_request_after_volunteer_membership_removal(approve):
    requester, request, path = approve(False)
    # Removed as a volunteer: the person goes, and with it the roles approval gave them.
    request.tournament.people.get(user=request.user).delete()
    Reviewer.objects.filter(user=request.user).delete()
    response = requester.get(path)
    assert response.status_code == 200
    assert b'name="first_name"' in response.content
    data = {
        "first_name": "Grace",
        "last_name": "Hopper",
        f"wish_roles_{referee_role(request.tournament).pk}": "1",
    }
    assert requester.post(path, data).status_code == 302
    assert request.tournament.people.filter(user=request.user, status="applied").exists()


COMMITTEES = [key for key, preset in applications.ROLES.items() if preset.committee]


def _committee_roles(tournament):
    return [permission_role(tournament, key) for key in COMMITTEES]


def test_a_fresh_tournament_lists_no_committee_role_as_a_default(tournament):
    assert not any(role.permission in COMMITTEES for role in tournament.default_roles.all())


def test_approving_without_the_picker_grants_no_committee_role(host_client, tournament):
    # An older tournament whose default list still holds the committee roles.
    tournament.default_roles.add(*_committee_roles(tournament))
    person = make_applicant(tournament=tournament)
    _decide(host_client, person, decision="approve")
    person.refresh_from_db()
    assert person.status == "approved"
    assert held_keys(tournament, person.user)  # the other defaults were given
    assert not held_keys(tournament, person.user) & set(COMMITTEES)


def test_the_picker_offers_committee_roles_unticked(host_client, tournament):
    tournament.default_roles.add(*_committee_roles(tournament))
    make_applicant(tournament=tournament)
    [row] = host_client.get(_url("applications", tournament)).context["people"]
    committee_ids = {str(role.pk) for role in _committee_roles(tournament)}
    picks = [tick for tick in row.role_picks if tick.key in committee_ids]
    assert len(picks) == len(COMMITTEES)  # still there to tick by hand
    assert not any(tick.checked for tick in picks)


# -- ranked role picker, language list, Settings tab ------------------------------------


def test_ranked_wishes_and_languages_show_on_the_applications_page(host_client, public_tournament):
    runner = RoleFactory(tournament=public_tournament, name="Runner")
    judge = RoleFactory(tournament=public_tournament, name="Judge")
    applicant = UserFactory()
    response = _client(applicant).post(
        reverse("tournament:volunteer_form", kwargs={"slug": public_tournament.slug}),
        {
            "first_name": "Rana",
            "last_name": "Ranked",
            # Ranked: Judge first, then the referee role, then Runner.
            f"wish_roles_{runner.pk}": "3",
            f"wish_roles_{judge.pk}": "1",
            f"wish_roles_{referee_role(public_tournament).pk}": "2",
            "languages": ["German", "English"],
        },
    )
    assert response.status_code == 302
    person = Person.objects.get(user=applicant)
    assert [wish["role_name"] for wish in person.preferred_roles] == ["Judge", "Referee", "Runner"]
    assert person.languages == "English, German"  # the list's order, comma-separated as before
    row = host_client.get(_url("applications", public_tournament)).content.decode()
    row = row.split('data-label="Wishes"', 1)[1]
    assert row.index("Judge") < row.index("Referee") < row.index("Runner")
    assert "English, German" in row


def test_settings_tab_lists_past_tournaments_for_organizers_only(host_client, tournament):
    VolunteerEventFactory(tournament=tournament, name="German Open", year=2025)
    url = _url("applications_settings", tournament)
    body = host_client.get(url).content.decode()
    assert "German Open" in body and 'name="volunteers_may_decide_requests"' in body
    assert body.count(f'href="{url}"') == 1  # the tab
    assert "Settings" in host_client.get(_url("applications", tournament)).content.decode()
    chair = _client(make_caller("soccer.committee", tournament))
    assert chair.get(url).status_code == 403
    tabs = chair.get(_url("applications", tournament)).content.decode()
    assert f'href="{url}"' not in tabs
    # The Roles page no longer loads them.
    assert "volunteer_events" not in host_client.get(_url("roles", tournament)).context


class TestVolunteersOfTheSport:
    """Ruling AW: a volunteer decides only applications of a sport they hold a role of, and
    gives only roles of that sport they hold themselves."""

    @pytest.fixture
    def inspector(self, tournament):
        return make_caller("soccer.inspector", tournament)

    def test_they_see_and_decide_their_sport_only(self, tournament, inspector):
        soccer = _apply(tournament, "Soccerfan", permission_role(tournament, "soccer.inspector"))
        rescue = _apply(tournament, "Rescuefan", permission_role(tournament, "rescue.judge"))
        nothing = _apply(tournament, "Nowish")
        client = _client(inspector)
        dashboard = client.get(reverse("tournament:dashboard", kwargs={"slug": tournament.slug}))
        assert [p.pk for p in dashboard.context["decidable_requests"]] == [soccer.pk]
        for other in (rescue, nothing):
            assert _decide(client, other, decision="approve").status_code == 403
            other.refresh_from_db()
            assert other.status == "applied"
        assert _decide(client, soccer, decision="approve").status_code == 302
        soccer.refresh_from_db()
        assert soccer.status == "approved"

    def test_the_picker_offers_only_their_own_roles_and_a_forged_role_is_ignored(
        self, tournament, inspector
    ):
        inspector_role = permission_role(tournament, "soccer.inspector")
        applicant = _apply(tournament, "Soccerfan", referee_role(tournament), inspector_role)
        client = _client(inspector)
        dashboard = client.get(reverse("tournament:dashboard", kwargs={"slug": tournament.slug}))
        [row] = dashboard.context["decidable_requests"]
        assert [int(tick.key) for tick in row.role_picks] == [inspector_role.pk]
        _decide(
            client,
            applicant,
            decision="approve",
            roles_shown="1",
            roles=[inspector_role.pk, referee_role(tournament).pk],
        )
        given = set(RoleAssignment.objects.filter(person=applicant).values_list("role", flat=True))
        assert given == {inspector_role.pk}

    def test_without_a_picker_they_give_only_their_own_roles(self, tournament, inspector):
        applicant = _apply(tournament, "Soccerfan", referee_role(tournament))
        _decide(_client(inspector), applicant, decision="approve")
        given = set(RoleAssignment.objects.filter(person=applicant).values_list("role", flat=True))
        assert referee_role(tournament).pk not in given

    def _granted(self, client, applicant, *roles):
        _decide(
            client,
            applicant,
            decision="approve",
            roles_shown="1",
            roles=[role.pk for role in roles],
        )
        applicant.refresh_from_db()
        assert applicant.status == "approved"
        return set(RoleAssignment.objects.filter(person=applicant).values_list("role", flat=True))

    def test_a_two_sport_decider_gives_only_the_applications_sport(self, tournament, inspector):
        give_permission(inspector, tournament, "rescue.judge")
        inspector_role = permission_role(tournament, "soccer.inspector")
        judge_role = permission_role(tournament, "rescue.judge")
        applicant = _apply(tournament, "Rescuefan", judge_role)
        client = _client(inspector)
        dashboard = client.get(reverse("tournament:dashboard", kwargs={"slug": tournament.slug}))
        [row] = dashboard.context["decidable_requests"]
        assert [int(tick.key) for tick in row.role_picks] == [judge_role.pk]
        assert self._granted(client, applicant, inspector_role, judge_role) == {judge_role.pk}

    def test_a_committee_member_deciding_another_sport_gives_no_committee_role(self, tournament):
        chair = make_caller("soccer.committee", tournament)
        give_permission(chair, tournament, "rescue.judge")
        committee_role = permission_role(tournament, "soccer.committee")
        judge_role = permission_role(tournament, "rescue.judge")
        applicant = _apply(tournament, "Rescuefan", judge_role)
        client = _client(chair)
        dashboard = client.get(reverse("tournament:dashboard", kwargs={"slug": tournament.slug}))
        [row] = dashboard.context["decidable_requests"]
        assert [int(tick.key) for tick in row.role_picks] == [judge_role.pk]
        assert self._granted(client, applicant, committee_role, judge_role) == {judge_role.pk}
