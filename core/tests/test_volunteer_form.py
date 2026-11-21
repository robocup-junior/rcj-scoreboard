"""The volunteer form (``/t/<slug>/volunteer/``): applying, its status, and the decisions."""

import datetime
import re
import time
import types
from urllib.parse import quote

import django_ratelimit.core
import pytest
from django.core.cache import cache
from django.db import transaction
from django.test import Client
from django.urls import reverse
from django.utils import timezone
from sesame.utils import get_query_string

from core.applications import record_application
from core.models import JoinLink, PendingToast
from core.models_people import Person, RoleAssignment
from core.people import permission_role, referee_role
from core.tests.factories import (
    LeagueFactory,
    PersonFactory,
    RoleFactory,
    TournamentMembershipFactory,
    UserFactory,
    make_applicant,
)
from core.views import volunteer_form as volunteer_views
from core.views.auth import SESSION_CHALLENGE_KEY, SESSION_NEXT_KEY
from core.views.volunteer_form import VolunteerFormView
from soccer.tests.factories import RefereeFactory
from tests.helpers import (
    assert_access,
    give_permission,
)

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _clear_ratelimit_cache():
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def _freeze_ratelimit_window(monkeypatch):
    """Keep every request in one epoch-aligned rate-limit window (see test_auth_views)."""
    frozen = time.time()
    monkeypatch.setattr(django_ratelimit.core, "time", types.SimpleNamespace(time=lambda: frozen))


@pytest.fixture
def volunteer(client):
    user = UserFactory(first_name="Grace", last_name="Hopper")
    client.force_login(user)
    return user


@pytest.fixture
def runner(public_tournament):
    return RoleFactory(tournament=public_tournament, name="Runner")


def _url(tournament):
    return reverse("tournament:volunteer_form", kwargs={"slug": tournament.slug})


def _my_matches(tournament):
    return reverse("tournament:my_matches", kwargs={"slug": tournament.slug})


def _payload(**overrides):
    return {"first_name": "Grace", "last_name": "Hopper", **overrides}


def _wishes(*roles):
    """The ranked picker's POST: ``wish_roles_<pk>=<rank>``, best first."""
    return {f"wish_roles_{role.pk}": str(rank) for rank, role in enumerate(roles, start=1)}


def _day(tournament, n):
    return (tournament.start_date + datetime.timedelta(days=n)).isoformat()


class TestAccess:
    def test_public_tournament(self, client_for, public_tournament):
        assert_access(
            client_for,
            _url(public_tournament),
            anon="login",
            viewer=200,
            referee=302,
            # Someone who already holds a role is sent back to the Dashboard (VA-03).
            scorer=302,
            host=302,
            region_admin=302,
        )

    def test_anonymous_visitor_is_sent_to_sign_in_and_back(self, client, public_tournament):
        url = _url(public_tournament)
        response = client.get(url)
        login = reverse("accounts:login")
        assert response["Location"] == f"{login}?next={quote(url)}"
        user = UserFactory()
        client.post(login, {"email": user.email, "next": url})
        assert client.session[SESSION_NEXT_KEY] == url
        challenge = client.session[SESSION_CHALLENGE_KEY]
        verify = reverse("accounts:verify")
        back = client.get(f"{verify}{get_query_string(user)}&challenge={challenge}")
        assert back["Location"] == url
        assert b'name="wish_roles_' in client.get(url).content

    def test_private_tournament_is_hidden_and_closed(self, client_for, tournament):
        # Outsiders cannot tell it exists; members see that requests are closed.
        assert_access(client_for, _url(tournament), anon=404, viewer=404, referee=302, host=404)
        response = client_for("viewer").get(_url(tournament))
        assert b"not taking volunteer requests" in response.content

    @pytest.mark.parametrize("state", ["setting_off", "archived"])
    @pytest.mark.parametrize("method", ["get", "post"])
    def test_closed_tournament_shows_closed_page(
        self, client, volunteer, public_tournament, runner, state, method
    ):
        if state == "setting_off":
            public_tournament.accept_volunteer_requests = False
        else:
            public_tournament.is_archived = True
        public_tournament.save()
        response = getattr(client, method)(_url(public_tournament), _payload(**_wishes(runner)))
        assert response.status_code == 404
        assert b"not taking volunteer requests" in response.content
        assert b'name="first_name"' not in response.content
        assert not Person.objects.exists()

    @pytest.mark.parametrize("state", ["setting_off", "archived"])
    def test_closed_shows_before_signing_in(self, client, public_tournament, state):
        """A stale printed QR code says so without a sign-in round trip through the inbox."""
        if state == "setting_off":
            public_tournament.accept_volunteer_requests = False
        else:
            public_tournament.is_archived = True
        public_tournament.save()
        url = _url(public_tournament)
        response = client.get(url)
        assert response.status_code == 404
        html = response.content.decode()
        assert "not taking volunteer requests" in html
        assert 'name="first_name"' not in html
        # Someone who already asked can still sign in to see their request.
        assert f'href="{reverse("accounts:login")}?next={quote(url)}"' in html

    def test_missing_tournament_404s(self, client, volunteer):
        url = reverse("tournament:volunteer_form", kwargs={"slug": "nope"})
        assert client.get(url).status_code == 404


class TestForm:
    def test_breadcrumb_ends_in_application_once(self, client, volunteer, public_tournament):
        html = client.get(_url(public_tournament)).content.decode()
        assert html.count('<span class="cur">Volunteer</span>') == 1
        assert '<span class="cur">Application</span>' in html

    def test_prefills_names_and_offers_the_roles_and_days(
        self, client, volunteer, public_tournament, runner
    ):
        league = LeagueFactory(tournament=public_tournament, abbrev="IR", name="Infrared")
        RoleFactory(tournament=public_tournament, league=league, name="Judge")
        response = client.get(_url(public_tournament))
        html = response.content.decode()
        assert 'value="Grace"' in html and 'value="Hopper"' in html
        form = response.context["form"]
        labels = [label for _, label in form.fields["wish_roles"].choices]
        assert "Runner" in labels and "IR Judge" in labels and "Soccer: Referee" in labels
        # Committee seats are not something to apply for.
        assert "Soccer committee" not in labels
        assert form.fields["wish_roles"].required
        assert [value for value, _ in form.fields["days_available"].choices] == [
            _day(public_tournament, n) for n in range(3)
        ]
        for name in ("gender", "age", "tshirt_size", "languages", "application_note"):
            assert f'name="{name}"' in html
        # No league lists: a referee offer is a wish of the Referee role.
        assert "leagues" not in form.fields

    def test_a_rescue_tournament_offers_its_judge_role(self, client, volunteer, public_tournament):
        """Judge roles carry a permission; they are still something to apply for."""
        LeagueFactory(tournament=public_tournament, league_type="rescue", abbrev="RL")
        judge = permission_role(public_tournament, "rescue.judge")
        form = client.get(_url(public_tournament)).context["form"]
        assert judge in form.fields["wish_roles"].queryset

    def test_submit_creates_applied_person_with_wishes(
        self, client, volunteer, public_tournament, runner
    ):
        league = LeagueFactory(tournament=public_tournament, abbrev="IR", name="Infrared")
        judge = RoleFactory(tournament=public_tournament, league=league, name="Judge")
        host = TournamentMembershipFactory(tournament=public_tournament, role="host").user
        TournamentMembershipFactory(
            tournament=public_tournament, role="host", user=UserFactory(is_active=False)
        )
        give_permission(UserFactory(), public_tournament, "soccer.inspector")
        response = client.post(
            _url(public_tournament),
            _payload(
                first_name="Gracie",
                **_wishes(judge, referee_role(public_tournament), runner),
                gender="female",
                age="34",
                days_available=[_day(public_tournament, 0), _day(public_tournament, 2)],
                tshirt_size="m",
                languages=["English", "German"],
                application_note="Refereed at RoboCup 2025.",
            ),
        )
        assert response.status_code == 302
        assert response["Location"] == _url(public_tournament)
        person = Person.objects.get(user=volunteer)
        assert (person.tournament, person.status) == (public_tournament, "applied")
        assert (person.first_name, person.last_name) == ("Gracie", "Hopper")
        assert person.preferred_roles == [
            {"rank": 1, "role_name": "Judge", "league": "Infrared"},
            {"rank": 2, "role_name": "Referee", "league": None},
            {"rank": 3, "role_name": "Runner", "league": None},
        ]
        assert person.offers_to_referee is True and person.applied_at is not None
        assert (person.gender, person.age, person.tshirt_size) == ("female", 34, "m")
        assert person.days_available == [_day(public_tournament, 0), _day(public_tournament, 2)]
        assert person.languages == "English, German"
        assert person.application_note == "Refereed at RoboCup 2025."
        assert person.email == volunteer.email
        toasts = PendingToast.objects.all()
        assert [t.recipient for t in toasts] == [host]
        assert toasts[0].text == f"Gracie Hopper asked to volunteer at {public_tournament.name}."
        # Applying makes nobody a referee or gives a role yet.
        assert not public_tournament.referees.exists()
        assert not RoleAssignment.objects.filter(person=person).exists()

    def test_a_host_makes_no_request_and_gets_no_toast(
        self, client, volunteer, public_tournament, runner
    ):
        # VA-03: someone who already holds a role has no use for a volunteer request.
        TournamentMembershipFactory(tournament=public_tournament, user=volunteer, role="host")
        response = client.post(_url(public_tournament), _payload(**_wishes(runner)))
        assert response.status_code == 302
        assert not Person.objects.filter(user=volunteer).exists()
        assert not PendingToast.objects.exists()

    def test_a_first_wish_is_required(self, client, volunteer, public_tournament):
        response = client.post(_url(public_tournament), _payload())
        assert response.status_code == 200
        assert "wish_roles" in response.context["form"].errors
        assert not Person.objects.exists()

    def test_wishes_keep_the_typed_order(self, client, volunteer, public_tournament, runner):
        """Without the script the ranks are typed; gaps and the POST order do not matter."""
        referee = referee_role(public_tournament)
        client.post(
            _url(public_tournament),
            _payload(**{f"wish_roles_{runner.pk}": "5", f"wish_roles_{referee.pk}": "2"}),
        )
        person = Person.objects.get(user=volunteer)
        assert [wish["role_name"] for wish in person.preferred_roles] == ["Referee", "Runner"]

    def test_languages_come_from_the_list(self, client, volunteer, public_tournament, runner):
        response = client.post(
            _url(public_tournament), _payload(**_wishes(runner), languages=["Klingon"])
        )
        assert "languages" in response.context["form"].errors
        assert not Person.objects.exists()

    def test_a_foreign_role_or_day_is_rejected(self, client, volunteer, public_tournament, runner):
        response = client.post(
            _url(public_tournament),
            _payload(
                **_wishes(RoleFactory()),
                days_available=[
                    (public_tournament.end_date + datetime.timedelta(days=1)).isoformat()
                ],
            ),
        )
        errors = response.context["form"].errors
        assert "wish_roles" in errors and "days_available" in errors
        assert not Person.objects.exists()

    def test_age_and_note_are_capped(self, client, volunteer, public_tournament, runner):
        response = client.post(
            _url(public_tournament),
            _payload(**_wishes(runner), age="9", application_note="x" * 1001),
        )
        errors = response.context["form"].errors
        assert "age" in errors and "application_note" in errors
        assert not Person.objects.exists()


class TestStatus:
    def test_a_pending_request_shows_its_status_instead_of_the_form(
        self, client, volunteer, public_tournament
    ):
        ir = LeagueFactory(tournament=public_tournament, abbrev="IR")
        req = make_applicant(
            tournament=public_tournament,
            user=volunteer,
            application_note="Weekends only",
            leagues=[ir],
        )
        response = client.get(_url(public_tournament))
        html = response.content.decode()
        assert response.status_code == 200
        assert response.context["volunteer_request"] == req
        assert "pending" in html and "Weekends only" in html and "<code>IR</code>" in html
        assert 'name="first_name"' not in html

    def test_a_second_request_while_one_is_pending_is_refused(
        self, client, volunteer, public_tournament, runner
    ):
        make_applicant(tournament=public_tournament, user=volunteer)
        response = client.post(_url(public_tournament), _payload(**_wishes(runner)))
        assert response.status_code == 200
        assert "volunteer_request" in response.context
        assert Person.objects.count() == 1

    def test_a_double_submit_keeps_one_pending_request(
        self, client, volunteer, public_tournament, runner, monkeypatch
    ):
        """The second POST of a double click passes the status check before the first commits."""
        make_applicant(tournament=public_tournament, user=volunteer)
        monkeypatch.setattr(VolunteerFormView, "person", None)
        response = client.post(_url(public_tournament), _payload(**_wishes(runner)))
        assert response["Location"] == _url(public_tournament)
        assert Person.objects.count() == 1
        assert not PendingToast.objects.exists()

    def test_pending_status_stays_visible_once_requests_close(
        self, client, volunteer, public_tournament
    ):
        make_applicant(tournament=public_tournament, user=volunteer)
        public_tournament.accept_volunteer_requests = False
        public_tournament.save()
        response = client.get(_url(public_tournament))
        assert response.status_code == 200
        assert "volunteer_request" in response.context

    @pytest.mark.parametrize("method", ["get", "post"])
    def test_a_linked_referee_goes_to_my_matches(
        self, client, volunteer, public_tournament, method
    ):
        RefereeFactory(tournament=public_tournament, person__user=volunteer)
        response = getattr(client, method)(_url(public_tournament), _payload())
        assert response["Location"] == _my_matches(public_tournament)
        assert not Person.objects.filter(status="applied").exists()  # no application made

    def test_an_approved_referee_sees_the_approval(self, client, volunteer, public_tournament):
        req = make_applicant(tournament=public_tournament, user=volunteer, status="approved")
        RefereeFactory(tournament=public_tournament, person=req)
        response = client.get(_url(public_tournament))
        assert response.status_code == 200
        assert response.context["volunteer_request"] == req
        assert _my_matches(public_tournament).encode() in response.content

    def test_declined_person_reapplies(self, client, volunteer, public_tournament, runner):
        person = make_applicant(
            tournament=public_tournament,
            user=volunteer,
            status="declined",
            decided_by=UserFactory(),
        )
        response = client.get(_url(public_tournament))
        assert b"declined your request" in response.content
        assert b"You can send a new one" in response.content
        assert b'name="first_name"' in response.content
        client.post(
            _url(public_tournament),
            _payload(**_wishes(runner), days_available=[_day(public_tournament, 1)]),
        )
        # Asking again puts the same person back on the wait list, with what they sent now.
        [person] = Person.objects.filter(user=volunteer)
        assert (person.status, person.decided_by, person.decided_at) == ("applied", None, None)
        assert person.preferred_roles == [{"rank": 1, "role_name": "Runner", "league": None}]
        assert person.days_available == [_day(public_tournament, 1)]

    def test_asking_again_prefills_the_last_wishes_and_details(
        self, client, volunteer, public_tournament, runner
    ):
        make_applicant(
            tournament=public_tournament,
            user=volunteer,
            status="declined",
            application_note="Refereed 2025.",
            languages="English, Elvish",
            tshirt_size="l",
            days_available=[_day(public_tournament, 1)],
        )
        person = Person.objects.get(user=volunteer)
        person.preferred_roles = [
            {"rank": 1, "role_name": "Runner", "league": None},
            {"rank": 2, "role_name": "Referee", "league": None},
        ]
        person.save()
        response = client.get(_url(public_tournament))
        form = response.context["form"]
        assert form.initial["wish_roles"] == [runner, referee_role(public_tournament)]
        # A language typed before the list stays picked, as an extra choice.
        assert form.initial["languages"] == ["English", "Elvish"]
        assert ("Elvish", "Elvish") in form.fields["languages"].choices
        assert form.initial["application_note"] == "Refereed 2025."
        assert form.initial["tshirt_size"] == "l"
        assert form.initial["days_available"] == [_day(public_tournament, 1)]
        assert (form.initial["first_name"], form.initial["last_name"]) == ("Ada", person.last_name)
        html = response.content.decode()
        assert re.search(rf'value="{_day(public_tournament, 1)}"[^>]*checked', html)
        assert "Refereed 2025.</textarea>" in html

    def test_a_denial_shows_when_requests_are_closed(self, client, volunteer, public_tournament):
        make_applicant(tournament=public_tournament, user=volunteer, status="declined")
        public_tournament.accept_volunteer_requests = False
        public_tournament.save()
        response = client.get(_url(public_tournament))
        assert response.status_code == 404
        assert b"declined your request" in response.content
        assert b"You can send a new one" not in response.content

    def test_an_approved_user_who_is_no_longer_a_referee_may_ask_again(
        self, client, volunteer, public_tournament
    ):
        req = make_applicant(tournament=public_tournament, user=volunteer, status="approved")
        RefereeFactory(tournament=public_tournament, person=req, active=False)
        response = client.get(_url(public_tournament))
        assert b'name="first_name"' in response.content

    def test_approved_person_keeps_status_and_roles(
        self, client, volunteer, public_tournament, runner
    ):
        """Review Focus 5: an approved applicant who lost their referee seat and sends the
        form again stays approved with their roles; the changed wishes wait for a decider."""
        host = UserFactory()
        decided = timezone.now() - datetime.timedelta(days=3)
        person = make_applicant(
            tournament=public_tournament,
            user=volunteer,
            status="approved",
            applied_at=decided,
            decided_at=decided,
            decided_by=host,
        )
        RefereeFactory(tournament=public_tournament, person=person, active=False)
        inspector = permission_role(public_tournament, "soccer.inspector")
        RoleAssignment.objects.create(person=person, role=inspector)
        response = client.post(
            _url(public_tournament),
            _payload(
                first_name="Changed",
                **_wishes(referee_role(public_tournament), runner),
                tshirt_size="xl",
            ),
        )
        assert response["Location"] == reverse(
            "tournament:dashboard", kwargs={"slug": public_tournament.slug}
        )
        person.refresh_from_db()
        assert (person.status, person.decided_by, person.decided_at, person.applied_at) == (
            "approved",
            host,
            decided,
            decided,
        )
        assert person.first_name == "Ada"
        assert list(person.assignments.values_list("role", flat=True)) == [inspector.pk]
        assert person.preferred_roles == [
            {"rank": 1, "role_name": "Referee", "league": None},
            {"rank": 2, "role_name": "Runner", "league": None},
        ]
        assert person.tshirt_size == "xl"
        assert person.wishes_changed_at is not None
        assert not PendingToast.objects.exists()

    def test_an_approved_user_approved_without_refereeing_sees_the_approval(
        self, client, volunteer, public_tournament
    ):
        make_applicant(tournament=public_tournament, user=volunteer, status="approved")
        response = client.get(_url(public_tournament))
        assert b"approved your request" in response.content
        assert b'name="first_name"' not in response.content


@pytest.mark.usefixtures("_freeze_ratelimit_window")
class TestRateLimit:
    def test_submissions_are_limited_per_user(self, client, volunteer, public_tournament):
        for _ in range(10):  # every POST below misses its first wish
            assert client.post(_url(public_tournament), _payload()).status_code == 200
        response = client.post(_url(public_tournament), _payload())
        assert response.status_code == 429
        assert b"too many volunteer requests" in response.content
        # Reading the page is not limited, and other users are not affected.
        assert client.get(_url(public_tournament)).status_code == 200
        other = Client()
        other.force_login(UserFactory())
        assert other.post(_url(public_tournament), _payload()).status_code == 200

    def test_status_checks_do_not_count(self, client, volunteer, public_tournament):
        make_applicant(tournament=public_tournament, user=volunteer)
        for _ in range(11):
            assert client.post(_url(public_tournament), _payload()).status_code == 200


def _referee_list(tournament):
    return reverse("tournament:referee_list", kwargs={"slug": tournament.slug})


class TestApprovalExplainsRoles:
    def test_an_empty_list_says_hosts_can_add_referees_themselves(self, client_for, tournament):
        html = client_for("host").get(_referee_list(tournament)).content.decode()
        assert "Add one yourself" in html and "approve the requests" in html


class TestHomeShowsPendingRequest:
    def test_requester_sees_the_pending_state(self, client):
        request = make_applicant()
        client.force_login(request.user)
        html = client.get(reverse("core:home")).content.decode()
        assert "Waiting for approval" in html
        assert request.tournament.name in html

    def test_a_decided_request_is_not_shown(self, client):
        request = make_applicant(status="declined")
        client.force_login(request.user)
        assert "Waiting for approval" not in client.get(reverse("core:home")).content.decode()


class TestDashboardCount:
    def _html(self, client, tournament):
        url = reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
        return client.get(url).content.decode()

    def test_hosts_see_the_pending_count(self, client_for, tournament):
        make_applicant(tournament=tournament)
        make_applicant(tournament=tournament)
        make_applicant(tournament=tournament, status="approved")
        html = self._html(client_for("host"), tournament)
        assert 'title="Waiting for approval (2)"' in html
        assert "awaiting your review" not in html

    @pytest.mark.parametrize("role", ["scorer", "referee", "anon"])
    def test_others_do_not(self, client_for, public_tournament, role):
        make_applicant(tournament=public_tournament)
        assert "awaiting your review" not in self._html(client_for(role), public_tournament)

    def test_nothing_without_pending_requests(self, client_for, tournament):
        assert "awaiting your review" not in self._html(client_for("host"), tournament)


class TestTournamentPage:
    """The public "volunteer" panel with its QR code on the tournament dashboard."""

    def _html(self, client, tournament):
        url = reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
        return client.get(url).content.decode()

    @pytest.mark.parametrize("role", ["anon", "viewer", "referee"])
    def test_everyone_sees_it_on_a_public_tournament(self, client_for, public_tournament, role):
        html = self._html(client_for(role), public_tournament)
        link = f"http://testserver{_url(public_tournament)}"
        assert 'id="volunteer-title">Volunteer<' in html
        assert f'value="{link}"' in html
        assert f'href="{link}"' in html
        assert 'class="join-qr-svg"' in html
        assert 'data-copy-target="volunteer-url"' in html
        assert html.count("js/join_link.js") == 1

    def test_it_comes_after_the_leagues(self, client_for, public_tournament):
        """Signed-out spectators have no sidebar; the leagues panel is their way to standings."""
        league = LeagueFactory(tournament=public_tournament, abbrev="IR")
        html = self._html(client_for("anon"), public_tournament)
        league_url = reverse(
            "tournament:league_detail", kwargs={"slug": public_tournament.slug, "abbrev": "IR"}
        )
        assert league.name in html
        assert html.index(f'href="{league_url}"') < html.index('id="volunteer-title"')

    @pytest.mark.parametrize("state", ["private", "setting_off", "archived"])
    def test_hidden_while_requests_are_closed(self, client_for, public_tournament, state):
        if state == "private":
            public_tournament.is_public = False
        elif state == "setting_off":
            public_tournament.accept_volunteer_requests = False
        else:
            public_tournament.is_archived = True
        public_tournament.save()
        html = self._html(client_for("host"), public_tournament)
        assert 'id="volunteer-title"' not in html
        assert _url(public_tournament) not in html
        assert 'class="join-qr-svg"' not in html
        assert "js/join_link.js" not in html

    def test_loads_the_copy_script_once_beside_the_join_link(self, client_for, public_tournament):
        JoinLink.create_for(public_tournament)
        html = self._html(client_for("referee"), public_tournament)
        assert "Invite people" in html and 'id="volunteer-title">Volunteer<' in html
        assert html.count('class="join-qr-svg"') == 2
        assert html.count("js/join_link.js") == 1

    def test_each_qr_code_says_which_link_it_is(self, client_for, public_tournament):
        """Both codes on one page need distinct accessible names for screen readers."""
        JoinLink.create_for(public_tournament)
        html = self._html(client_for("referee"), public_tournament)
        assert re.findall(r"<title>([^<]*)</title>", html.split("</head>", 1)[1]) == [
            "QR code for the join link Referees",
            "QR code for the volunteer form link",
        ]


class TestAcceptingMakesAVolunteer:
    """#354: accepting a request approves the person (and makes a referee if they offered)."""

    def test_an_existing_volunteer_is_reused(self, client, volunteer, public_tournament):
        existing = Person.objects.create(
            tournament=public_tournament, first_name="G", last_name="H", email=volunteer.email
        )
        client.post(_url(public_tournament), _payload(**_wishes(referee_role(public_tournament))))
        existing.refresh_from_db()
        assert existing.user == volunteer
        # Someone a host already added keeps their status and name; the wishes are updated.
        assert (existing.status, existing.first_name, existing.offers_to_referee) == (
            "approved",
            "G",
            True,
        )
        assert public_tournament.people.count() == 1

    def test_an_approved_person_keeps_decision_wishes_and_referee_offer(
        self, client, volunteer, public_tournament
    ):
        ir = LeagueFactory(tournament=public_tournament, abbrev="IR")
        vis = LeagueFactory(tournament=public_tournament, abbrev="VIS")
        host = UserFactory()
        applied_at = timezone.now() - datetime.timedelta(days=3)
        person = make_applicant(
            tournament=public_tournament,
            user=volunteer,
            status="approved",
            applied_at=applied_at,
            decided_by=host,
            decided_at=applied_at,
            leagues=[ir],
        )
        with transaction.atomic():
            record_application(
                public_tournament,
                volunteer,
                first_name="X",
                last_name="Y",
                leagues=[vis, ir],
                referee=False,
            )
            volunteer_views.approve(person, decided_by=UserFactory())
        person.refresh_from_db()
        assert (person.status, person.decided_by, person.decided_at) == (
            "approved",
            host,
            applied_at,
        )
        # applied_at stays; the new wishes wait for a decider on the Approved tab (Ruling G).
        assert person.applied_at == applied_at and person.offers_to_referee is True
        assert person.wishes_changed_at is not None
        # Leagues sent without an offer to referee stay wishes (Volunteer ones).
        assert person.wish_leagues() == [ir, vis]
        assert person.wish_leagues("Volunteer") == [vis]

    def test_without_a_referee_wish_there_is_no_offer(
        self, client, volunteer, public_tournament, runner
    ):
        client.post(_url(public_tournament), _payload(**_wishes(runner)))
        assert public_tournament.people.get(user=volunteer).offers_to_referee is False

    def test_an_approved_person_keeps_the_details_they_leave_blank(
        self, volunteer, public_tournament, runner
    ):
        person = make_applicant(
            tournament=public_tournament,
            user=volunteer,
            status="approved",
            tshirt_size="l",
            languages="German",
            days_available=[_day(public_tournament, 0)],
        )
        details = {
            "gender": "",
            "age": None,
            "days_available": [],
            "tshirt_size": "",
            "languages": "English",
            "application_note": "",
        }
        with transaction.atomic():
            record_application(
                public_tournament,
                volunteer,
                first_name="X",
                last_name="Y",
                wishes=[runner],
                details=details,
            )
        person.refresh_from_db()
        assert (person.status, person.tshirt_size, person.languages) == ("approved", "l", "English")
        assert person.days_available == [_day(public_tournament, 0)]
        assert person.preferred_roles[-1]["role_name"] == "Runner"


class TestDaysAvailable:
    """The stored days are ISO dates of the tournament (the model checks every writer)."""

    def test_days_outside_the_tournament_are_refused(self, public_tournament):
        from django.core.exceptions import ValidationError

        person = PersonFactory(tournament=public_tournament)
        person.days_available = [_day(public_tournament, 0)]
        person.full_clean()
        after = (public_tournament.end_date + datetime.timedelta(days=1)).isoformat()
        for bad in ([after], ["14 March"], "2026-01-01", [1]):
            person.days_available = bad
            with pytest.raises(ValidationError) as caught:
                person.full_clean()
            assert "days_available" in caught.value.message_dict

    def test_days_kept_from_before_the_tournament_moved_block_no_other_edit(
        self, public_tournament
    ):
        """Only days being written are checked: moving the tournament must not lock the
        People form or a CSV re-import of someone who picked the old days."""
        person = PersonFactory(
            tournament=public_tournament, days_available=[_day(public_tournament, 0)]
        )
        public_tournament.start_date += datetime.timedelta(days=30)
        public_tournament.end_date += datetime.timedelta(days=30)
        public_tournament.save()
        person = Person.objects.get(pk=person.pk)
        person.first_name = "Renamed"
        person.full_clean()
