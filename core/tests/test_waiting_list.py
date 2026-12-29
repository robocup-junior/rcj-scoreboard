"""The waiting list of Volunteer applications (#845): who puts an application on it and takes it
off, the order, the e-mail, and what the volunteer sees and may still do."""

from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from core.mail.models import MailTemplate, OutboundEmail
from core.people.applications import decidable_count
from core.people.approval import S
from core.people.approval_models import ApprovalMode, Side
from core.people.models import Person
from core.people.retract import retractable
from core.scopes import staff_snapshot
from core.tests.factories import RoleFactory, group_member, make_applicant
from core.tests.retract_helpers import signed_in
from core.tests.volunteer_form_helpers import clear_cache as clear_cache
from core.tests.volunteer_form_helpers import sent, volunteer_url
from tests.helpers import decide_data, submitted

pytestmark = pytest.mark.django_db


@pytest.fixture
def tour(public_tournament):
    return public_tournament


def _url(tour, name, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tour.slug, **kwargs})


def _decide(client, person, decision, **data):
    url = _url(person.tournament, "application_decide", pk=person.pk)
    response = client.post(url, decide_data(person, decision, **data), follow=True)
    person.refresh_from_db()
    return response


def _waitlist_mails(tour):
    return OutboundEmail.objects.filter(
        tournament=tour, types__has_tag=MailTemplate.Purpose.WAITLISTED
    )


def test_an_application_goes_on_the_list_with_one_mail_and_back_without(tour, host, host_client):
    person = make_applicant(tournament=tour, referee=False)
    page = host_client.get(_url(tour, "applications")).content.decode()
    assert 'value="waitlist"' in page and 'value="unlist"' not in page

    _decide(host_client, person, "waitlist")
    assert (person.status, person.decided_by) == (S.WAITLISTED, host)
    [mail] = _waitlist_mails(tour)
    assert (mail.to_email, mail.person) == (person.email, person)
    assert volunteer_url(tour) in mail.html_body
    # No longer among the ones that wait for a decider, and no rejection to send.
    assert decidable_count(host, tour.slug, staff_snapshot(host, tour)) == 0
    assert not person.application_decisions.exclude(notice_state="").exists()
    assert host_client.get(_url(tour, "applications")).context["people"] == []

    listed = host_client.get(_url(tour, "applications_waitlist"))
    assert listed.context["people"] == [person]
    html = listed.content.decode()
    assert all(f'value="{step}"' in html for step in ("approve", "unlist", "decline"))
    assert 'value="waitlist"' not in html

    _decide(host_client, person, "unlist")
    assert person.status == S.APPLIED
    assert OutboundEmail.objects.filter(person=person).count() == 1
    actions = person.application_decisions.order_by("id").values_list("action", flat=True)
    assert list(actions) == ["waitlist", "unlist"]


def test_the_list_starts_with_the_longest_wait_over_all_sports(tour, league, host_client):
    """Not with the oldest application, nor with the sport the other tabs show first."""
    now = timezone.now()
    late, early = (
        make_applicant(
            tournament=tour,
            status=S.WAITLISTED,
            leagues=leagues,
            referee=bool(leagues),
            applied_at=now - timedelta(days=applied),
            decided_at=now - timedelta(days=listed),
        )
        for leagues, applied, listed in (([league], 9, 1), ([], 5, 3))
    )
    html = host_client.get(_url(tour, "applications_waitlist")).content.decode()
    assert html.index(f'id="person-{early.pk}"') < html.index(f'id="person-{late.pk}"')


def test_from_the_list_an_application_is_approved_with_roles_or_vetoed(tour, host_client):
    role = RoleFactory(tournament=tour, name="Runner")
    taken = make_applicant(tournament=tour, status=S.WAITLISTED, referee=False)
    _decide(host_client, taken, "approve", roles_shown="1", roles=[str(role.pk)])
    assert taken.status == S.APPROVED
    assert list(taken.assignments.values_list("role", flat=True)) == [role.pk]

    declined = make_applicant(tournament=tour, status=S.WAITLISTED, referee=False)
    _decide(host_client, declined, "decline")
    assert declined.status == S.DECLINED


def test_in_international_mode_either_side_uses_the_list_and_it_ends_a_hold(tour, host_client):
    tour.approval_mode = ApprovalMode.INTERNATIONAL
    tour.save(update_fields=["approval_mode"])
    role = RoleFactory(tournament=tour, name="Runner")
    picked = {"roles_shown": "1", "roles": [str(role.pk)]}
    person = make_applicant(tournament=tour, referee=False)
    _decide(host_client, person, "hold", **picked)
    assert person.status == S.HELD

    other = signed_in(group_member(tour, Side.INTERNATIONAL.value))
    _decide(other, person, "waitlist")
    assert (person.status, person.held_side, person.hold_until) == (S.WAITLISTED, "", None)
    assert person.application_decisions.last().side == Side.INTERNATIONAL

    # From the list an approval starts a hold again: it never skips the other side.
    organizer = signed_in(tour.memberships.get(role="host").user)
    _decide(organizer, person, "hold", **picked)
    assert person.status == S.HELD


def test_a_group_member_takes_people_off_the_list_on_the_dashboard(tour):
    now = timezone.now()
    late, early = (
        make_applicant(
            tournament=tour,
            status=S.WAITLISTED,
            referee=False,
            decided_at=now - timedelta(days=listed),
        )
        for listed in (1, 3)
    )
    member = signed_in(group_member(tour, Side.LOCAL.value))
    page = member.get(_url(tour, "dashboard"))
    assert page.context["listed_requests"] == [early, late]
    decide_url = _url(tour, "application_decide", pk=early.pk)
    member.post(decide_url, submitted(page.content.decode(), decide_url, "unlist"))
    early.refresh_from_db()
    assert early.status == S.APPLIED


def test_lifting_a_veto_gives_the_place_on_the_list_back(tour, host, host_client):
    person = make_applicant(tournament=tour, referee=False)
    other = signed_in(group_member(tour, Side.LOCAL.value))
    _decide(host_client, person, "waitlist")
    since = person.application_decisions.get().created_at
    for _again in range(2):
        _decide(host_client, person, "decline")
        _decide(other, person, "lift")
        # Whoever lifted the veto did not put them on the list.
        assert (person.status, person.decided_at, person.decided_by) == (S.WAITLISTED, since, host)
    assert _waitlist_mails(tour).count() == 1

    # Taken off the list before the veto, it is Waiting again.
    for step in ("unlist", "decline", "lift"):
        _decide(host_client, person, step)
    assert person.status == S.APPLIED


def test_the_decider_is_told_when_the_mail_fails(tour, host_client, monkeypatch):
    monkeypatch.setattr("core.views.applications.send_now", lambda row: False)
    person = make_applicant(tournament=tour, referee=False)
    response = _decide(host_client, person, "waitlist")
    assert person.status == S.WAITLISTED
    assert [message.level_tag for message in response.context["messages"]] == ["warning"]


def test_a_fellow_volunteer_or_an_old_page_moves_nobody(tour, host_client):
    person = make_applicant(tournament=tour, referee=False)
    old = decide_data(person, "approve")
    stranger = make_applicant(tournament=tour, status=S.APPROVED, referee=False)
    url = _url(tour, "application_decide", pk=person.pk)
    signed_in(stranger.user).post(url, decide_data(person, "waitlist"))
    person.refresh_from_db()
    assert person.status == S.APPLIED

    organizer = signed_in(tour.memberships.get(role="host").user)
    _decide(organizer, person, "waitlist")
    organizer.post(url, old)
    organizer.post(url, decide_data(person, "waitlist"))  # a second time
    person.refresh_from_db()
    assert person.status == S.WAITLISTED
    assert _waitlist_mails(tour).count() == 1

    # Back at Waiting, but decided twice since the old page was opened.
    _decide(organizer, person, "unlist")
    organizer.post(url, old)
    person.refresh_from_db()
    assert person.status == S.APPLIED


def test_the_volunteer_sees_the_list_and_a_change_keeps_their_place(tour, client):
    role = RoleFactory(tournament=tour, name="Runner")
    since = timezone.now() - timedelta(days=2)
    person = make_applicant(
        tournament=tour, status=S.WAITLISTED, referee=False, last_name="Example", decided_at=since
    )
    volunteer = signed_in(person.user)
    page = volunteer.get(volunteer_url(tour))
    assert page.context["waiting_request"] == person
    assert retractable(person)

    token = page.context["form"]["token"].value()
    volunteer.post(volunteer_url(tour), sent(role, token=token, application_note="Any day works"))
    person.refresh_from_db()
    assert person.application_note == "Any day works"
    assert (person.status, person.decided_at) == (Person.Status.WAITLISTED, since)

    # Once applications are closed they still see where they stand.
    tour.volunteer_applications_open = False
    tour.save()
    assert volunteer.get(volunteer_url(tour)).context["waiting_request"] == person
