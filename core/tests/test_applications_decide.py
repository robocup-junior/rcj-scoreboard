"""Deciding a Volunteer application: who may, what it gives, which roles the picker offers."""

import datetime
import zoneinfo

import pytest
from django.core import mail
from django.test import Client
from django.urls import reverse

from core.mail.models import OutboundEmail
from core.models import PendingToast, PersonAvailability, RoleAssignment
from core.people.applications import record_application
from core.people.approval_models import ApplicationDecision
from core.people.availability import save_days
from core.people.default_roles import default_roles_for
from core.people.models import Person
from core.people.service import permission_role, referee_role
from core.scopes import staff_snapshot
from core.tests.factories import (
    LeagueFactory,
    RoleFactory,
    TournamentFactory,
    UserFactory,
    make_applicant,
)
from soccer.models import Referee
from soccer.tests.factories import RefereeFactory
from tests.facets import facet, patched
from tests.helpers import (
    decide_data,
    give_permission,
    held_keys,
    make_caller,
    permission_assignments,
)

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


def _url(name, tournament, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tournament.slug, **kwargs})


def _decide(client, person, **data):
    url = _url("application_decide", person.tournament, pk=person.pk)
    return client.post(url, decide_data(person, **data))


def _client(user):
    client = Client()
    client.force_login(user)
    return client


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


# -- moved from test_volunteer_request_views.py -------------------------------------------


def _decide_url(req):
    return reverse(
        "tournament:application_decide", kwargs={"slug": req.tournament.slug, "pk": req.pk}
    )


def _approval_mails():
    """The mails telling an accepted applicant: the accepted text, or a given role's text."""
    told = ("You are a volunteer at", "You have a role at")
    return [m for m in mail.outbox if m.subject.startswith(told)]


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

    def _case_a_foreign_request_404s(self, host_client, tournament):
        foreign = make_applicant()
        url = reverse(
            "tournament:application_decide",
            kwargs={"slug": tournament.slug, "pk": foreign.pk},
        )
        assert host_client.post(url, {"decision": "approve"}).status_code == 404
        foreign.refresh_from_db()
        assert foreign.status == "applied"

    def _case_an_unknown_action_changes_nothing(self, host_client, req):
        response = host_client.post(_decide_url(req), decide_data(req, "maybe"))
        assert response["Location"] == reverse(
            "tournament:applications", kwargs={"slug": req.tournament.slug}
        )
        req.refresh_from_db()
        assert req.status == "applied"

    def _case_approval_keeps_the_availability_the_person_gave_and_copies_nothing(
        self, host_client, tournament, req
    ):
        tournament.day_starts_at, tournament.day_ends_at = datetime.time(9), datetime.time(17)
        tournament.save(update_fields=["day_starts_at", "day_ends_at"])
        ir = LeagueFactory(tournament=tournament, abbrev="IR")
        req.set_referee_wishes([ir])
        req.save()
        save_days(req, {tournament.start_date: None})

        host_client.post(_decide_url(req), decide_data(req, "approve"))

        referee = Referee.objects.get(tournament=tournament, person__user=req.user)
        tz = zoneinfo.ZoneInfo(tournament.timezone)
        days = [w.starts_at.astimezone(tz).date() for w in referee.person.availability.all()]
        assert days == [tournament.start_date]
        assert PersonAvailability.objects.filter(person__tournament=tournament).count() == 1

    def _case_approve_enlists_the_requester(self, host_client, host, tournament, req):
        tournament.day_starts_at, tournament.day_ends_at = datetime.time(9), datetime.time(17)
        tournament.save(update_fields=["day_starts_at", "day_ends_at"])
        ir = LeagueFactory(tournament=tournament, abbrev="IR")
        LeagueFactory(tournament=tournament, abbrev="VIS")
        req.set_referee_wishes([ir])
        req.save()
        response = host_client.post(_decide_url(req), decide_data(req, "approve"))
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
        assert not person.availability.exists()  # hours are the person's own, never copied

        toast = PendingToast.objects.get(recipient=req.user)
        assert toast.level == "success"
        assert toast.text == f"You are now a referee at {tournament.name}."
        [message] = _approval_mails()
        assert message.to == ["grace@example.test"]
        # The roles the picker pre-filled were given with it, so the role text was sent (#686).
        assert message.subject == f"You have a role at {tournament.name}"
        assert referee_role(tournament).name in message.body
        assert f"http://testserver{_url('dashboard', tournament)}" in message.body

    def _case_approving_keeps_an_existing_staff_grant(self, host_client, tournament, req):

        RoleAssignment.objects.create(
            person=req, role=permission_role(tournament, "soccer.inspector")
        )
        host_client.post(_decide_url(req), decide_data(req, "approve"))
        assert Referee.objects.filter(tournament=tournament, person__user=req.user).exists()
        assert permission_assignments(tournament, req.user, "soccer.inspector").count() == 1

    def _case_approving_an_existing_referee_just_marks_it_approved(
        self, host_client, tournament, req
    ):
        """E.g. they used the join link, or a host linked them, while the request waited."""
        LeagueFactory(tournament=tournament)
        req.set_referee_wishes([LeagueFactory(tournament=tournament)])
        req.save()
        referee = RefereeFactory(tournament=tournament, person=req)
        host_client.post(_decide_url(req), decide_data(req, "approve"))
        req.refresh_from_db()
        assert req.status == "approved"
        assert list(Referee.objects.filter(person__user=req.user)) == [referee]
        referee.refresh_from_db()
        assert not referee.league_eligibilities.exists()
        assert len(_approval_mails()) == 1

    def _case_approval_is_one_transaction(self, host_client, tournament, req, monkeypatch):
        def fail(referee):
            raise RuntimeError("boom")

        monkeypatch.setattr("soccer.referees.experience.fill_level_if_blank", fail)
        with pytest.raises(RuntimeError):
            host_client.post(_decide_url(req), decide_data(req, "approve"))
        req.refresh_from_db()
        assert req.status == "applied"
        assert not Referee.objects.exists()
        assert not mail.outbox

    def _case_decline_decides_and_sends_no_mail(self, host_client, host, tournament, req):
        response = host_client.post(_decide_url(req), decide_data(req, "decline"))
        assert response["Location"] == reverse(
            "tournament:application_rejection", kwargs={"slug": tournament.slug, "pk": req.pk}
        )
        req.refresh_from_db()
        assert (req.status, req.decided_by) == ("declined", host)
        assert req.decided_at is not None
        assert not Referee.objects.exists()
        assert not RoleAssignment.objects.filter(person=req).exists()
        assert not PendingToast.objects.filter(recipient=req.user).exists()
        assert not mail.outbox
        [decision] = req.application_decisions.all()
        assert decision.action == ApplicationDecision.Action.VETO
        assert decision.notice_state == ApplicationDecision.NoticeState.PENDING

    def _case_an_approval_mail_outage_is_kept_on_the_mail_not_raised(
        self, host_client, tournament, req, monkeypatch
    ):
        def dead_send(*_args, **_kwargs):
            raise OSError("simulated outage")

        monkeypatch.setattr(
            "django.core.mail.backends.locmem.EmailBackend.send_messages", dead_send
        )
        response = host_client.post(_decide_url(req), decide_data(req, "approve"))
        assert response.status_code == 302
        req.refresh_from_db()
        assert req.status == "approved"
        assert PendingToast.objects.filter(recipient=req.user).exists()
        [row] = OutboundEmail.objects.filter(to_email=req.user.email)
        assert row.sent_at is None and row.status != OutboundEmail.Status.SENT

    def test_deciding_an_application(self, host_client, tournament, req, host):
        with facet("a foreign request 404s", tournament, req, host):
            self._case_a_foreign_request_404s(host_client=host_client, tournament=tournament)
        with facet("an unknown action changes nothing", tournament, req, host):
            self._case_an_unknown_action_changes_nothing(host_client=host_client, req=req)
        with facet(
            "approval keeps the availability the person gave and copies nothing",
            tournament,
            req,
            host,
        ):
            self._case_approval_keeps_the_availability_the_person_gave_and_copies_nothing(
                host_client=host_client, tournament=tournament, req=req
            )
        with facet("approve enlists the requester", tournament, req, host):
            self._case_approve_enlists_the_requester(
                host_client=host_client, host=host, tournament=tournament, req=req
            )
        with facet("approving keeps an existing staff grant", tournament, req, host):
            self._case_approving_keeps_an_existing_staff_grant(
                host_client=host_client, tournament=tournament, req=req
            )
        with facet("approving an existing referee just marks it approved", tournament, req, host):
            self._case_approving_an_existing_referee_just_marks_it_approved(
                host_client=host_client, tournament=tournament, req=req
            )
        with facet("approval is one transaction", tournament, req, host), patched() as p:
            self._case_approval_is_one_transaction(
                host_client=host_client,
                tournament=tournament,
                req=req,
                monkeypatch=p.monkeypatch,
            )
        with facet("decline decides and sends no mail", tournament, req, host):
            self._case_decline_decides_and_sends_no_mail(
                host_client=host_client, host=host, tournament=tournament, req=req
            )
        with (
            facet("an approval mail outage is kept on the mail not raised", tournament, req, host),
            patched() as p,
        ):
            self._case_an_approval_mail_outage_is_kept_on_the_mail_not_raised(
                host_client=host_client,
                tournament=tournament,
                req=req,
                monkeypatch=p.monkeypatch,
            )


class TestHostSection:
    @pytest.mark.sweep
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


class TestApprovingMakesAVolunteer:
    """#354: approving an application approves the person (and makes a referee if ticked)."""

    @pytest.fixture
    def pending(self, tournament):
        league = LeagueFactory(tournament=tournament, abbrev="SIR")
        return make_applicant(
            tournament=tournament, user=UserFactory(email="grace@example.test"), leagues=[league]
        )

    def _case_a_volunteer_row_and_a_referee_with_the_default_roles(self, host_client, pending):
        host_client.post(_decide_url(pending), decide_data(pending, "approve"))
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

    def _case_not_ticking_refereeing_makes_only_the_volunteer(self, host_client, pending):
        pending.set_referee_wishes([], offer=False)
        pending.save()
        host_client.post(_decide_url(pending), decide_data(pending, "approve"))
        assert pending.tournament.people.filter(user=pending.user).exists()
        assert not Referee.objects.filter(person__user=pending.user).exists()

    def _case_a_wished_permission_role_is_not_pre_ticked(self, host_client, pending):
        """An applicant cannot pre-tick a permission for the decider: a pickerless approve
        gives a wished permission role only if the tournament's defaults do."""
        tournament = pending.tournament
        tournament.default_roles.clear()
        inspector = permission_role(tournament, "soccer.inspector")
        pending.preferred_roles = [{"rank": 1, "role_name": inspector.name, "league": None}]
        pending.save()
        host_client.post(_decide_url(pending), decide_data(pending, "approve"))
        assert pending.tournament.people.get(user=pending.user).status == "approved"
        assert not RoleAssignment.objects.filter(person=pending, role__permission__gt="").exists()

    def _case_a_referee_wish_gives_the_referee_role_with_results_entry(self, host_client, pending):
        """Ruling AO: a Referee wish pre-ticks the referee role: a pickerless approve gives it, and
        it grants no capability (a referee edits only their own matches)."""
        tournament = pending.tournament
        tournament.default_roles.clear()
        host_client.post(_decide_url(pending), decide_data(pending, "approve"))
        assert held_keys(tournament, pending.user) == set()
        assert RoleAssignment.objects.get(person=pending).role == referee_role(tournament)
        referee = Referee.objects.get(person=pending)
        assert referee.active
        assert list(referee.league_eligibilities.values_list("league__abbrev", flat=True)) == [
            "SIR"
        ]
        assert not staff_snapshot(pending.user, tournament).caps(None, "soccer")

    @pytest.mark.sweep
    def test_approving_makes_a_volunteer(self, host_client, pending):
        with facet("a volunteer row and a referee with the default roles", pending):
            self._case_a_volunteer_row_and_a_referee_with_the_default_roles(
                host_client=host_client, pending=pending
            )
        with facet("not ticking refereeing makes only the volunteer", pending):
            self._case_not_ticking_refereeing_makes_only_the_volunteer(
                host_client=host_client, pending=pending
            )
        with facet("a wished permission role is not pre ticked", pending):
            self._case_a_wished_permission_role_is_not_pre_ticked(
                host_client=host_client, pending=pending
            )
        with facet("a referee wish gives the referee role with results entry", pending):
            self._case_a_referee_wish_gives_the_referee_role_with_results_entry(
                host_client=host_client, pending=pending
            )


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

    def _case_only_the_committee_of_the_sport_decides_when_the_volunteers_may_not(
        self, tournament, pending
    ):
        # Committee scope alone: a role holder is an approved person, so the volunteers'
        # setting would let every one of them decide (and make the rescue committee a peer
        # decider, Ruling P).
        tournament.volunteers_may_decide_requests = False
        tournament.save(update_fields=["volunteers_may_decide_requests"])
        dashboard = reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
        for role in ("rescue.committee", "soccer.inspector"):
            response = self._as(tournament, role).post(
                _decide_url(pending), decide_data(pending, "approve")
            )
            assert response.status_code == 403, role
            pending.refresh_from_db()
            assert pending.status == "applied", role
        page = self._as(tournament, "soccer.committee").get(dashboard)
        assert [r.pk for r in page.context["decidable_requests"]] == [pending.pk]
        page = self._as(tournament, "rescue.committee").get(dashboard)
        assert page.context["decidable_requests"] == []
        response = self._as(tournament, "soccer.committee").post(
            _decide_url(pending), decide_data(pending, "approve")
        )
        assert response.status_code == 302
        pending.refresh_from_db()
        assert pending.status == "approved"

    def _case_a_committee_decides_a_request_naming_no_league(self, tournament):
        req = make_applicant(tournament=tournament, referee=False)  # no wishes at all
        client = self._as(tournament, "rescue.committee")
        assert client.post(_decide_url(req), decide_data(req, "decline")).status_code == 302

    def _case_a_volunteer_without_a_role_of_a_sport_may_not(self, tournament, pending):
        client = self._as(tournament, volunteer=True)
        assert client.post(_decide_url(pending), decide_data(pending, "approve")).status_code == 403

    def _case_a_volunteer_of_another_tournament_may_not(self, tournament, pending):
        other = TournamentFactory()
        client = self._as(other, volunteer=True)
        # Linked only to another tournament: this private one is a 404 to them.
        assert client.post(_decide_url(pending), decide_data(pending, "approve")).status_code == 404

    def _case_a_missing_person_answers_like_a_refused_one_without_the_lists(
        self, tournament, pending, host_client
    ):
        tournament.is_public = True
        tournament.save(update_fields=["is_public"])
        missing = Person.objects.order_by("-pk").first().pk + 1
        outsider = self._as(tournament)
        for name in ("application_decide", "application_comment", "application_rejection"):
            here = outsider.post(_url(name, tournament, pk=pending.pk))
            nowhere = outsider.post(_url(name, tournament, pk=missing))
            assert (here.status_code, nowhere.status_code) == (403, 403), name
            # Whoever sees the application lists is told the person is gone.
            assert host_client.post(_url(name, tournament, pk=missing)).status_code == 404, name

    def _case_nobody_decides_their_own_request(self, tournament, pending):
        RefereeFactory(tournament=tournament, person=pending)  # referees decide (Q11)
        client = Client()
        client.force_login(pending.user)
        assert client.post(_decide_url(pending), decide_data(pending, "approve")).status_code == 403

    def _case_a_peer_acceptance_follows_the_self_added_setting(self, tournament, pending):
        # The peer holds a role, so there is something to pass on (Q11a).
        peer = self._as(tournament, volunteer=True)
        give_permission(
            Person.objects.get(tournament=tournament, status="approved").user,
            tournament,
            "soccer.inspector",
        )
        peer.post(_decide_url(pending), decide_data(pending, "approve"))
        assert held_keys(tournament, pending.user)
        other = make_applicant(tournament=tournament)
        tournament.default_roles_for_self_added = False
        tournament.save()
        self._as(tournament, "soccer.inspector", volunteer=True).post(
            _decide_url(other), decide_data(other, "approve")
        )
        assert not held_keys(tournament, other.user)
        assert tournament.people.filter(user=other.user).exists()  # still a volunteer

    def _case_a_peer_grants_only_the_roles_they_hold(self, tournament, pending):
        # V5-1: no committee roles and no roles the approver lacks.
        self._as(tournament, "soccer.inspector", volunteer=True).post(
            _decide_url(pending), decide_data(pending, "approve")
        )
        roles = held_keys(tournament, pending.user)
        assert roles <= {"soccer.inspector"}
        assert not RoleAssignment.objects.filter(person=pending, role__is_referee=True).exists()

    def _case_a_peer_cannot_post_a_role_without_permission_they_do_not_hold(
        self, tournament, pending
    ):
        helper = RoleFactory(tournament=tournament, name="Helper")
        self._as(tournament, "soccer.inspector").post(
            _decide_url(pending),
            decide_data(pending, "approve", roles_shown="1", roles=[helper.pk]),
        )
        pending.refresh_from_db()
        assert pending.status == "applied"
        assert not RoleAssignment.objects.filter(person=pending).exists()

    def _case_approved_without_refereeing_sees_the_approval(self, tournament, pending):
        """A peer who is no referee approves someone who offered to referee: no referee seat,
        and their page says they are approved, above the form to change anything."""
        tournament.is_public = True
        tournament.save(update_fields=["is_public"])
        self._as(tournament, "soccer.inspector").post(
            _decide_url(pending), decide_data(pending, "approve")
        )
        assert not Referee.objects.filter(person=pending).exists()
        response = _client(pending.user).get(_form_url(tournament))
        html = response.content.decode()
        assert "approved your request" in html and 'name="first_name"' in html
        assert "You are a volunteer" in html
        toast = PendingToast.objects.get(recipient=pending.user)
        assert toast.delivered_at is not None

    def _case_a_host_acceptance_ignores_the_self_added_setting(
        self, tournament, pending, host_client
    ):
        tournament.default_roles_for_self_added = False
        tournament.save()
        host_client.post(_decide_url(pending), decide_data(pending, "approve"))
        assert held_keys(tournament, pending.user)

    @pytest.mark.sweep
    def test_who_may_decide(self, tournament, pending, host_client):
        with facet(
            "only the committee of the sport decides when the volunteers may not",
            tournament,
            pending,
        ):
            self._case_only_the_committee_of_the_sport_decides_when_the_volunteers_may_not(
                tournament=tournament, pending=pending
            )
        with facet("a committee decides a request naming no league", tournament, pending):
            self._case_a_committee_decides_a_request_naming_no_league(tournament=tournament)
        with facet("a volunteer without a role of a sport may not", tournament, pending):
            self._case_a_volunteer_without_a_role_of_a_sport_may_not(
                tournament=tournament, pending=pending
            )
        with facet("a volunteer of another tournament may not", tournament, pending):
            self._case_a_volunteer_of_another_tournament_may_not(
                tournament=tournament, pending=pending
            )
        with facet(
            "a missing person answers like a refused one without the lists", tournament, pending
        ):
            self._case_a_missing_person_answers_like_a_refused_one_without_the_lists(
                tournament=tournament, pending=pending, host_client=host_client
            )
        with facet("nobody decides their own request", tournament, pending):
            self._case_nobody_decides_their_own_request(tournament=tournament, pending=pending)
        with facet("a peer acceptance follows the self added setting", tournament, pending):
            self._case_a_peer_acceptance_follows_the_self_added_setting(
                tournament=tournament, pending=pending
            )
        with facet("a peer grants only the roles they hold", tournament, pending):
            self._case_a_peer_grants_only_the_roles_they_hold(
                tournament=tournament, pending=pending
            )
        with facet(
            "a peer cannot post a role without permission they do not hold", tournament, pending
        ):
            self._case_a_peer_cannot_post_a_role_without_permission_they_do_not_hold(
                tournament=tournament, pending=pending
            )
        with facet("approved without refereeing sees the approval", tournament, pending):
            self._case_approved_without_refereeing_sees_the_approval(
                tournament=tournament, pending=pending
            )
        with facet("a host acceptance ignores the self added setting", tournament, pending):
            self._case_a_host_acceptance_ignores_the_self_added_setting(
                tournament=tournament, pending=pending, host_client=host_client
            )


class TestVolunteersOfTheSport:
    """Ruling AW: a volunteer decides only applications of a sport they hold a role of, and
    gives only roles of that sport they hold themselves."""

    @pytest.fixture
    def inspector(self, tournament):
        return make_caller("soccer.inspector", tournament)

    def _case_they_see_and_decide_their_sport_only(self, tournament, inspector):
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

    def _case_the_picker_offers_only_their_own_roles_and_a_forged_role_gives_nothing(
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
        assert not RoleAssignment.objects.filter(person=applicant).exists()

    def _granted(self, client, applicant, *roles):
        """The status and the roles of ``applicant`` once ``roles`` are ticked and approved:
        a role the picker does not offer refuses the approval."""
        _decide(
            client,
            applicant,
            decision="approve",
            roles_shown="1",
            roles=[role.pk for role in roles],
        )
        applicant.refresh_from_db()
        given = RoleAssignment.objects.filter(person=applicant).values_list("role", flat=True)
        return applicant.status, set(given)

    def _case_a_two_sport_decider_gives_only_the_applications_sport(self, tournament, inspector):
        give_permission(inspector, tournament, "rescue.judge")
        inspector_role = permission_role(tournament, "soccer.inspector")
        judge_role = permission_role(tournament, "rescue.judge")
        applicant = _apply(tournament, "Rescuefan", judge_role)
        client = _client(inspector)
        dashboard = client.get(reverse("tournament:dashboard", kwargs={"slug": tournament.slug}))
        [row] = dashboard.context["decidable_requests"]
        assert [int(tick.key) for tick in row.role_picks] == [judge_role.pk]
        assert self._granted(client, applicant, inspector_role, judge_role) == ("applied", set())
        assert self._granted(client, applicant, judge_role) == ("approved", {judge_role.pk})

    def _case_a_committee_member_deciding_another_sport_gives_no_committee_role(self, tournament):
        chair = make_caller("soccer.committee", tournament)
        give_permission(chair, tournament, "rescue.judge")
        committee_role = permission_role(tournament, "soccer.committee")
        judge_role = permission_role(tournament, "rescue.judge")
        applicant = _apply(tournament, "Rescuefan", judge_role)
        client = _client(chair)
        dashboard = client.get(reverse("tournament:dashboard", kwargs={"slug": tournament.slug}))
        [row] = dashboard.context["decidable_requests"]
        assert [int(tick.key) for tick in row.role_picks] == [judge_role.pk]
        assert self._granted(client, applicant, committee_role, judge_role) == ("applied", set())
        assert self._granted(client, applicant, judge_role) == ("approved", {judge_role.pk})

    @pytest.mark.sweep
    def test_volunteers_of_the_sport(self, tournament, inspector):
        with facet("they see and decide their sport only", tournament, inspector):
            self._case_they_see_and_decide_their_sport_only(
                tournament=tournament, inspector=inspector
            )
        with facet(
            "the picker offers only their own roles and a forged role gives nothing",
            tournament,
            inspector,
        ):
            self._case_the_picker_offers_only_their_own_roles_and_a_forged_role_gives_nothing(
                tournament=tournament, inspector=inspector
            )
        with facet("a two sport decider gives only the applications sport", tournament, inspector):
            self._case_a_two_sport_decider_gives_only_the_applications_sport(
                tournament=tournament, inspector=inspector
            )
        with facet(
            "a committee member deciding another sport gives no committee role",
            tournament,
            inspector,
        ):
            self._case_a_committee_member_deciding_another_sport_gives_no_committee_role(
                tournament=tournament
            )
