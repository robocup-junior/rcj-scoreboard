"""Deciding a Volunteer application: who may, what it gives, which roles the picker offers."""

import datetime
import zoneinfo

import pytest
from django.core import mail

from core.mail.models import OutboundEmail
from core.models import PendingToast, PersonAvailability, RoleAssignment
from core.people.applications import record_application
from core.people.approval_models import ApplicationDecision
from core.people.availability import save_days
from core.people.default_roles import default_roles_for
from core.people.models import Person, league_picks
from core.people.service import permission_role, referee_role
from core.scopes import staff_snapshot
from core.tests.factories import (
    LeagueFactory,
    TournamentFactory,
    UserFactory,
    make_applicant,
)
from core.tests.volunteer_form_helpers import volunteer_url
from soccer.models import Referee
from soccer.tests.factories import RefereeFactory
from tests.facets import Scenario
from tests.helpers import (
    change,
    decide_data,
    give_permission,
    held_keys,
    make_caller,
    permission_assignments,
    signed_in,
    url,
)

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


def _decide(client, person, decision, **data):
    page_url = url("application_decide", person)
    return client.post(page_url, decide_data(person, decision, **data))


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


def _approval_mails():
    """The mails telling an accepted applicant: the accepted text, or a given role's text."""
    told = ("You are a volunteer at", "You have a role at")
    return [m for m in mail.outbox if m.subject.startswith(told)]


class TestDecide(Scenario, shared=("host_client", "host", "tournament", "req")):
    @pytest.fixture
    def req(self, tournament):
        return make_applicant(
            tournament=tournament,
            user=UserFactory(email="grace@example.test"),
            first_name="Grace",
            last_name="Hopper",
        )

    def facet_a_foreign_request_404s(self, host_client, tournament):
        foreign = make_applicant()
        page_url = url("application_decide", tournament, foreign)
        assert host_client.post(page_url, {"decision": "approve"}).status_code == 404
        foreign.refresh_from_db()
        assert foreign.status == "applied"

    def facet_an_unknown_action_changes_nothing(self, host_client, req):
        response = _decide(host_client, req, "maybe")
        assert response["Location"] == url("applications", req.tournament)
        req.refresh_from_db()
        assert req.status == "applied"

    def facet_approval_keeps_the_availability_the_person_gave_and_copies_nothing(
        self, host_client, tournament, req
    ):
        change(tournament, day_starts_at=datetime.time(9), day_ends_at=datetime.time(17))
        ir = LeagueFactory(tournament=tournament, abbrev="IR")
        req.set_wishes(league_picks([ir]))
        req.save()
        save_days(req, {tournament.start_date: None})

        _decide(host_client, req, "approve")

        referee = Referee.objects.get(tournament=tournament, person__user=req.user)
        tz = zoneinfo.ZoneInfo(tournament.timezone)
        days = [w.starts_at.astimezone(tz).date() for w in referee.person.availability.all()]
        assert days == [tournament.start_date]
        assert PersonAvailability.objects.filter(person__tournament=tournament).count() == 1

    def facet_approve_enlists_the_requester(self, host_client, host, tournament, req):
        change(tournament, day_starts_at=datetime.time(9), day_ends_at=datetime.time(17))
        ir = LeagueFactory(tournament=tournament, abbrev="IR")
        LeagueFactory(tournament=tournament, abbrev="VIS")
        req.set_wishes(league_picks([ir]))
        req.save()
        response = _decide(host_client, req, "approve")
        assert response["Location"] == url("applications", tournament)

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
        assert f"http://testserver{url('dashboard', tournament)}" in message.body

    def facet_approving_keeps_an_existing_staff_grant(self, host_client, tournament, req):

        RoleAssignment.objects.create(
            person=req, role=permission_role(tournament, "soccer.inspector")
        )
        _decide(host_client, req, "approve")
        assert Referee.objects.filter(tournament=tournament, person__user=req.user).exists()
        assert permission_assignments(tournament, req.user, "soccer.inspector").count() == 1

    def facet_approving_an_existing_referee_just_marks_it_approved(
        self, host_client, tournament, req
    ):
        """E.g. they used the join link, or a host linked them, while the request waited."""
        LeagueFactory(tournament=tournament)
        req.set_wishes(league_picks([LeagueFactory(tournament=tournament)]))
        req.save()
        referee = RefereeFactory(tournament=tournament, person=req)
        _decide(host_client, req, "approve")
        req.refresh_from_db()
        assert req.status == "approved"
        assert list(Referee.objects.filter(person__user=req.user)) == [referee]
        referee.refresh_from_db()
        assert not referee.league_eligibilities.exists()
        assert len(_approval_mails()) == 1

    def facet_approval_is_one_transaction(self, host_client, tournament, req, monkeypatch):
        def fail(referee):
            raise RuntimeError("boom")

        monkeypatch.setattr("soccer.referees.experience.fill_level_if_blank", fail)
        with pytest.raises(RuntimeError):
            _decide(host_client, req, "approve")
        req.refresh_from_db()
        assert req.status == "applied"
        assert not Referee.objects.exists()
        assert not mail.outbox

    def facet_decline_decides_and_sends_no_mail(self, host_client, host, tournament, req):
        response = _decide(host_client, req, "decline")
        assert response["Location"] == url("application_rejection", tournament, req)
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

    def facet_an_approval_mail_outage_is_kept_on_the_mail_not_raised(
        self, host_client, tournament, req, monkeypatch
    ):
        def dead_send(*_args, **_kwargs):
            raise OSError("simulated outage")

        monkeypatch.setattr(
            "django.core.mail.backends.locmem.EmailBackend.send_messages", dead_send
        )
        response = _decide(host_client, req, "approve")
        assert response.status_code == 302
        req.refresh_from_db()
        assert req.status == "approved"
        assert PendingToast.objects.filter(recipient=req.user).exists()
        [row] = OutboundEmail.objects.filter(to_email=req.user.email)
        assert row.sent_at is None and row.status != OutboundEmail.Status.SENT


class TestApprovingMakesAVolunteer(Scenario, shared=("host_client", "pending")):
    """#354: approving an application approves the person (and makes a referee if ticked)."""

    @pytest.fixture
    def pending(self, tournament):
        league = LeagueFactory(tournament=tournament, abbrev="SIR")
        return make_applicant(
            tournament=tournament, user=UserFactory(email="grace@example.test"), leagues=[league]
        )

    def facet_a_volunteer_row_and_a_referee_with_the_default_roles(self, host_client, pending):
        _decide(host_client, pending, "approve")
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
        defaults = default_roles_for(pending.tournament)
        # The Referee wish pre-ticks the referee role (Ruling AO); it is no default.
        assert keys == {role.permission for role in defaults}
        assert RoleAssignment.objects.filter(person=pending, role__is_referee=True).exists()

    def facet_not_ticking_refereeing_makes_only_the_volunteer(self, host_client, pending):
        pending.set_wishes([])
        pending.save()
        _decide(host_client, pending, "approve")
        assert pending.tournament.people.filter(user=pending.user).exists()
        assert not Referee.objects.filter(person__user=pending.user).exists()

    def facet_a_wished_permission_role_is_not_pre_ticked(self, host_client, pending):
        """An applicant cannot pre-tick a permission for the decider: a pickerless approve
        gives a wished permission role only if the tournament's defaults do."""
        tournament = pending.tournament
        tournament.default_roles.clear()
        inspector = permission_role(tournament, "soccer.inspector")
        change(pending, preferred_roles=[{"rank": 1, "role_name": inspector.name, "league": None}])
        _decide(host_client, pending, "approve")
        assert pending.tournament.people.get(user=pending.user).status == "approved"
        assert not RoleAssignment.objects.filter(person=pending, role__permission__gt="").exists()

    def facet_a_referee_wish_gives_the_referee_role_with_results_entry(self, host_client, pending):
        """Ruling AO: a Referee wish pre-ticks the referee role: a pickerless approve gives it, and
        it grants no capability (a referee edits only their own matches)."""
        tournament = pending.tournament
        tournament.default_roles.clear()
        _decide(host_client, pending, "approve")
        assert held_keys(tournament, pending.user) == set()
        assert RoleAssignment.objects.get(person=pending).role == referee_role(tournament)
        referee = Referee.objects.get(person=pending)
        assert referee.active
        assert list(referee.league_eligibilities.values_list("league__abbrev", flat=True)) == [
            "SIR"
        ]
        assert not staff_snapshot(pending.user, tournament).caps(None, "soccer")


class TestWhoMayDecide(Scenario, shared=("tournament", "pending")):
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
        return signed_in(user)

    def facet_only_the_committee_of_the_sport_decides_when_the_volunteers_may_not(
        self, tournament, pending
    ):
        # Committee scope alone: a role holder is an approved person, so the volunteers'
        # setting would let every one of them decide (and make the rescue committee a peer
        # decider, Ruling P).
        change(tournament, volunteers_may_decide_requests=False)
        dashboard = url("dashboard", tournament)
        for role in ("rescue.committee", "soccer.inspector"):
            response = _decide(self._as(tournament, role), pending, "approve")
            assert response.status_code == 403, role
            pending.refresh_from_db()
            assert pending.status == "applied", role
        page = self._as(tournament, "soccer.committee").get(dashboard)
        assert [r.pk for r in page.context["decidable_requests"]] == [pending.pk]
        page = self._as(tournament, "rescue.committee").get(dashboard)
        assert page.context["decidable_requests"] == []
        response = _decide(self._as(tournament, "soccer.committee"), pending, "approve")
        assert response.status_code == 302
        pending.refresh_from_db()
        assert pending.status == "approved"

    def facet_a_committee_decides_a_request_naming_no_league(self, tournament):
        req = make_applicant(tournament=tournament, referee=False)  # no wishes at all
        client = self._as(tournament, "rescue.committee")
        assert _decide(client, req, "decline").status_code == 302

    def facet_a_volunteer_without_a_role_of_a_sport_may_not(self, tournament, pending):
        client = self._as(tournament, volunteer=True)
        assert _decide(client, pending, "approve").status_code == 403

    def facet_a_volunteer_of_another_tournament_may_not(self, tournament, pending):
        other = TournamentFactory()
        client = self._as(other, volunteer=True)
        # Linked only to another tournament: this private one is a 404 to them.
        assert _decide(client, pending, "approve").status_code == 404

    def facet_a_peer_acceptance_follows_the_self_added_setting(self, tournament, pending):
        # The peer holds a role, so there is something to pass on (Q11a).
        peer = self._as(tournament, volunteer=True)
        give_permission(
            Person.objects.get(tournament=tournament, status="approved").user,
            tournament,
            "soccer.inspector",
        )
        _decide(peer, pending, "approve")
        assert held_keys(tournament, pending.user)
        other = make_applicant(tournament=tournament)
        change(tournament, default_roles_for_self_added=False)
        _decide(self._as(tournament, "soccer.inspector", volunteer=True), other, "approve")
        assert not held_keys(tournament, other.user)
        assert tournament.people.filter(user=other.user).exists()  # still a volunteer

    def facet_approved_without_refereeing_sees_the_approval(self, tournament, pending):
        """A peer who is no referee approves someone who offered to referee: no referee seat,
        and their page says they are approved, above the form to change anything."""
        change(tournament, is_public=True)
        _decide(self._as(tournament, "soccer.inspector"), pending, "approve")
        assert not Referee.objects.filter(person=pending).exists()
        response = signed_in(pending.user).get(volunteer_url(tournament))
        html = response.content.decode()
        assert "approved your request" in html and 'name="first_name"' in html
        assert "You are a volunteer" in html

    def facet_a_host_acceptance_ignores_the_self_added_setting(
        self, tournament, pending, host_client
    ):
        change(tournament, default_roles_for_self_added=False)
        _decide(host_client, pending, "approve")
        assert held_keys(tournament, pending.user)


class TestVolunteersOfTheSport(Scenario, shared=("tournament", "inspector")):
    """Ruling AW: a volunteer decides only applications of a sport they hold a role of, and
    gives only roles of that sport they hold themselves."""

    @pytest.fixture
    def inspector(self, tournament):
        return make_caller("soccer.inspector", tournament)

    def facet_they_see_and_decide_their_sport_only(self, tournament, inspector):
        soccer = _apply(tournament, "Soccerfan", permission_role(tournament, "soccer.inspector"))
        rescue = _apply(tournament, "Rescuefan", permission_role(tournament, "rescue.judge"))
        nothing = _apply(tournament, "Nowish")
        client = signed_in(inspector)
        dashboard = client.get(url("dashboard", tournament))
        assert [p.pk for p in dashboard.context["decidable_requests"]] == [soccer.pk]
        for other in (rescue, nothing):
            assert _decide(client, other, "approve").status_code == 403
            other.refresh_from_db()
            assert other.status == "applied"
        assert _decide(client, soccer, "approve").status_code == 302
        soccer.refresh_from_db()
        assert soccer.status == "approved"

    def facet_the_picker_offers_only_their_own_roles_and_a_forged_role_gives_nothing(
        self, tournament, inspector
    ):
        inspector_role = permission_role(tournament, "soccer.inspector")
        applicant = _apply(tournament, "Soccerfan", referee_role(tournament), inspector_role)
        client = signed_in(inspector)
        dashboard = client.get(url("dashboard", tournament))
        [row] = dashboard.context["decidable_requests"]
        assert [int(tick.key) for tick in row.role_picks] == [inspector_role.pk]
        others = [
            permission_role(tournament, f"soccer.{key}").pk for key in ("reviewer", "committee")
        ]
        for forged in ([referee_role(tournament).pk], [*others, "host"]):
            _decide(
                client,
                applicant,
                "approve",
                roles_shown="1",
                roles=[inspector_role.pk, *forged],
            )
            applicant.refresh_from_db()
            assert applicant.status == "applied"
            assert not RoleAssignment.objects.filter(person=applicant).exists()

    def _granted(self, client, applicant, *roles):
        """The status and the roles of ``applicant`` once ``roles`` are ticked and approved:
        a role the picker does not offer refuses the approval."""
        _decide(
            client,
            applicant,
            "approve",
            roles_shown="1",
            roles=[role.pk for role in roles],
        )
        applicant.refresh_from_db()
        given = RoleAssignment.objects.filter(person=applicant).values_list("role", flat=True)
        return applicant.status, set(given)

    def facet_a_two_sport_decider_gives_only_the_applications_sport(self, tournament):
        judge_role = permission_role(tournament, "rescue.judge")
        for held in ("soccer.inspector", "soccer.committee"):
            decider = make_caller(held, tournament)
            give_permission(decider, tournament, "rescue.judge")
            forged = permission_role(tournament, held)
            applicant = _apply(tournament, "Rescuefan", judge_role)
            client = signed_in(decider)
            dashboard = client.get(url("dashboard", tournament))
            [row] = dashboard.context["decidable_requests"]
            assert [int(tick.key) for tick in row.role_picks] == [judge_role.pk], held
            assert self._granted(client, applicant, forged, judge_role) == ("applied", set()), held
            assert self._granted(client, applicant, judge_role) == (
                "approved",
                {judge_role.pk},
            ), held
