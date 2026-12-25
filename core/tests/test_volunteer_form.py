"""The volunteer form (``/t/<slug>/volunteer/``): applying, its status, and the decisions."""

import datetime
import re
from urllib.parse import quote

import pytest
from django.db import transaction
from django.utils import timezone

from core.models import JoinLink, PendingToast
from core.models.hours import tournament_tz
from core.people.applications import record_application
from core.people.availability import day_picks, save_days
from core.people.models import Person, RoleAssignment
from core.people.service import permission_role, referee_role, set_status
from core.tests.factories import (
    LeagueFactory,
    RoleFactory,
    TournamentMembershipFactory,
    UserFactory,
    make_applicant,
)
from core.tests.volunteer_form_helpers import TICK, volunteer_url, wishes
from core.tests.volunteer_form_helpers import volunteer as volunteer
from core.views.volunteer_form import VolunteerFormView
from soccer.tests.factories import RefereeFactory
from tests.facets import scenario
from tests.helpers import (
    change,
    get_home,
    give_permission,
    signed_in,
    url,
)

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


@pytest.fixture
def runner(public_tournament):
    return RoleFactory(tournament=public_tournament, name="Runner")


def _payload(**overrides):
    return {"first_name": "Grace", "last_name": "Hopper", **TICK, **overrides}


def _day(tournament, n):
    return (tournament.start_date + datetime.timedelta(days=n)).isoformat()


def _stored_days(person):
    """The ISO days the person's availability rows start on."""
    return sorted(day.isoformat() for day in day_picks(person))


def facet_anonymous_visitor_is_sent_to_sign_in_and_back(client, public_tournament):
    client.logout()
    page_url = volunteer_url(public_tournament)
    response = client.get(page_url)
    login = url("accounts:login")
    assert response["Location"] == f"{login}?next={quote(page_url)}"


@pytest.mark.parametrize("state", ["setting_off", "archived"])
def facet_a_closed_tournament_refuses_a_post_and_says_so_before_signing_in(
    client, volunteer, public_tournament, runner, state
):
    """A stale printed QR code says so without a sign-in round trip through the inbox."""
    page_url = volunteer_url(public_tournament)
    change(
        public_tournament,
        accept_volunteer_requests=state != "setting_off",
        is_archived=state == "archived",
    )

    response = client.post(page_url, _payload(**wishes(runner)))
    assert response.status_code == 404
    assert b"not taking volunteer requests" in response.content
    assert b'name="first_name"' not in response.content
    assert not Person.objects.exists()

    client.logout()
    response = client.get(page_url)
    assert response.status_code == 404
    html = response.content.decode()
    assert "not taking volunteer requests" in html
    assert 'name="first_name"' not in html
    # Someone who already asked can still sign in to see their request.
    assert f'href="{url("accounts:login")}?next={quote(page_url)}"' in html


def facet_after_the_closing_day_a_banner_says_the_application_is_late(
    client, volunteer, public_tournament
):
    today = timezone.localdate(timezone=tournament_tz(public_tournament))
    change(public_tournament, volunteer_applications_close_on=today)
    assert "data-late-banner" not in client.get(volunteer_url(public_tournament)).content.decode()

    change(public_tournament, volunteer_applications_close_on=today - datetime.timedelta(days=1))
    html = client.get(volunteer_url(public_tournament)).content.decode()
    assert "data-late-banner" in html and "may not consider it" in html


def facet_prefills_names_and_offers_the_roles_and_days(
    client, volunteer, public_tournament, runner
):
    league = LeagueFactory(tournament=public_tournament, abbrev="IR", name="Infrared")
    RoleFactory(tournament=public_tournament, league=league, name="Judge")
    response = client.get(volunteer_url(public_tournament))
    html = response.content.decode()
    assert 'value="Grace"' in html and 'value="Hopper"' in html
    form = response.context["form"]
    labels = [label for _, label in form.fields["wish_roles"].choices]
    assert "Runner" in labels and "IR Judge" in labels and "Soccer: Referee" in labels
    # Committee seats are not something to apply for.
    assert "Soccer committee" not in labels
    assert form.fields["wish_roles"].required
    assert [value for value, _ in form.fields["available_days"].choices] == [
        _day(public_tournament, n) for n in range(3)
    ]
    for name in ("gender", "age", "tshirt_size", "languages", "application_note"):
        assert f'name="{name}"' in html
    # A referee offer is a wish of the Referee role; its card asks the leagues.
    assert "leagues" in form.fields and "organizations" in form.fields


def facet_a_rescue_tournament_offers_its_judge_role(client, volunteer, public_tournament):
    """Judge roles carry a permission; they are still something to apply for."""
    LeagueFactory(tournament=public_tournament, league_type="rescue", abbrev="RL")
    judge = permission_role(public_tournament, "rescue.judge")
    form = client.get(volunteer_url(public_tournament)).context["form"]
    assert judge in form.fields["wish_roles"].queryset


def facet_submit_creates_applied_person_with_wishes(client, volunteer, public_tournament, runner):
    league = LeagueFactory(tournament=public_tournament, abbrev="IR", name="Infrared")
    judge = RoleFactory(tournament=public_tournament, league=league, name="Judge")
    host = TournamentMembershipFactory(tournament=public_tournament, role="host").user
    TournamentMembershipFactory(
        tournament=public_tournament, role="host", user=UserFactory(is_active=False)
    )
    give_permission(UserFactory(), public_tournament, "soccer.inspector")
    response = client.post(
        volunteer_url(public_tournament),
        _payload(
            first_name="Gracie",
            **wishes(judge, referee_role(public_tournament), runner),
            gender="female",
            age="34",
            leagues=[league.pk],
            available_days=[_day(public_tournament, 0), _day(public_tournament, 2)],
            tshirt_size="m",
            languages=["English", "German"],
            application_note="Refereed at RoboCup 2025.",
        ),
    )
    assert response.status_code == 302
    assert response["Location"] == volunteer_url(public_tournament)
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
    assert _stored_days(person) == [_day(public_tournament, 0), _day(public_tournament, 2)]
    assert person.languages == "English, German"
    assert person.application_note == "Refereed at RoboCup 2025."
    assert person.email == volunteer.email
    toasts = PendingToast.objects.all()
    assert [t.recipient for t in toasts] == [host]
    assert toasts[0].text == f"Gracie Hopper asked to volunteer at {public_tournament.name}."
    # Applying makes nobody a referee or gives a role yet.
    assert not public_tournament.referees.exists()
    assert not RoleAssignment.objects.filter(person=person).exists()


def _bad_value_cases(public_tournament, runner):
    after_end = (public_tournament.end_date + datetime.timedelta(days=1)).isoformat()
    return [
        (_payload(), {"wish_roles"}),  # a first wish is required
        (
            _payload(**wishes(RoleFactory()), available_days=[after_end]),
            {"wish_roles", "available_days"},  # a foreign role, a day after the tournament
        ),
        (_payload(**wishes(runner), languages=["Klingon"]), {"languages"}),
        (
            _payload(**wishes(runner), age="9", application_note="x" * 1001),
            {"age", "application_note"},
        ),
    ]


def _assert_refused(client, public_tournament, data, fields):
    response = client.post(volunteer_url(public_tournament), data)
    assert response.status_code == 200
    assert fields <= set(response.context["form"].errors), fields
    assert not Person.objects.exists()


def facet_bad_values_are_refused_and_save_nothing(client, volunteer, public_tournament, runner):
    """The two cases that reach the view's own checks; the field-level ones are the sweep
    ``test_every_bad_value_is_refused``."""
    for data, fields in _bad_value_cases(public_tournament, runner)[:2]:
        _assert_refused(client, public_tournament, data, fields)


def facet_a_pending_request_shows_its_status_instead_of_the_form(
    client, volunteer, public_tournament
):
    ir = LeagueFactory(tournament=public_tournament, abbrev="IR")
    req = make_applicant(
        tournament=public_tournament,
        user=volunteer,
        application_note="Weekends only",
        leagues=[ir],
    )
    response = client.get(volunteer_url(public_tournament))
    html = response.content.decode()
    assert response.status_code == 200
    assert response.context["volunteer_request"] == req
    assert "pending" in html and "Weekends only" in html and "<code>IR</code>" in html
    assert 'name="first_name"' not in html


def facet_a_second_request_while_one_is_pending_is_refused(
    client, volunteer, public_tournament, runner
):
    make_applicant(tournament=public_tournament, user=volunteer)
    response = client.post(volunteer_url(public_tournament), _payload(**wishes(runner)))
    assert response.status_code == 200
    assert "volunteer_request" in response.context
    assert Person.objects.count() == 1


def facet_a_double_submit_keeps_one_pending_request(
    client, volunteer, public_tournament, runner, monkeypatch
):
    """The second POST of a double click passes the status check before the first commits."""
    make_applicant(tournament=public_tournament, user=volunteer)
    with monkeypatch.context() as patch:
        patch.setattr(VolunteerFormView, "person", None)
        response = client.post(volunteer_url(public_tournament), _payload(**wishes(runner)))
    assert response["Location"] == volunteer_url(public_tournament)
    assert Person.objects.count() == 1
    assert not PendingToast.objects.exists()


def facet_pending_status_stays_visible_once_requests_close(client, volunteer, public_tournament):
    make_applicant(tournament=public_tournament, user=volunteer)
    change(public_tournament, accept_volunteer_requests=False)
    response = client.get(volunteer_url(public_tournament))
    assert response.status_code == 200
    assert "volunteer_request" in response.context


def facet_declined_person_cannot_apply_again(client, volunteer, public_tournament, runner):
    make_applicant(
        tournament=public_tournament,
        user=volunteer,
        status="declined",
        decided_by=UserFactory(),
    )
    response = client.post(
        volunteer_url(public_tournament),
        _payload(**wishes(runner), available_days=[_day(public_tournament, 1)]),
        follow=True,
    )
    # The organizers' decision stands: no new application is made.
    assert b"Contact the organizers" in response.content
    [person] = Person.objects.filter(user=volunteer)
    assert person.status == "declined"


def facet_an_old_application_cannot_replace_updated_availability(
    client, volunteer, public_tournament, runner
):
    person = make_applicant(tournament=public_tournament, user=volunteer, status="approved")
    url = volunteer_url(public_tournament)
    token = client.get(url).context["form"]["token"].value()
    save_days(person, {public_tournament.start_date: None})
    response = client.post(url, _payload(**wishes(runner), application_note="Draft", token=token))
    assert response.status_code == 409
    assert response.context["form"]["application_note"].value() == "Draft"
    person.refresh_from_db()
    assert person.application_note != "Draft"
    assert _stored_days(person) == [_day(public_tournament, 0)]


def facet_changing_an_application_prefills_the_last_wishes_and_details(
    client, volunteer, public_tournament, runner
):
    make_applicant(
        tournament=public_tournament,
        user=volunteer,
        status="approved",
        application_note="Refereed 2025.",
        languages="English, Elvish",
        tshirt_size="l",
    )
    person = Person.objects.get(user=volunteer)
    save_days(person, {public_tournament.start_date + datetime.timedelta(days=1): None})
    change(
        person,
        preferred_roles=[
            {"rank": 1, "role_name": "Runner", "league": None},
            {"rank": 2, "role_name": "Referee", "league": None},
        ],
    )
    response = client.get(volunteer_url(public_tournament))
    form = response.context["form"]
    assert form.initial["wish_roles"] == [runner, referee_role(public_tournament)]
    # A language typed before the list stays picked, as an extra choice.
    assert form.initial["languages"] == ["English", "Elvish"]
    assert ("Elvish", "Elvish") in form.fields["languages"].choices
    assert form.initial["application_note"] == "Refereed 2025."
    assert form.initial["tshirt_size"] == "l"
    assert form.initial["available_days"] == [_day(public_tournament, 1)]
    assert (form.initial["first_name"], form.initial["last_name"]) == ("Ada", person.last_name)
    html = response.content.decode()
    assert re.search(rf'value="{_day(public_tournament, 1)}"[^>]*checked', html)
    assert "Refereed 2025.</textarea>" in html


@pytest.mark.parametrize("accepting, status", [(True, 200), (False, 404)])
def facet_a_declined_person_sees_that_it_was_not_accepted_and_no_form(
    client, volunteer, public_tournament, accepting, status
):
    make_applicant(tournament=public_tournament, user=volunteer, status="declined")
    change(public_tournament, accept_volunteer_requests=accepting)
    response = client.get(volunteer_url(public_tournament))
    assert response.status_code == status
    assert b"was not accepted" in response.content
    assert b'name="first_name"' not in response.content


def facet_an_approved_volunteer_reaches_their_page_and_withdraw_when_requests_are_closed(
    client, volunteer, public_tournament
):
    person = make_applicant(
        tournament=public_tournament,
        user=volunteer,
        status="approved",
        referee=False,
        decided_at=None,
    )
    change(public_tournament, accept_volunteer_requests=False)

    response = client.get(volunteer_url(public_tournament))
    html = response.content.decode()
    assert response.status_code == 200
    assert "Retract application</a>" in html and "<textarea" not in html
    assert "approved your request on" not in html  # no decision date to print
    assert "volunteer/retract/" in html
    assert response.context["nav_my_application_url"] == volunteer_url(public_tournament)

    posted = client.post(volunteer_url(public_tournament), _payload(application_note="Changed"))
    assert posted.status_code == 200
    person.refresh_from_db()
    assert person.first_name == "Ada" and person.application_note != "Changed"


@pytest.mark.parametrize("field, closed", [("is_public", False), ("is_archived", True)])
def facet_an_approved_volunteer_gets_the_closed_404_on_a_private_or_archived_tournament(
    client, volunteer, public_tournament, field, closed
):
    """M01: someone who already has a role on a private or archived tournament gets the
    closed 404 like every other signed-in caller, and the sidebar does not link to it."""
    person = make_applicant(
        tournament=public_tournament, user=volunteer, status="approved", referee=False
    )
    setattr(public_tournament, field, closed)
    public_tournament.save()

    response = client.get(volunteer_url(public_tournament))
    assert response.status_code == 404
    assert "<textarea" not in response.content.decode()
    assert response.context["nav_my_application_url"] is None

    posted = client.post(volunteer_url(public_tournament), _payload(application_note="Changed"))
    assert posted.status_code == 404
    person.refresh_from_db()
    assert person.application_note != "Changed"


def facet_approved_person_keeps_status_and_roles(client, volunteer, public_tournament, runner):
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
        volunteer_url(public_tournament),
        _payload(
            first_name="Changed",
            **wishes(referee_role(public_tournament), runner),
            tshirt_size="xl",
        ),
    )
    assert response["Location"] == url("dashboard", public_tournament)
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


@pytest.mark.parametrize(
    "extra, note_waits",
    [
        ({}, False),
        ({"application_note": "I can also drive"}, True),
        ({"tshirt_size": "xl"}, False),
    ],
)
def facet_only_a_note_waits_for_a_reader_among_an_approved_volunteers_details(
    client, volunteer, public_tournament, runner, extra, note_waits
):
    """Details and days are saved at once and wait for nobody; a new note waits to be
    marked as read (``core.people.updates``). Wishes and referee answers set the other mark
    (``facet_a_changed_wish_waits_for_a_decider``)."""
    from core.people.updates import note_unread

    decided = timezone.now() - datetime.timedelta(days=3)
    person = make_applicant(
        tournament=public_tournament,
        user=volunteer,
        status="approved",
        applied_at=decided,
        decided_at=decided,
    )
    change(
        person,
        preferred_roles=[{"rank": 1, "role_name": "Runner", "league": None}],
        application_note="Hello",
    )
    response = client.post(
        volunteer_url(public_tournament),
        _payload(**{"application_note": "Hello", **extra}, **wishes(runner)),
    )
    assert response.status_code == 302
    person.refresh_from_db()
    assert person.wishes_changed_at is None
    assert note_unread(person) is note_waits
    for name, value in extra.items():  # saved at once
        if name == "tshirt_size":
            assert person.tshirt_size == value


def facet_a_changed_wish_waits_for_a_decider(client, volunteer, public_tournament, runner):
    decided = timezone.now() - datetime.timedelta(days=3)
    person = make_applicant(
        tournament=public_tournament,
        user=volunteer,
        status="approved",
        applied_at=decided,
        decided_at=decided,
    )
    change(person, preferred_roles=[{"rank": 1, "role_name": "Other", "league": None}])
    client.post(volunteer_url(public_tournament), _payload(**wishes(runner)))
    person.refresh_from_db()
    assert person.wishes_changed_at is not None


@pytest.mark.sweep
@pytest.mark.usefixtures("_freeze_ratelimit_window")
def test_submissions_are_limited_per_user(client, volunteer, public_tournament):
    for _ in range(10):  # every POST below misses its first wish
        assert client.post(volunteer_url(public_tournament), _payload()).status_code == 200
    response = client.post(volunteer_url(public_tournament), _payload())
    assert response.status_code == 429
    assert b"too many volunteer requests" in response.content
    # Reading the page is not limited, and other users are not affected.
    assert client.get(volunteer_url(public_tournament)).status_code == 200
    other = signed_in(UserFactory())
    assert other.post(volunteer_url(public_tournament), _payload()).status_code == 200


@pytest.mark.sweep
@pytest.mark.parametrize("index", [2, 3])
def test_every_bad_value_is_refused(client, volunteer, public_tournament, runner, index):
    data, fields = _bad_value_cases(public_tournament, runner)[index]
    _assert_refused(client, public_tournament, data, fields)


@pytest.mark.sweep
@pytest.mark.usefixtures("_freeze_ratelimit_window")
def test_status_checks_do_not_count(client, volunteer, public_tournament):
    make_applicant(tournament=public_tournament, user=volunteer)
    for _ in range(11):
        assert client.post(volunteer_url(public_tournament), _payload()).status_code == 200


def facet_requester_sees_the_pending_state_until_it_is_decided(client):
    request = make_applicant()
    client.force_login(request.user)
    html = get_home(client).content.decode()
    assert "Waiting for approval" in html
    assert request.tournament.name in html
    change(request, status="declined")
    assert "Waiting for approval" not in client.get(url("core:home")).content.decode()


def _html_TestTournamentPage(client, tournament):
    return client.get(url("dashboard", tournament)).content.decode()


def facet_everyone_without_a_role_sees_it_after_the_leagues_on_a_public_tournament(
    client_for, public_tournament
):
    league = LeagueFactory(tournament=public_tournament, abbrev="IR")
    html = _html_TestTournamentPage(client_for("anon"), public_tournament)
    link = f"http://testserver{volunteer_url(public_tournament)}"
    assert 'id="volunteer-title">Help at this tournament<' in html
    assert f'value="{link}"' in html
    assert f'href="{link}"' in html
    assert 'class="join-qr-svg"' in html
    assert 'data-copy-target="volunteer-url"' in html
    assert html.count("js/page_behaviours.js") == 1
    # Signed-out spectators have no sidebar; the league cards are their way to standings.
    league_url = url("soccer:league_standings", public_tournament, abbrev="IR")
    assert league.name in html
    # The league card opens its full standings.
    assert html.index(f'href="{league_url}"') < html.index('id="volunteer-title"')


def facet_hidden_while_requests_are_closed(client_for, public_tournament):
    anon = client_for("anon")
    for field, closed in (
        ("is_public", False),
        ("accept_volunteer_requests", False),
    ):
        was = getattr(public_tournament, field)
        setattr(public_tournament, field, closed)
        public_tournament.save()
        html = _html_TestTournamentPage(anon, public_tournament)
        assert 'id="volunteer-title"' not in html, field
        assert volunteer_url(public_tournament) not in html, field
        assert 'class="join-qr-svg"' not in html, field
        assert 'data-copy-target="volunteer-url"' not in html, field
        setattr(public_tournament, field, was)
        public_tournament.save()


def facet_hidden_from_people_with_a_role(client_for, public_tournament):
    JoinLink.create_for(public_tournament)
    html = _html_TestTournamentPage(client_for("referee"), public_tournament)
    assert "Invite people" in html and 'id="volunteer-title"' not in html
    assert html.count('class="join-qr-svg"') == 1
    assert html.count("js/page_behaviours.js") == 1


def facet_an_approved_person_keeps_decision_wishes_and_referee_offer(
    client, volunteer, public_tournament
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
        set_status(person, "approved", by=UserFactory())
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


def facet_without_a_referee_wish_there_is_no_offer(client, volunteer, public_tournament, runner):
    client.post(volunteer_url(public_tournament), _payload(**wishes(runner)))
    assert public_tournament.people.get(user=volunteer).offers_to_referee is False


def facet_an_approved_person_keeps_the_details_they_leave_blank(
    volunteer, public_tournament, runner
):
    person = make_applicant(
        tournament=public_tournament,
        user=volunteer,
        status="approved",
        tshirt_size="l",
        languages="German",
    )
    save_days(person, {public_tournament.start_date: None})
    details = {
        "gender": "",
        "age": None,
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
            availability={},
        )
    person.refresh_from_db()
    assert (person.status, person.tshirt_size, person.languages) == ("approved", "l", "English")
    assert _stored_days(person) == [_day(public_tournament, 0)]  # no days sent: kept
    assert person.preferred_roles[-1]["role_name"] == "Runner"


@pytest.mark.parametrize("status", ["applied", "approved"])
def facet_the_sidebar_links_a_person_to_their_application(public_tournament, volunteer, status):
    from django.test import RequestFactory
    from django.urls import resolve

    from core.web.shell import nav

    path = url("dashboard", public_tournament)
    request = RequestFactory().get(path)
    request.user = volunteer
    request.resolver_match = resolve(path)
    assert nav(request)["nav_my_application_url"] is None  # no person here yet
    make_applicant(tournament=public_tournament, user=volunteer, status=status)
    assert nav(request)["nav_my_application_url"] == volunteer_url(public_tournament)


test_the_volunteer_form_applies_shows_the_status_and_follows_the_decisions = scenario(
    "volunteer", "runner", "client_for"
)
