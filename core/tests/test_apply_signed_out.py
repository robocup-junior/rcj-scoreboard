"""Applying to volunteer without signing in: the application waits until the mailed link is opened
(``core.views.apply_confirm``)."""

import datetime
import re

import pytest
from auditlog.models import LogEntry
from django.contrib.auth import get_user
from django.core import mail
from django.core.cache import cache
from django.core.management import call_command
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from core.models import JoinLink, UnconfirmedApplication, User
from core.people.models import Person
from core.people.profile import VolunteerProfile
from core.people.unconfirmed import KEPT
from core.tests.factories import RoleFactory, UserFactory, make_applicant
from core.tests.volunteer_form_helpers import TICK, volunteer_url, wishes
from tests.helpers import roles

pytestmark = pytest.mark.django_db

ADA = "ada@example.com"
SENT = reverse("core:apply_sent")
CONFIRM = reverse("core:apply_confirm")


@pytest.fixture(autouse=True)
def _fresh_limits():
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def answers(public_tournament):
    role = RoleFactory(tournament=public_tournament, name="Runner")
    return {"email": ADA, "first_name": "Ada", "last_name": "Byron", **TICK, **wishes(role)}


def _mailed_link():
    return re.search(r"https?://[^/]+(/\S+)", mail.outbox[-1].body)[1]


def _apply(client, url, answers):
    response = client.post(url, answers)
    assert response.status_code == 302, response.context["form"].errors
    assert response["Location"] == SENT
    return _mailed_link()


def test_opening_the_link_makes_the_account_and_sends_the_application(
    client, public_tournament, answers
):
    url = volunteer_url(public_tournament)
    assert b'name="email"' in client.get(url).content
    link = _apply(client, url, answers)
    assert mail.outbox[-1].to == [ADA]
    assert not Person.objects.exists() and not User.objects.filter(email=ADA).exists()
    assert b"not sent yet" in client.get(SENT).content

    client.get(link)
    person = Person.objects.get()
    assert (person.first_name, person.status, person.user.email) == ("Ada", "applied", ADA)
    assert person.user == get_user(client)
    entries = LogEntry.objects.get_for_object(person)
    assert entries and {entry.actor for entry in entries} == {person.user}
    assert not UnconfirmedApplication.objects.exists()
    assert client.get(link).status_code == 400  # used
    assert Person.objects.count() == 1


def test_another_browser_signs_in_first_and_sends_after_the_button(
    client, public_tournament, answers
):
    """A mail scanner that opens the link sends nothing and does not use it up, and a forwarded
    link lets nobody into the account."""
    link = _apply(client, volunteer_url(public_tournament), answers)
    token = {"token": link.partition("token=")[2]}
    other = Client()
    for page in (other.get(link), other.post(CONFIRM, token)):
        assert page.status_code == 200 and b"Send my application" not in page.content
    assert not Person.objects.exists() and not get_user(other).is_authenticated

    sign_in = other.get(page.context["sign_in_url"])
    other.post(reverse("accounts:login"), {"email": ADA, "next": sign_in.context["next_url"]})
    page = other.get(_mailed_link(), follow=True)
    assert b"Send my application" in page.content and not Person.objects.exists()
    assert b"signs you in" not in page.content
    other.post(CONFIRM, token)
    assert Person.objects.get().user == get_user(other)


@pytest.mark.parametrize("why", ["older than a sign-in link", "signed in since"])
def test_the_link_signs_in_no_longer_than_a_sign_in_link(client, public_tournament, answers, why):
    user = UserFactory(email=ADA)
    link = _apply(client, volunteer_url(public_tournament), answers)
    if why == "signed in since":
        user.last_login = timezone.now()
        user.save()
    else:
        kept = UnconfirmedApplication.objects.get()
        kept.created_at = timezone.now() - datetime.timedelta(minutes=61)
        kept.save()
    assert "sign_in_url" in client.get(link).context
    assert not get_user(client).is_authenticated and not Person.objects.exists()
    client.force_login(user)
    client.get(link)
    assert Person.objects.get().user == user


def test_a_link_opened_while_somebody_else_is_signed_in_asks_first(
    client, public_tournament, answers
):
    link = _apply(client, volunteer_url(public_tournament), answers)
    somebody = UserFactory()
    client.force_login(somebody)
    assert b"Send my application" in client.get(link).content
    assert get_user(client) == somebody and not Person.objects.exists()


def test_the_answer_is_the_same_whether_or_not_the_address_has_an_account(
    public_tournament, answers
):
    UserFactory(email="known@example.com")
    UserFactory(email="off@example.com", is_active=False)
    pages = {}
    for email in ("known@example.com", "off@example.com", "new@example.com"):
        visitor = Client()
        response = visitor.post(volunteer_url(public_tournament), {**answers, "email": email})
        page = visitor.get(response["Location"])
        head = (response.status_code, response["Location"], sorted(response.cookies))
        pages[email] = (head, page.content)
    first, *rest = pages.values()
    assert first[0][:2] == (302, SENT)
    for other in rest:
        assert _without_nonces(other[1]) == _without_nonces(first[1])
        assert other[0] == first[0]
    # The switched-off account gets nothing, and nothing is kept for it.
    assert [m.to for m in mail.outbox] == [["known@example.com"], ["new@example.com"]]
    assert UnconfirmedApplication.objects.count() == 2


def _without_nonces(html):
    html = re.sub(rb'(nonce|value|content)="[^"]*"', b"", html)
    return re.sub(rb"[A-Za-z0-9]{32,}", b"", html)


def test_an_earlier_application_is_never_overwritten(client, public_tournament, answers):
    person = make_applicant(
        tournament=public_tournament, user=UserFactory(email=ADA), first_name="Augusta"
    )
    link = _apply(client, volunteer_url(public_tournament), answers)
    page = client.get(link, follow=True)
    assert "so this application was not sent" in page.content.decode()
    person.refresh_from_db()
    assert person.first_name == "Augusta" and Person.objects.count() == 1


@pytest.mark.parametrize("through_link", [False, True])
@pytest.mark.parametrize("retain", [False, True])
def test_the_profile_changes_only_when_asked_and_keeps_what_was_left_blank(
    client, public_tournament, answers, retain, through_link
):
    """The signed-out page did not show the profile, so it cannot mean to change it."""
    user = UserFactory(email=ADA)
    VolunteerProfile.objects.create(user=user, region="austria", tshirt_size="m", age=30)
    answers |= {"region": "france"} | ({"retain_data": "on"} if retain else {})
    url = volunteer_url(public_tournament)
    if through_link:
        link = JoinLink.create_for(
            public_tournament,
            label="Helpers",
            auto_approve=True,
            roles=roles(public_tournament, "soccer.inspector"),
        )
        url = reverse("core:join_code", args=[link.code])
        answers = {k: v for k, v in answers.items() if not k.startswith("wish_")}
    client.get(_apply(client, url, answers))
    assert Person.objects.get().region == "france"
    profile = VolunteerProfile.objects.get(user=user)
    assert (profile.region, profile.age) == ("france" if retain else "austria", 30)


@pytest.mark.parametrize("drafted", [False, True])
def test_a_form_shown_again_still_leaves_the_profile_alone(
    client, public_tournament, answers, drafted
):
    """Sent again after an error, or picked up from a draft, it was still typed signed out."""
    user = UserFactory(email=ADA)
    VolunteerProfile.objects.create(user=user, region="austria", age=30)
    url = volunteer_url(public_tournament)
    mailed = _apply(client, url, answers | {"region": "france"})
    public_tournament.roles.get(name="Runner").delete()

    def resend(page, extra):
        form = page.context["form"]
        assert form["region"].value() == "france"
        assert b"data-profile-note" not in page.content
        hidden = {field.html_name: field.value() or "" for field in form.hidden_fields()}
        typed = {"first_name": "Ada", "last_name": "Byron", "region": "france"}
        return client.post(url, typed | hidden | extra)

    page = client.get(mailed)
    if drafted:
        resend(page, {"save_draft": "1"})
        page = client.get(url)
    helper = RoleFactory(tournament=public_tournament, name="Helper")
    response = resend(page, TICK | wishes(helper))
    assert response.status_code == 302, response.context["form"].errors
    assert Person.objects.get().region == "france"
    profile = VolunteerProfile.objects.get(user=user)
    assert (profile.region, profile.age) == ("austria", 30)


def test_a_join_link_works_the_same_and_still_accepts_at_once(client, public_tournament, answers):
    link = JoinLink.create_for(
        public_tournament,
        label="Helpers",
        auto_approve=True,
        roles=roles(public_tournament, "soccer.inspector"),
    )
    answers = {k: v for k, v in answers.items() if not k.startswith("wish_")}
    mailed = _apply(client, reverse("core:join_code", args=[link.code]), answers)
    assert not Person.objects.exists()
    client.get(mailed)
    person = Person.objects.get()
    assert (person.status, person.user.email) == ("approved", ADA)


def test_answers_that_no_longer_fit_are_shown_again_on_their_own_page(
    client, public_tournament, answers
):
    join_link = JoinLink.create_for(
        public_tournament, label="Helpers", roles=roles(public_tournament, "soccer.inspector")
    )
    page = reverse("core:join_code", args=[join_link.code])
    mailed = _apply(client, page, answers)
    public_tournament.roles.get(name="Runner").delete()
    response = client.get(mailed)
    form = response.context["form"]
    assert form.errors and form["first_name"].value() == "Ada"
    assert f'action="{page}"' in response.content.decode()
    assert not Person.objects.exists()


def test_an_old_link_is_refused_and_its_answers_are_deleted(client, public_tournament, answers):
    link = _apply(client, volunteer_url(public_tournament), answers)
    kept = UnconfirmedApplication.objects.get()
    kept.created_at = timezone.now() - KEPT - datetime.timedelta(minutes=1)
    kept.save()
    assert client.get(link).status_code == 400
    assert not Person.objects.exists()
    call_command("generate_regular_notifications")
    assert not UnconfirmedApplication.objects.exists()


def test_a_tournament_closed_meanwhile_takes_no_application(client, public_tournament, answers):
    link = _apply(client, volunteer_url(public_tournament), answers)
    public_tournament.accept_volunteer_requests = False
    public_tournament.save()
    response = client.get(link)
    assert response.status_code == 404
    assert b"not taking volunteer requests" in response.content
    assert not Person.objects.exists()

    public_tournament.accept_volunteer_requests = True
    public_tournament.save()
    client.get(link)
    assert Person.objects.get().first_name == "Ada"


def test_a_field_the_database_cannot_store_is_left_out(client, public_tournament, answers):
    client.get(_apply(client, volunteer_url(public_tournament), {**answers, "zzz": "a\0b"}))
    assert Person.objects.get().first_name == "Ada"


def test_sending_again_and_again_to_one_address_is_stopped(client, public_tournament, answers):
    url = volunteer_url(public_tournament)
    for _ in range(5):
        _apply(client, url, answers)
    response = client.post(url, answers)
    assert response.status_code == 200
    assert b"Too many applications were sent" in response.content
    assert len(mail.outbox) == 5


def test_past_the_limit_on_new_accounts_a_new_address_gets_no_mail(
    client, settings, public_tournament, answers
):
    settings.LOGIN_EMAILS_PER_HOUR = 1
    UserFactory(email="known@example.com")
    url = volunteer_url(public_tournament)
    _apply(client, url, answers)
    assert client.post(url, {**answers, "email": "second@example.com"})["Location"] == SENT
    assert len(mail.outbox) == 1
    _apply(client, url, {**answers, "email": "known@example.com"})
    assert len(mail.outbox) == 2


def test_bad_answers_are_shown_again_and_nothing_is_mailed(client, public_tournament, answers):
    response = client.post(volunteer_url(public_tournament), {**answers, "email": "nope"})
    assert response.status_code == 200 and "email" in response.context["form"].errors
    assert not mail.outbox and not UnconfirmedApplication.objects.exists()
