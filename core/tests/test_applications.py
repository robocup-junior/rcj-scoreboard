"""The Volunteer applications page: its tabs, the decision with its role picker."""

import datetime
import re

import pytest
from django.core import mail
from django.core.cache import cache
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from core.models import JoinLink, OutboundEmail, PendingToast, RoleAssignment
from core.people import applications
from core.people.applications import record_application
from core.people.approvers import Approver
from core.people.availability import save_days
from core.people.models import REFEREE_WISH, Person
from core.people.service import permission_role, referee_role, set_status, take_role
from core.tests.factories import (
    LeagueFactory,
    PersonFactory,
    RoleFactory,
    UserFactory,
    VolunteerEventFactory,
    make_applicant,
)
from core.tests.test_approval_rules import group_member
from core.tests.volunteer_form_helpers import TICK, sent
from documents.models import Reviewer
from soccer.models import Referee
from tests.facets import facet, run_facets
from tests.helpers import (
    decide_data,
    held_keys,
    make_caller,
)

pytestmark = pytest.mark.django_db


def _url(name, tournament, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tournament.slug, **kwargs})


def _decide(client, person, **data):
    url = _url("application_decide", person.tournament, pk=person.pk)
    return client.post(url, decide_data(person, **data))


def _client(user):
    client = Client()
    client.force_login(user)
    return client


def _form_url(tournament):
    return _url("volunteer_form", tournament)


def _names(response):
    return {person.full_name for person in response.context["people"]}


def _tabs_are_separate_urls_and_waiting_is_default(host_client, tournament):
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
    # Each count is of what its tab lists: Hal, accepted but never an applicant, is not counted.
    assert [(tab["label"], tab["url"], tab["active"]) for tab in tabs] == [
        ("Drafts", _url("applications_drafts", tournament), False),
        ("Waiting (1)", _url("applications", tournament), True),
        ("Accepted (1)", _url("applications_approved", tournament), False),
        ("Declined (1)", _url("applications_declined", tournament), False),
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
    # The roles are ticks in the accept dialog, which Approve opens.
    assert f'data-open-dialog="accept-{person.pk}"' in html and f'id="accept-{person.pk}"' in html
    assert re.search(rf'name="roles"[^>]* value="{helper.pk}"[^>]*checked', html)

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
    # Roles picked with the approval send the role text instead of the plain acceptance (#686).
    [grant] = to_them
    assert grant.subject == f"You have a role at {tournament.name}"
    assert "Helper" in grant.body and referee.name in grant.body
    accepted = host_client.get(_url("applications_approved", tournament))
    assert f"Accepted by {host.email}" in accepted.content.decode()


def _link_roles_are_preticked_whatever_the_wishes_which_only_add(host_client, tournament):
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


def _an_approval_group_is_offered_every_wish_ticked_but_no_committee_or_permission_tick(
    tournament,
):
    desk = RoleFactory(tournament=tournament, name="Registration desk")
    runner = RoleFactory(tournament=tournament, name="Runner")
    judge = permission_role(tournament, "rescue.judge")
    committee = permission_role(tournament, "soccer.committee")
    person = make_applicant(tournament=tournament, referee=False)
    person.preferred_roles = [
        {"rank": rank, "role_name": role.name, "league": None}
        for rank, role in enumerate((runner, desk, judge, committee), start=1)
    ]
    person.save(update_fields=["preferred_roles"])
    tournament.default_roles.clear()  # a default role starts ticked whatever was wished
    member = group_member(tournament, "international")

    applications.add_role_picks(Approver(member, tournament), [person])

    picks = {int(tick.key): tick.checked for tick in person.role_picks}
    # Every wish is offered and ticked to untick; a permission is offered unticked (Ruling AO),
    # a committee role not at all.
    assert picks == {runner.pk: True, desk.pk: True, judge.pk: False}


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


def _committee_decides_only_own_sport_wishes(tournament):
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

    # Forged: a role of another sport or a committee role refuses the approval; none is given.
    _decide(
        chair,
        mine,
        decision="approve",
        roles_shown="1",
        roles=[rescue_judge.pk, committee.pk, referee_role(tournament).pk],
    )
    mine.refresh_from_db()
    assert mine.status == "applied"
    assert not RoleAssignment.objects.filter(person=mine).exists()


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

    def _case_the_page_never_lists_another_sport_s_application(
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

    def _case_another_sport_s_application_is_not_theirs_on_the_dashboard_either(
        self, tournament, rescue, soccer, chair
    ):
        client = _client(chair)
        page = client.get(_url("dashboard", tournament))
        assert [person.pk for person in page.context["decidable_requests"]] == [soccer.pk]
        assert _decide(client, rescue["waiting"], decision="approve").status_code == 403
        rescue["waiting"].refresh_from_db()
        assert rescue["waiting"].status == "applied"

    def _case_the_page_and_badge_leave_out_the_viewer_s_own_application(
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

    @pytest.mark.sweep
    def test_what_the_page_lists(self, tournament, rescue, soccer, chair):
        with facet("the page never lists another sport s application", rescue, soccer):
            self._case_the_page_never_lists_another_sport_s_application(
                tournament=tournament, rescue=rescue, soccer=soccer, chair=chair
            )
        with facet(
            "another sport s application is not theirs on the dashboard either", rescue, soccer
        ):
            self._case_another_sport_s_application_is_not_theirs_on_the_dashboard_either(
                tournament=tournament, rescue=rescue, soccer=soccer, chair=chair
            )
        with facet("the page and badge leave out the viewer s own application", rescue, soccer):
            self._case_the_page_and_badge_leave_out_the_viewer_s_own_application(
                tournament=tournament, soccer=soccer, chair=chair
            )


class TestWishedSports:
    """A wish for a role of no league belongs to the role's sport (I1)."""

    def _listed(self, tournament, committee):
        page = _client(make_caller(committee, tournament)).get(_url("applications", tournament))
        return {person.last_name for person in page.context["people"]}

    @pytest.mark.sweep
    def test_each_committee_lists_the_wishes_of_its_sport_and_the_organizers_the_rest(
        self, host_client, tournament
    ):
        """One world of six applications read by two committees and the organizers."""
        helper = RoleFactory(tournament=tournament, name="Helper")
        judge = _apply(tournament, "Judge", permission_role(tournament, "rescue.judge"))
        _apply(tournament, "Whistle", referee_role(tournament))
        _apply(tournament, "Keeper", permission_role(tournament, "soccer.inspector"))
        _apply(tournament, "Helper", helper)
        _apply(tournament, "Mixed", permission_role(tournament, "rescue.judge"), helper)
        make_applicant(tournament=tournament, last_name="Open", referee=False)
        # Rescue holds its judges and a role of no sport beside a rescue role; soccer holds the
        # referee and the inspector; no wishes and no link discipline go to every committee.
        assert self._listed(tournament, "rescue.committee") == {"Judge", "Mixed", "Open"}
        assert self._listed(tournament, "soccer.committee") == {"Whistle", "Keeper", "Open"}
        # Ruling AM: wishes only for roles of no sport are the organizers', no committee's.
        assert "Ada Helper" in _names(host_client.get(_url("applications", tournament)))
        # The sport filter reads role wishes.
        page = host_client.get(_url("applications", tournament), {"sport": "rescue"})
        assert {"Ada Judge", "Ada Mixed"} <= _names(page)
        assert "Ada Whistle" not in _names(page)

        # The approval gives the sport of a role wish.
        _decide(host_client, judge, decision="approve", roles_shown="1")
        judge.refresh_from_db()
        assert (judge.status, judge.discipline_list) == ("approved", ["rescue"])


def _a_referee_wish_naming_no_league_makes_them_a_referee_of_every_soccer_league(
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


def _approving_an_applicant_whose_account_was_deleted_mails_their_email(host_client, tournament):
    """I5: the decision is saved and said by mail; there is no account for a toast."""
    person = make_applicant(tournament=tournament, user=UserFactory(email="gone@example.test"))
    person.user.delete()
    person.refresh_from_db()
    assert person.user_id is None

    response = _decide(host_client, person, decision="approve")

    assert response.status_code == 302
    person.refresh_from_db()
    assert person.status == "approved"
    assert not PendingToast.objects.exists()
    assert any(m.to == ["gone@example.test"] for m in mail.outbox)


def _saved_filter_never_hides_status(host_client, tournament):
    rescue = LeagueFactory(tournament=tournament, league_type="rescue", abbrev="RES")
    day = tournament.start_date.isoformat()
    make_applicant(tournament=tournament, first_name="Ada", last_name="Waiting", leagues=[rescue])
    declined = make_applicant(
        tournament=tournament, first_name="Ada", last_name="Declined", status="declined"
    )
    make_applicant(tournament=tournament, first_name="Bob", last_name="Declined", status="declined")
    save_days(declined, {tournament.start_date: None})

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


def _filter_pick_lists_match_any_picked_value(host_client, tournament):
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

    @pytest.mark.sweep
    def test_marked_on_the_approved_tab_with_the_link_roles_requested(
        self, host_client, tournament, changed
    ):
        page = host_client.get(_url("applications_approved", tournament))
        [row] = page.context["people"]
        assert row.wishes_changed and not row.awaits_decision
        assert not hasattr(row, "role_picks")  # nothing to decide here: the person's page does
        html = page.content.decode()
        assert "Updated</span>" in html and "Inspectors" in html
        assert page.context["nav_application_count"] == 1
        assert changed.status == "approved"

    @pytest.mark.sweep
    def test_saving_the_persons_page_gives_the_roles_once_and_clears_the_marker(
        self, host_client, host, tournament, changed
    ):
        from core.tests.person_page_helpers import post_person_page

        inspector = permission_role(tournament, "soccer.inspector")
        response = post_person_page(
            host_client, tournament, changed, assigned_roles=[inspector.permission]
        )
        assert response.status_code == 302
        changed.refresh_from_db()
        assert changed.status == "approved"
        assert RoleAssignment.objects.filter(person=changed, role=inspector).exists()
        [told] = OutboundEmail.objects.filter(to_email=changed.user.email)
        assert told.subject == f"You have a role at {tournament.name}"
        page = host_client.get(_url("applications_approved", tournament))
        [row] = page.context["people"]
        assert not row.wishes_changed
        assert page.context["nav_application_count"] == 0

    @pytest.mark.sweep
    def test_an_auto_approve_link_leaves_nothing_to_decide_but_an_unread_resend_stays_marked(
        self, host_client, tournament, host
    ):
        inspector = permission_role(tournament, "soccer.inspector")
        link = JoinLink.create_for(
            tournament, label="Now", created_by=host, auto_approve=True, roles=[inspector]
        )

        def follow(user):
            joined = _client(user).post(
                reverse("core:join_code", args=[link.code]),
                {"first_name": "Ada", "last_name": "Lovelace", **TICK},
            )
            assert joined["Location"] == _url("dashboard", tournament)
            return tournament.people.get(user=user)

        user = UserFactory()
        make_applicant(tournament=tournament, user=user, status="approved")
        person = follow(user)
        assert person.status == "approved"
        assert person.wishes_changed_at is None  # nothing waits on the Approved tab

        # An earlier unread resend stays marked.
        user = UserFactory()
        marked = timezone.now() - datetime.timedelta(days=1)
        make_applicant(
            tournament=tournament, user=user, status="approved", wishes_changed_at=marked
        )
        assert follow(user).wishes_changed_at is not None

        # An approved person whose wishes did not change is not decided again.
        person = make_applicant(tournament=tournament, status="approved")
        person.decided_at = timezone.now()
        person.save(update_fields=["decided_at"])
        _decide(host_client, person, decision="approve")
        assert not RoleAssignment.objects.filter(person=person).exists()

    @pytest.mark.sweep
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
        assert "1 accepted person updated their application" in waiting.content.decode()
        approved = host_client.get(_url("applications_approved", public_tournament))
        [row] = approved.context["people"]
        assert row.pk == added.pk and row.wishes_changed
        labels = [tab["label"] for tab in approved.context["tabs"]]
        assert "Accepted (1, 1 updated)" in labels


# -- moved from test_volunteer_nonref_approval.py: approving a volunteer who unticked refereeing
# must not claim or require a referee seat.


@pytest.fixture
def approve(public_tournament):
    """``action(referee)``: a new volunteer applies (offering to referee or not) and the host
    accepts them; returns their client, their person row and the form's path."""
    cache.clear()
    runner = RoleFactory(tournament=public_tournament, name="Runner")
    host = Client()
    host.force_login(make_caller("host", public_tournament))
    path = reverse("tournament:volunteer_form", kwargs={"slug": public_tournament.slug})

    def action(referee=False):
        requester = Client()
        user = UserFactory()
        requester.force_login(user)
        # A wish of the referee role is the offer to referee.
        wish = referee_role(public_tournament) if referee else runner
        data = sent(wish, application_note="Happy to help")
        assert requester.post(path, data).status_code == 302
        request = Person.objects.get(tournament=public_tournament, user=user)
        assert request.offers_to_referee is referee
        decision = reverse(
            "tournament:application_decide",
            kwargs={"slug": public_tournament.slug, "pk": request.pk},
        )
        assert host.post(decision, decide_data(request, "approve")).status_code == 302
        request.refresh_from_db()
        assert request.status == "approved"
        assert public_tournament.people.filter(user=user).exists()
        assert public_tournament.referees.filter(person__user=user).exists() is referee
        return requester, request, path

    yield action
    cache.clear()


def approval_mail(request):
    (message,) = [
        row
        for row in mail.outbox
        if row.to == [request.user.email] and "You were given a role" in row.body
    ]
    return message


@pytest.mark.sweep
def test_an_approved_volunteer_gets_the_right_mail_status_and_no_second_request(approve):
    """Two approval flows (a referee and not), each read by facets that roll back."""
    for referee in (True, False):
        requester, request, path = approve(referee)
        tournament = request.tournament
        mails = list(mail.outbox)

        with facet(f"mail, toast, page and no second request, referee={referee}", requester):
            mail.outbox[:] = mails
            # The toast names what they became; the mail is the text of the roles given.
            message = approval_mail(request)
            toast = PendingToast.objects.get(recipient=request.user)
            who = "referee" if referee else "volunteer"
            assert toast.text == f"You are now a {who} at {tournament.name}."
            assert message.subject == f"You have a role at {tournament.name}"
            # The page says they are approved, above the form to change anything in it.
            response = requester.get(path)
            assert response.status_code == 200
            assert response.context.get("approved_request") == request
            assert b"approved your request" in response.content
            assert b'name="first_name"' in response.content
            assert PendingToast.objects.get(recipient=request.user).delivered_at is not None
            # Sending the form again makes no second request: the same person, marked changed.
            runner = tournament.roles.get(name="Runner")
            response = requester.post(path, sent(runner, first_name="Again", last_name="Again"))
            assert response.status_code == 302
            assert Person.objects.filter(tournament=tournament, user=request.user).count() == 1

        if referee:
            with facet("a former referee who offers again waits on the Approved tab", requester):
                take_role(request, referee_role(tournament))  # no matches: the record goes
                response = requester.post(path, sent(referee_role(tournament)))
                assert response.status_code == 302, response.context["form"].errors
                request.refresh_from_db()
                assert request.status == "approved" and request.wishes_changed_at is not None
                host = Client()
                host.force_login(make_caller("host", tournament))
                page = host.get(_url("applications_approved", tournament))
                [row] = page.context["people"]
                assert row.pk == request.pk and row.wishes_changed
                assert page.context["nav_application_count"] == 1

            with facet("an inactive referee who still holds the role sees the approval", requester):
                referee_row = tournament.referees.get(person__user=request.user)
                referee_row.active = False
                referee_row.save(update_fields=["active"])
                response = requester.get(path)
                assert b"approved your request" in response.content
                assert b'name="first_name"' in response.content
        else:
            with facet(
                "a non-referee can request again after the volunteer row is removed", requester
            ):
                # Removed as a volunteer: the person goes, and the roles approval gave them.
                tournament.people.get(user=request.user).delete()
                Reviewer.objects.filter(user=request.user).delete()
                response = requester.get(path)
                assert response.status_code == 200
                assert b'name="first_name"' in response.content
                data = sent(referee_role(tournament))
                assert requester.post(path, data).status_code == 302
                assert tournament.people.filter(user=request.user, status="applied").exists()


COMMITTEES = [key for key, preset in applications.ROLES.items() if preset.committee]


def _committee_roles(tournament):
    return [permission_role(tournament, key) for key in COMMITTEES]


def _approving_without_the_picker_grants_no_committee_role(host_client, tournament):
    # An older tournament whose default list still holds the committee roles.
    tournament.default_roles.add(*_committee_roles(tournament))
    person = make_applicant(tournament=tournament)
    _decide(host_client, person, decision="approve")
    person.refresh_from_db()
    assert person.status == "approved"
    assert held_keys(tournament, person.user)  # the other defaults were given
    assert not held_keys(tournament, person.user) & set(COMMITTEES)


def _the_picker_offers_committee_roles_unticked(host_client, tournament):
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
            **TICK,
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


def _settings_tab_lists_past_tournaments_for_organizers_only(host_client, tournament):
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


@pytest.mark.sweep
def test_the_applications_pages_and_decisions(host_client, host, tournament):
    """Eleven small worlds on the shared tournament, each a facet that rolls back."""
    run_facets(
        locals(),
        _tabs_are_separate_urls_and_waiting_is_default,
        _link_roles_are_preticked_whatever_the_wishes_which_only_add,
        _an_approval_group_is_offered_every_wish_ticked_but_no_committee_or_permission_tick,
        _committee_decides_only_own_sport_wishes,
        _a_referee_wish_naming_no_league_makes_them_a_referee_of_every_soccer_league,
        _approving_an_applicant_whose_account_was_deleted_mails_their_email,
        _saved_filter_never_hides_status,
        _filter_pick_lists_match_any_picked_value,
        _approving_without_the_picker_grants_no_committee_role,
        _the_picker_offers_committee_roles_unticked,
        _settings_tab_lists_past_tournaments_for_organizers_only,
    )
