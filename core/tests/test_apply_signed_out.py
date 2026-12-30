"""Applying to volunteer without signing in: the application waits until the mailed link is opened
(``core.views.apply_confirm``)."""

import datetime
import re
import smtplib

import pytest
from auditlog.models import LogEntry
from django.contrib.auth import get_user
from django.core import mail
from django.core.cache import cache
from django.core.management import call_command
from django.db import transaction
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from core.activity.audit import site_entries
from core.activity.page import ActivityFilter, activity_queryset
from core.models import JoinLink, Tournament, UnconfirmedApplication, User
from core.people.models import Person
from core.people.profile import VolunteerProfile
from core.people.unconfirmed import KEPT
from core.teams.contact_retention import archive_tournament
from core.tests.factories import LeagueFactory, RoleFactory, UserFactory, make_applicant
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


def test_an_account_comes_first_and_applying_without_one_is_the_other_way(
    client, public_tournament
):
    url = volunteer_url(public_tournament)
    start = client.get(url)
    assert "form" not in start.context and start.context["guest_url"] == f"{url}?guest=1"
    form = client.get(start.context["guest_url"]).context["form"]
    # Every question the organizers ask, except what only a next time would need.
    assert {"email", "first_name", "region", "english_proficiency", "age"} <= set(form.fields)
    assert "retain_data" not in form.fields
    link = JoinLink.create_for(
        public_tournament,
        label="At once",
        auto_approve=True,
        roles=roles(public_tournament, "soccer.inspector"),
    )
    at_once = client.get(f"{reverse('core:join_code', args=[link.code])}?guest=1")
    assert "form" not in at_once.context, "a role at once needs an account"
    assert at_once.context["guest_url"] is None


@pytest.mark.parametrize("through_link", [False, True])
def test_opening_the_link_sends_the_application_without_an_account(
    client, public_tournament, answers, through_link
):
    url = volunteer_url(public_tournament)
    if through_link:
        link = JoinLink.create_for(public_tournament, label="Helpers")
        url = reverse("core:join_code", args=[link.code])
    link = _apply(client, url, answers)
    assert mail.outbox[-1].to == [ADA] and "do not make an account" in mail.outbox[-1].body
    assert not Person.objects.exists()
    assert b"not sent yet" in client.get(SENT).content

    done = client.get(link)
    assert done.url == reverse("core:apply_done")
    person = Person.objects.get()
    assert (person.first_name, person.status, person.email) == ("Ada", "applied", ADA)
    assert person.user is None and not get_user(client).is_authenticated
    assert not User.objects.filter(email=ADA).exists() and not VolunteerProfile.objects.exists()
    assert not UnconfirmedApplication.objects.exists()
    assert client.get(link).status_code == 400  # used
    assert mail.outbox[-1].to == [ADA]

    # Signing in later with the address makes the account and brings the application along.
    client.post(reverse("accounts:login"), {"email": ADA, "next": url})
    client.get(_mailed_link())
    person.refresh_from_db()
    assert person.user == get_user(client) and person.user.email == ADA


def test_without_an_account_a_second_application_changes_nothing(
    client, public_tournament, answers
):
    url = volunteer_url(public_tournament)
    client.get(_apply(client, url, answers))
    page = client.get(_apply(client, url, answers | {"first_name": "Eve"}), follow=True)
    assert "so this application was not sent" in " ".join(page.content.decode().split())
    assert Person.objects.get().first_name == "Ada"

    # Site admins can trace the waiting application; the organizers' Activity never shows it.
    waiting = {"content_type__model": "unconfirmedapplication"}
    traces = site_entries().filter(**waiting)
    assert {trace.action for trace in traces} == {LogEntry.Action.CREATE, LogEntry.Action.DELETE}
    assert not any(ADA in str(trace.changes) for trace in traces)
    seen = activity_queryset(public_tournament, ActivityFilter())
    assert seen.exists() and not seen.filter(**waiting).exists()


def test_another_browser_only_sends_after_the_button(client, public_tournament, answers):
    """A mail scanner that opens the link sends nothing and does not use it up."""
    link = _apply(client, volunteer_url(public_tournament), answers)
    other = Client()
    assert b"Send my application" in other.get(link).content
    assert not Person.objects.exists()
    other.post(CONFIRM, {"token": link.partition("token=")[2]})
    assert Person.objects.get().user is None and not get_user(other).is_authenticated


def test_with_an_account_another_browser_signs_in_first_and_sends_after_the_button(
    client, public_tournament, answers
):
    """A forwarded link lets nobody into the account."""
    UserFactory(email=ADA)
    link = _apply(client, volunteer_url(public_tournament), answers)
    token = {"token": link.partition("token=")[2]}
    other = Client()
    for page in (other.get(link), other.post(CONFIRM, token)):
        assert page.status_code == 200 and b'name="token"' not in page.content
    assert not Person.objects.exists() and not get_user(other).is_authenticated

    sign_in = other.get(page.context["sign_in_url"])
    other.post(reverse("accounts:login"), {"email": ADA, "next": sign_in.context["next_url"]})
    page = other.get(_mailed_link(), follow=True)
    assert b'name="token"' in page.content and not Person.objects.exists()
    assert b"signs you in" not in page.content
    # Only what was filled in is sent, whatever the confirmation adds.
    other.post(CONFIRM, {**token, "retain_data": "on", "save_draft": "1"})
    person = Person.objects.get()
    assert (person.user, person.retain_data_at) == (get_user(other), None)


@pytest.mark.parametrize(
    "why",
    ["older than a sign-in link", pytest.param("signed in since", marks=pytest.mark.sweep)],
)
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


@pytest.mark.sweep
def test_a_link_opened_while_somebody_else_is_signed_in_asks_first(
    client, public_tournament, answers
):
    link = _apply(client, volunteer_url(public_tournament), answers)
    somebody = UserFactory()
    client.force_login(somebody)
    assert b"Send my application" in client.get(link).content
    assert get_user(client) == somebody and not Person.objects.exists()
    client.post(CONFIRM, {"token": link.partition("token=")[2]})
    person = Person.objects.get()
    assert person.user is None and not get_user(client).is_authenticated
    entries = LogEntry.objects.get_for_object(person)
    assert entries and {entry.actor for entry in entries} == {None}, "nor does the log name them"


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
    assert not UnconfirmedApplication.objects.exists()


@pytest.mark.parametrize("through_link", [False, True])
def test_an_application_filled_in_signed_out_and_the_profile_leave_each_other_alone(
    client, public_tournament, answers, through_link
):
    """The signed-out page showed neither the profile nor "Retain my data"."""
    public_tournament.asks_dietary = True
    public_tournament.save()
    user = UserFactory(email=ADA)
    VolunteerProfile.objects.create(
        user=user, region="austria", birth_year=1990, languages="de", dietary=["vegan"]
    )
    answers |= {"region": "france", "retain_data": "on", "dietary_note": ""}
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
    person = Person.objects.get()
    assert (person.region, person.languages, person.dietary) == ("france", "", [])
    profile = VolunteerProfile.objects.get(user=user)
    assert (profile.region, profile.birth_year) == ("austria", 1990)
    assert person.retain_data_at is None and person.answered_at is not None


@pytest.mark.parametrize("drafted", [False, True])
def test_a_form_shown_again_still_leaves_the_profile_alone(
    client, public_tournament, answers, drafted
):
    """Sent again after an error, or picked up from a draft, it was still typed signed out."""
    user = UserFactory(email=ADA)
    VolunteerProfile.objects.create(user=user, region="austria", birth_year=1990)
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
    assert "retain_data" not in page.context["form"].fields, "never asked, so never a no"
    assert b"data-starts-profile" not in page.content
    if drafted:
        resend(page, {"save_draft": "1"})
        page = client.get(url)
    helper = RoleFactory(tournament=public_tournament, name="Helper")
    response = resend(page, TICK | wishes(helper))
    assert response.status_code == 302, response.context["form"].errors
    assert Person.objects.get().region == "france"
    profile = VolunteerProfile.objects.get(user=user)
    assert (profile.region, profile.birth_year) == ("austria", 1990)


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
    page = volunteer_url(public_tournament)
    mailed = _apply(client, page, answers)
    LeagueFactory(tournament=public_tournament)  # now they have to say which league
    response = client.get(mailed)
    form = response.context["form"]
    assert form.errors and form["first_name"].value() == "Ada"
    assert f'action="{page}"' in response.content.decode()
    assert not Person.objects.exists()
    # The organizers got nothing, so the link still works once the page is closed.
    again = client.get(mailed).context["form"]
    assert again.errors and again["first_name"].value() == "Ada"


@pytest.mark.parametrize(
    ("through_link", "status"), [(False, 423), pytest.param(True, 404, marks=pytest.mark.sweep)]
)
def test_an_archive_after_the_page_checked_keeps_and_mails_nothing(
    client, public_tournament, answers, monkeypatch, through_link, status
):
    url = volunteer_url(public_tournament)
    if through_link:
        url = reverse("core:join_code", args=[JoinLink.create_for(public_tournament).code])

    def archived_meanwhile(*args, **kwargs):
        with transaction.atomic():
            archive_tournament(public_tournament.pk)
        return False

    monkeypatch.setattr("core.views.apply_confirm.is_ratelimited", archived_meanwhile)
    assert client.post(url, answers).status_code == status
    assert not UnconfirmedApplication.objects.exists() and not mail.outbox


def test_an_old_link_is_refused_and_its_answers_are_deleted(client, public_tournament, answers):
    link = _apply(client, volunteer_url(public_tournament), answers)
    kept = UnconfirmedApplication.objects.get()
    kept.created_at = timezone.now() - KEPT - datetime.timedelta(minutes=1)
    kept.save()
    assert client.get(link).status_code == 400
    assert not Person.objects.exists()
    call_command("generate_regular_notifications")
    assert not UnconfirmedApplication.objects.exists()


@pytest.mark.parametrize(
    ("setting", "closed", "status"),
    [
        ("accept_volunteer_requests", False, 404),
        pytest.param(
            "people_source",
            Tournament.PeopleSource.SLOT_MANAGER,
            200,
            marks=pytest.mark.sweep,
        ),
    ],
)
def test_a_tournament_closed_meanwhile_takes_no_application(
    client, public_tournament, answers, setting, closed, status
):
    link = _apply(client, volunteer_url(public_tournament), answers)
    opened = getattr(public_tournament, setting)
    setattr(public_tournament, setting, closed)
    public_tournament.save()
    assert client.get(link).status_code == status
    assert not Person.objects.exists()

    setattr(public_tournament, setting, opened)
    public_tournament.save()
    client.get(link)
    assert Person.objects.get().first_name == "Ada"


@pytest.mark.sweep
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
    """And the page does not tell: only a new address counts, so one that says when the limit is
    passed would name the addresses that have an account."""
    settings.LOGIN_EMAILS_PER_HOUR = 1
    UserFactory(email="known@example.com")
    url = volunteer_url(public_tournament)
    _apply(client, url, answers)  # uses up the limit exactly
    pages = []
    for email in ("known@example.com", "second@example.com", "known@example.com"):
        assert client.post(url, {**answers, "email": email})["Location"] == SENT
        pages.append(_without_nonces(client.get(SENT).content))
    assert pages[0] == pages[1] == pages[2]
    assert [m.to for m in mail.outbox] == [[ADA], ["known@example.com"], ["known@example.com"]]


def test_a_refused_address_stays_out_of_the_server_log(
    client, public_tournament, answers, monkeypatch, caplog
):
    def refuse(**kwargs):
        raise smtplib.SMTPRecipientsRefused({ADA: (550, b"no such user")})

    monkeypatch.setattr("core.views.apply_confirm.send_mail", refuse)
    assert client.post(volunteer_url(public_tournament), answers)["Location"] == SENT
    assert "SMTPRecipientsRefused" in caplog.text and ADA not in caplog.text
    assert not UnconfirmedApplication.objects.exists()


@pytest.mark.sweep
def test_bad_answers_are_shown_again_and_nothing_is_mailed(client, public_tournament, answers):
    response = client.post(volunteer_url(public_tournament), {**answers, "email": "nope"})
    assert response.status_code == 200 and "email" in response.context["form"].errors
    assert not mail.outbox and not UnconfirmedApplication.objects.exists()
