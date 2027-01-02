"""Who decides a volunteer application, and what each step does (``core.people.approval``,
``core.people.approvers``)."""

import datetime

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from core import archive, mixins
from core.mail.models import MailTemplate, OutboundEmail
from core.mail.volunteer_texts import received_mail
from core.models import RegistrationCase
from core.people.applications import decidable_count, record_application
from core.people.approval import (
    EXEC,
    LEAGUE,
    LOC,
    VOLUNTEER,
    A,
    Refused,
    Rejected,
    decide,
    plan,
)
from core.people.approval_models import ApprovalGroup, ApprovalMode
from core.people.approvers import (
    awaiting_approval,
    committee_decides,
    queue_pending_digest,
    seat_for,
    viewer_rights,
    waiting_applications,
)
from core.people.comments import add_comment, visible_comments
from core.people.groups import GENERAL
from core.people.models import Person
from core.people.retract import delete_application
from core.people.role_tokens import assign_roles
from core.people.service import assignable_roles, permission_role
from core.people.withdraw import withdraw
from core.roles import JUNIOR_EXEC_CAPS
from core.scopes import staff_snapshot
from core.team_events.models import TeamEvent, TeamEventReferee
from core.tests.factories import (
    LeagueFactory,
    UserFactory,
    junior_exec,
    loc_member,
    make_applicant,
)
from core.tests.person_page_helpers import opened_page, person_url
from core.tests.retract_helpers import make_volunteer
from core.views import application_settings
from tests.helpers import decide_data, give_permission, make_international

pytestmark = pytest.mark.django_db
S = Person.Status
Purpose = MailTemplate.Purpose


@pytest.fixture
def event(tournament):
    """An international event with a Rescue and a Soccer league."""
    make_international(tournament)
    tournament.rescue = LeagueFactory(tournament=tournament, league_type="rescue", name="Line")
    tournament.soccer = LeagueFactory(tournament=tournament, league_type="soccer", name="Vision")
    return tournament


def wishes(*groups):
    """One wish for each league or ``GENERAL``, best first."""
    return [
        {"rank": rank, "role_name": "Helper", "league": None if group == GENERAL else group.name}
        for rank, group in enumerate(groups, start=1)
    ]


def applicant(event, *groups, **fields):
    person = make_applicant(tournament=event, referee=False, **fields)
    person.preferred_roles = wishes(*groups)
    person.save(update_fields=["preferred_roles"])
    return person


def chair(event, key="rescue.committee"):
    user = UserFactory()
    give_permission(user, event, key)
    return user


def seat(user, event, person):
    return seat_for(user, event, staff_snapshot(user, event), person)


def post(client_user, event, person, decision, **data):
    client = Client()
    client.force_login(client_user)
    url = reverse("tournament:application_decide", kwargs={"slug": event.slug, "pk": person.pk})
    response = client.post(url, decide_data(person, decision, **data))
    person.refresh_from_db()
    return response


def send(event, person, league):
    """``person`` as an exec sent them to the committee of ``league``."""
    person.group_league = league
    person.save(update_fields=["group_league"])
    return person


def bulk(client_user, event, people, decision, **data):
    client = Client()
    client.force_login(client_user)
    seen = {f"seen-{p.pk}": decide_data(p, decision)["seen"] for p in people}
    client.post(
        reverse("tournament:applications_decide", kwargs={"slug": event.slug}),
        {"decision": decision, "people": [p.pk for p in people], **seen, **data},
    )
    for person in people:
        person.refresh_from_db()


def mails(person):
    rows = OutboundEmail.objects.filter(to_email=person.email).order_by("pk")
    return [next(tag for tag in row.types if tag in Purpose.values) for row in rows]


def test_who_decides_an_application(event, host):
    rescue, soccer, loc = chair(event), chair(event, "soccer.committee"), loc_member(event)
    one = applicant(event, event.rescue, region="japan")
    several = applicant(event, event.rescue, event.soccer, region="japan")
    general = applicant(event, GENERAL, region="japan")
    local = applicant(event, GENERAL, region="australia")

    def seats(person):
        return [seat(user, event, person) for user in (host, rescue, soccer, loc)]

    # No committee sees anyone before an exec or the LOC sent them, not even with one league.
    assert seats(one) == [EXEC, "", "", ""]
    assert seats(send(event, one, event.rescue)) == [EXEC, LEAGUE, "", ""]
    assert seats(several) == [EXEC, "", "", ""]
    assert seats(general) == [EXEC, "", "", ""]
    assert seats(local) == [EXEC, "", "", LOC]
    judge = chair(event, "rescue.judge")  # a peer
    assert seat(judge, event, one) == ""


def test_an_accepted_volunteer_without_a_group_stays_with_the_committees_of_their_wishes(event):
    rescue, soccer = (
        staff_snapshot(chair(event, f"{s}.committee"), event) for s in ("rescue", "soccer")
    )
    person = applicant(event, event.rescue)

    def with_whom():
        return [committee_decides(staff, person) for staff in (rescue, soccer)]

    assert with_whom() == [False, False]  # undecided: only once it was sent to them
    person.status = S.APPROVED
    assert with_whom() == [True, False]
    person.group_league = event.soccer
    assert with_whom() == [False, True]
    person.group_league, person.general_volunteer = None, True
    assert with_whom() == [False, False]


def test_a_standard_event_has_no_loc_and_an_organizer_checks_everyone_first(event, host):
    loc, rescue = loc_member(event), chair(event)
    event.acceptance_email_step = event.loc_decides = False
    event.save()
    person = applicant(event, event.rescue, region="australia")
    assert (seat(loc, event, person), seat(rescue, event, person)) == ("", "")
    bulk(host, event, [person], "league")
    assert seat(rescue, event, person) == LEAGUE
    post(rescue, event, person, "approve")
    assert (person.status, mails(person)) == (S.APPROVED, [Purpose.ACCEPTED])


def test_without_the_committees_step_the_organizers_accept(event, host, client):
    event.committees_accept = event.acceptance_email_step = False
    event.save()
    one, general = applicant(event, event.rescue), applicant(event, GENERAL)
    client.force_login(host)
    page = client.get(reverse("tournament:applications", kwargs={"slug": event.slug}))
    assert page.context["bulk"] == "approve"
    assert "committee" not in [tab["key"] for tab in page.context["tabs"]]
    bulk(host, event, [one], "league")
    assert one.group_league is None
    bulk(host, event, [one, general], "approve")
    assert (one.status, one.group_league, mails(one)) == (
        S.APPROVED,
        event.rescue,
        [Purpose.ACCEPTED],
    )
    assert (general.status, general.general_volunteer) == (S.APPROVED, True)


def test_the_execs_hear_only_of_what_no_committee_decides(event, host):
    chair(event)
    no_committee = send(event, applicant(event, event.soccer), event.soccer)  # nobody sits on it
    with_committee = send(event, applicant(event, event.rescue), event.rescue)
    theirs = applicant(event, event.rescue)
    asked = applicant(event, GENERAL)
    decide(asked, plan(asked, A.ASK, seat=EXEC), actor=host, note="When?")
    found = awaiting_approval(host, event, staff_snapshot(host, event), waiting_applications(event))
    assert set(found) == {theirs, no_committee}
    assert with_committee not in found
    # An organizer on that committee themselves may be its only member.
    give_permission(host, event, "rescue.committee")
    staff = staff_snapshot(host, event)
    assert with_committee in awaiting_approval(host, event, staff, waiting_applications(event))


@pytest.mark.parametrize(("area", "told"), [("", 1), ("volunteers", 1), ("leagues", 0)])
def test_a_league_exec_gets_no_daily_email(event, host, area, told):
    membership = event.memberships.get(user=host)
    membership.area = area
    membership.save(update_fields=["area"])
    applicant(event, event.rescue)
    assert queue_pending_digest(event, timezone.now()) == told


def test_the_execs_leave_the_locs_region_to_the_loc(event, host):
    person = applicant(event, event.rescue, region="australia")

    def heard(user):
        staff = staff_snapshot(user, event)
        return person in awaiting_approval(user, event, staff, waiting_applications(event))

    assert heard(host)  # there is no LOC yet
    loc = loc_member(event)
    assert (heard(host), heard(loc)) == (False, True)
    seat_holder = Person.objects.get(user=loc)
    withdraw(seat_holder, seat=VOLUNTEER, actor=loc)
    assert heard(host)  # nobody else is left on the LOC
    seat_holder.status = S.APPROVED
    seat_holder.save(update_fields=["status"])
    ApprovalGroup.objects.get(tournament=event).members.create(user=loc)
    post(loc, event, person, "back", note="We do not know them.")
    assert (heard(host), heard(loc)) == (True, False)
    # An organizer on the LOC themselves may be its only member.
    person.handed_back_at = None
    person.save(update_fields=["handed_back_at"])
    assert not heard(host)
    ApprovalGroup.objects.get(tournament=event).members.create(user=host)
    assert heard(host)


def test_a_committee_accepts_and_the_email_comes_last(event, host):
    rescue, person = chair(event), applicant(event, event.rescue)
    send(event, person, event.rescue)
    post(rescue, event, person, "choose", group=str(event.soccer.pk), group_shown="1")
    assert person.chosen_at is None  # not one of its leagues
    post(rescue, event, person, "approve")
    assert person.status == S.APPLIED  # the last step is not a committee's
    post(rescue, event, person, "choose", group=str(event.rescue.pk), group_shown="1")
    assert (person.status, person.group_league) == (S.APPLIED, event.rescue)
    assert person.chosen_at and mails(person) == []
    assert (seat(rescue, event, person), seat(host, event, person)) == ("", EXEC)
    rights = viewer_rights(rescue, event, staff_snapshot(rescue, event), person)
    assert rights.reads
    post(host, event, person, "approve")
    assert (person.status, mails(person)) == (S.APPROVED, [Purpose.ACCEPTED])
    assert not person.assignments.exists()  # the roles come later


def test_a_whole_sport_goes_to_its_committee_which_picks_the_league(event, host):
    maze = LeagueFactory(tournament=event, league_type="rescue", name="Maze")
    rescue, soccer = chair(event), chair(event, "soccer.committee")
    person = applicant(event, event.rescue)
    whole = {"group": "sport-rescue", "group_shown": "1"}
    post(host, event, person, "league", **whole)
    assert (person.status, person.group_league, person.group_sport) == (S.APPLIED, None, "rescue")
    assert (seat(rescue, event, person), seat(soccer, event, person)) == (LEAGUE, "")
    post(rescue, event, person, "back", note="Not for us")
    assert (person.group_sport, seat(rescue, event, person)) == ("", "")

    post(host, event, person, "league", **whole)
    post(rescue, event, person, "choose", group=maze.pk, group_shown="1")
    assert (person.group_league, person.group_sport, bool(person.chosen_at)) == (maze, "", True)
    # A sport with one league has nothing to pick: there is only the league.
    other = applicant(event, event.soccer)
    post(host, event, other, "league", group="sport-soccer", group_shown="1")
    assert (other.group_league, other.group_sport) == (None, "")


def test_reopened_without_the_committees_step_it_is_with_the_organizers(event, host):
    person = send(event, applicant(event, event.rescue), event.rescue)
    post(host, event, person, "decline")
    event.committees_accept = False
    event.save()
    post(host, event, person, "lift")
    assert (person.status, person.group_league) == (S.APPLIED, None)


def test_a_committee_reads_nothing_of_the_waiting_list(event, host):
    rescue, person = chair(event), applicant(event, event.rescue, applied_late=True)
    send(event, person, event.rescue)

    def row(user, page):
        client = Client()
        client.force_login(user)
        url = reverse(f"tournament:{page}", kwargs={"slug": event.slug})
        [found] = client.get(url).context["people"]
        return found.state[0], found.shows_late

    assert row(rescue, "applications") == ("League approval", False)
    assert row(host, "applications_committee") == ("League approval", True)


def test_the_loc_vets_its_region_and_gets_it_back_from_the_committee(event):
    rescue, loc = chair(event), loc_member(event)
    person = applicant(event, event.rescue, region="australia")
    post(loc, event, person, "league", group=str(event.rescue.pk), group_shown="1")
    assert seat(rescue, event, person) == LEAGUE
    post(rescue, event, person, "back", note="We are full.")
    assert (seat(rescue, event, person), seat(loc, event, person)) == ("", LOC)
    post(loc, event, person, "choose", group=GENERAL, group_shown="1")
    post(loc, event, person, "approve")
    assert (person.status, person.general_volunteer) == (S.APPROVED, True)


def test_the_loc_reads_every_application_but_counts_its_own_and_opens_nobodys_page(event, client):
    loc = loc_member(event)
    applicant(event, GENERAL, region="japan")
    client.force_login(loc)
    compose = reverse("tournament:mail_compose", kwargs={"slug": event.slug})
    assert client.get(compose).status_code == 200 and not event.accommodation_enabled

    def badge():
        return decidable_count(loc, event.slug, staff_snapshot(loc, event))

    assert badge() == 0
    applicant(event, GENERAL, region="australia")
    assert badge() == 1
    client.force_login(loc)
    page = client.get(reverse("tournament:applications", kwargs={"slug": event.slug}))
    assert [person.opens_page for person in page.context["people"]] == [False, False]


def test_several_go_to_their_first_league_and_a_changed_one_stays(event, host):
    rescue, soccer = applicant(event, event.rescue), applicant(event, event.soccer, GENERAL)
    general = applicant(event, GENERAL)
    bulk(host, event, [rescue, soccer, general], "league")
    assert [p.group_league for p in (rescue, soccer)] == [event.rescue, event.soccer]
    assert general.group_league is None and not general.general_volunteer
    changed = {f"seen-{soccer.pk}": "older"}
    bulk(host, event, [rescue, soccer], "league", group=str(event.soccer.pk), **changed)
    assert rescue.group_league == event.soccer


def test_the_acceptance_emails_carry_the_same_message_for_everyone(event, host):
    people = [applicant(event, event.rescue), applicant(event, GENERAL)]
    bulk(host, event, people, "choose")
    assert all(person.chosen_at for person in people)
    bulk(host, event, people, "approve", message="Bring <warm> socks.")
    for person in people:
        assert (person.status, mails(person)) == (S.APPROVED, [Purpose.ACCEPTED])
        body = OutboundEmail.objects.get(to_email=person.email).html_body
        assert body.count("Bring &lt;warm&gt; socks.") == 1


@pytest.mark.parametrize(
    ("who", "found"),
    [
        ("exec", {"applications": "to_vet", "committee": "sent", "emails": "chosen"}),
        ("chair", {"applications": "sent", "approved": "chosen"}),
    ],
)
def test_each_tab_lists_its_own_step(event, host, client, who, found):
    chair_user = chair(event)
    people = {
        "to_vet": applicant(event, event.rescue),
        "sent": send(event, applicant(event, event.rescue), event.rescue),
        "chosen": send(event, applicant(event, event.rescue), event.rescue),
    }
    post(host, event, people["chosen"], "choose")
    client.force_login(host if who == "exec" else chair_user)
    names = ("applications", "committee", "emails", "approved", "waitlist", "declined")
    shown = {}
    for name in names:
        route = name if name == "applications" else f"applications_{name}"
        page = client.get(reverse(f"tournament:{route}", kwargs={"slug": event.slug}))
        if page.status_code == 200 and page.context["people"]:
            [person] = page.context["people"]
            shown[name] = next(key for key, value in people.items() if value == person)
        if who == "chair":
            assert (page.status_code == 200) == (name in ("applications", "approved"))
    assert shown == found


def test_an_exec_sends_it_to_a_league_which_hands_it_back(event, host):
    rescue, person = chair(event), applicant(event, event.rescue, event.soccer)
    post(host, event, person, "league", group=str(event.rescue.pk), group_shown="1")
    assert (seat(rescue, event, person), person.status) == (LEAGUE, S.APPLIED)
    post(rescue, event, person, "back")
    assert seat(rescue, event, person) == LEAGUE  # nothing happens without a reason
    post(rescue, event, person, "back", note="We are full.")
    assert (seat(rescue, event, person), seat(host, event, person)) == ("", EXEC)
    assert mails(person) == []


@pytest.mark.parametrize(
    ("seat_name", "refused"),
    [
        (LEAGUE, {A.VETO, A.WAITLIST, A.UNLIST, A.LIFT_VETO, A.WITHDRAW, A.LEAGUE}),
        (LOC, {A.VETO, A.WAITLIST, A.UNLIST, A.LIFT_VETO, A.WITHDRAW}),
        (EXEC, {A.HAND_BACK, A.ANSWER, A.WAITLIST}),
        (VOLUNTEER, {A.APPROVE, A.VETO, A.ASK, A.UNLIST}),
        ("", {A.APPROVE, A.ASK, A.VETO}),
    ],
)
def test_only_an_exec_turns_someone_down_or_moves_the_waiting_list(event, seat_name, refused):
    for action in refused:
        for status in (S.APPLIED, S.WAITLISTED, S.DECLINED, S.APPROVED):
            with pytest.raises(Refused):
                plan(Person(tournament=event, status=status), action, seat=seat_name)


def test_not_accepted_sends_nothing_until_someone_checked_the_mail(event, host):
    person = applicant(event, GENERAL)
    response = post(host, event, person, "decline")
    assert person.status == S.DECLINED
    assert "rejection" in response.url
    assert mails(person) == []
    post(host, event, person, "lift")
    assert person.status == S.APPLIED


def test_a_question_goes_to_the_volunteer_and_back_to_who_asked(event, client):
    rescue, person = chair(event), send(event, applicant(event, event.rescue), event.rescue)
    post(rescue, event, person, "ask", note="Which days?")
    assert mails(person) == [Purpose.INFO_NEEDED]
    assert waiting_applications(event) == []
    client.force_login(person.user)
    url = reverse("tournament:volunteer_answer", kwargs={"slug": event.slug})
    client.post(url, {"answer": " Every\x00 day. "})  # the database takes no NUL
    person.refresh_from_db()
    assert person.info_asked_at is None
    assert seat(rescue, event, person) == LEAGUE
    said = person.application_decisions.values_list("action", "note").order_by("pk")
    assert list(said) == [(A.ASK, "Which days?"), (A.ANSWER, "Every day.")]


def test_who_applies_late_waits_on_the_list_and_then_takes_every_step(event, host):
    """One shared world for several facets of one scenario; a world costs more than a check."""
    today, rescue = timezone.localdate(), chair(event)
    names = {"first_name": "Ada", "last_name": "Late"}
    event.volunteer_applications_close_on = today
    event.volunteer_chat_url = "https://chat.example.test/rcj"
    event.save()
    on_time = record_application(event, UserFactory(), **names)
    event.volunteer_applications_close_on = today - datetime.timedelta(days=3)
    event.save()
    user = UserFactory()
    person = record_application(event, user, **names)
    assert (on_time.status, person.status) == (S.APPLIED, S.WAITLISTED)
    assert received_mail(on_time).types[-1] == Purpose.APPLICATION_RECEIVED
    mail = received_mail(person)
    assert mail.types[-1] == Purpose.WAITLISTED
    assert "very competitive" in mail.html_body and "chat.example.test" in mail.html_body

    record_application(event, on_time.user, **names)  # sent again, it keeps its place in line
    on_time.refresh_from_db()
    assert on_time.status == S.APPLIED

    since = person.decided_at
    record_application(event, user, **names)  # so does a change on the waiting list
    person.refresh_from_db()
    assert (person.status, person.decided_at) == (S.WAITLISTED, since)

    # The longest on the list comes first, not the oldest application.
    day = datetime.timedelta(days=1)
    dates = {"applied_at": person.applied_at - 9 * day, "decided_at": since + day}
    newer = applicant(event, status=S.WAITLISTED, **dates)
    client = Client()
    client.force_login(host)
    page = reverse("tournament:applications_waitlist", kwargs={"slug": event.slug})
    assert [row.pk for row in client.get(page).context["people"]] == [person.pk, newer.pk]

    post(host, event, person, "decline")
    with pytest.raises(Rejected):  # not again until an organizer reopens it
        record_application(event, user, **names)
    post(host, event, person, "lift")
    assert person.status == S.WAITLISTED  # reopened where it was

    bulk(host, event, [person], "unlist")
    assert (person.status, seat(rescue, event, person)) == (S.APPLIED, "")  # vetted first
    post(host, event, person, "league", group=str(event.rescue.pk), group_shown="1")
    assert seat(rescue, event, person) == LEAGUE


@pytest.mark.parametrize("status", [S.APPLIED, S.WAITLISTED, S.APPROVED])
def test_a_volunteer_withdraws_at_any_step(
    event, client, status, django_capture_on_commit_callbacks
):
    person = applicant(event, GENERAL, status=status)
    client.force_login(person.user)
    with django_capture_on_commit_callbacks(execute=True):
        client.post(reverse("tournament:volunteer_withdraw", kwargs={"slug": event.slug}))
    person.refresh_from_db()
    assert person.status == S.WITHDRAWN
    assert mails(person) == [Purpose.WITHDRAWN]


def test_a_referee_with_a_calendar_item_to_come_can_be_withdrawn(event, host):
    person = make_volunteer(event)
    start = timezone.now() + datetime.timedelta(days=2)
    item = TeamEvent.objects.create(
        tournament=event, name="Shift", starts_at=start, ends_at=start + datetime.timedelta(hours=1)
    )
    TeamEventReferee.objects.create(teamevent=item, referee=person.referee)
    withdraw(person, seat=EXEC, actor=host, note="Ill.")
    person.refresh_from_db()
    assert person.status == S.WITHDRAWN
    assert not item.teameventreferee_set.exists()


def test_withdrawing_takes_the_seat_on_the_loc(event):
    user, person = loc_member(event), applicant(event, GENERAL, region="australia")
    assert seat(user, event, person) == LOC
    withdraw(Person.objects.get(user=user), seat=VOLUNTEER, actor=user)
    assert seat(user, event, person) == ""
    # Being accepted again does not bring it back.
    again = Person.objects.get(user=user)
    again.status = S.APPROVED
    again.applied_at = timezone.now()
    again.save(update_fields=["status", "applied_at"])
    assert seat(user, event, person) == ""
    # Nor does applying again after the application was deleted.
    group = event.approval_groups.get()
    group.members.create(user=user)
    delete_application(again, kind="retracted", reason="", by=user)
    assert not group.members.exists()


def test_an_organizer_who_withdraws_stays_on_the_loc(event, host):
    make_applicant(tournament=event, user=host, referee=False)
    group = event.approval_groups.create(name="LOC", region="australia")
    group.members.create(user=host)
    withdraw(Person.objects.get(user=host), seat=VOLUNTEER, actor=host)
    assert group.members.filter(user=host).exists()


def test_a_role_on_the_persons_page_accepts_nobody(event):
    """A permission role approves who gets it, so it cannot go to an open application."""
    person = send(event, applicant(event, event.rescue), event.rescue)
    client = Client()
    client.force_login(chair(event))
    data = opened_page(client, event, person)
    data["assigned_roles"] = [str(permission_role(event, "rescue.judge").pk)]
    refused = client.post(person_url(event, person), data)
    assert "assigned_roles" in refused.context["form"].errors
    person.refresh_from_db()
    assert person.status == S.APPLIED and not person.assignments.exists()


@pytest.mark.parametrize(
    "name",
    [
        *("volunteer_groups", "registration", "accommodation", "accommodation_blocks"),
        *("visa_letters", "applications_groups"),
    ],
)
def test_who_loses_their_role_while_waiting_for_the_lock_saves_nothing(
    event, host_client, host, monkeypatch, name
):
    lock = archive.lock_tournament

    def after_the_other_save(*args, **kwargs):
        event.memberships.filter(user=host).delete()
        return lock(*args, **kwargs)

    for module in (mixins, application_settings):
        monkeypatch.setattr(module, "lock_tournament", after_the_other_save)
    response = host_client.post(reverse(f"tournament:{name}", kwargs={"slug": event.slug}))
    assert response.status_code == 403


def test_withdrawing_takes_the_roles_and_the_bed(event, host):
    from core.people.accommodation_models import AccommodationRequest

    person = applicant(event, event.rescue, status=S.APPROVED)
    give_permission(person.user, event, "rescue.judge")
    bed = AccommodationRequest.objects.create(person=person, state="confirmed")
    RegistrationCase.objects.create(person=person, state="registered")
    withdraw(person, seat=EXEC, actor=host, note="No longer reachable.")
    assert not person.assignments.exists()
    assert not AccommodationRequest.objects.filter(pk=bed.pk, state="confirmed").exists()


def test_a_junior_exec_manages_the_volunteers_and_nothing_else(event, host):
    user, person = junior_exec(event), applicant(event, event.rescue)
    client = Client()
    client.force_login(user)

    def status(name, method="get", **kwargs):
        url = reverse(f"tournament:{name}", kwargs={"slug": event.slug, **kwargs})
        return getattr(client, method)(url).status_code

    assert seat(user, event, person) == EXEC
    post(user, event, person, "league", group=event.rescue.pk, group_shown="1")
    assert person.group_league == event.rescue
    other = applicant(event, GENERAL)
    post(user, event, other, "choose", group=GENERAL, group_shown="1")
    post(user, event, other, "approve")
    assert other.status == S.APPROVED and mails(other)
    for page in ("applications", "applications_waitlist", "volunteer_groups", "people", "roles"):
        assert status(page) == 200, page
    assert status("registration") == 200

    # None of the organizers' own rights: settings, roles, join links, organizers, the groups.
    assert staff_snapshot(user, event).caps() == JUNIOR_EXEC_CAPS
    for page in ("edit", "role_create", "join_links", "applications_form"):
        assert status(page) == 403, page
    for page in ("applications_rules", "applications_groups"):
        assert status(page, "post") == 403, page

    # A seat on a league committee stays the organizers' to give.
    committee = permission_role(event, "rescue.committee")
    assert not assignable_roles(user, event).filter(pk=committee.pk).exists()
    client.post(
        reverse("tournament:people_inline_assign", kwargs={"slug": event.slug}),
        {
            "row": other.pk,
            f"row_type_{other.pk}": other.league_type,
            f"row_roles_{other.pk}": "rescue.committee",
        },
    )
    assert not other.assignments.exists()

    # Nor do they give themselves a role: it would bring rights they do not have.
    me, reviewer = event.people.get(user=user), permission_role(event, "soccer.reviewer")
    with pytest.raises(ValidationError, match="your own roles"):
        assign_roles(me, [reviewer.permission], by=user)
    assert assign_roles(other, [reviewer.permission], by=user) == ["soccer.reviewer"]

    # It ends with the application, and a standard tournament has none.
    event.approval_mode = ApprovalMode.REGULAR
    event.save()
    assert staff_snapshot(user, event).caps() == frozenset()
    make_international(event)
    withdraw(event.people.get(user=user), seat=EXEC, actor=host, note="")
    assert staff_snapshot(user, event).caps() == frozenset()


def test_the_loc_notes_every_application_and_a_committee_its_own(event, host):
    rescue, loc = chair(event), loc_member(event)
    person = applicant(event, event.soccer, region="japan")
    add_comment(person, loc, staff_snapshot(loc, event), "Met them.")
    with pytest.raises(PermissionDenied):
        add_comment(person, rescue, staff_snapshot(rescue, event), "Me too.")
    person = Person.objects.get(pk=person.pk)

    def notes(user):
        rights = viewer_rights(user, event, staff_snapshot(user, event), person)
        return [note.body for note in visible_comments(person, rights)]

    assert (notes(host), notes(loc), notes(rescue)) == (["Met them."], ["Met them."], [])

    # A new note tells whoever wrote one before and still reads them, never its own author.
    send(event, person, event.rescue)
    add_comment(person, rescue, staff_snapshot(rescue, event), "Now ours.")
    send(event, person, None)
    add_comment(person, host, staff_snapshot(host, event), "Back here.")
    told = OutboundEmail.objects.filter(types__has_tag=Purpose.NEW_COMMENT).order_by("pk")
    assert [mail.to_email for mail in told] == [loc.email, loc.email]


def test_a_decision_from_an_older_page_does_nothing(event, host):
    person = applicant(event, GENERAL)
    old = decide_data(person, "choose", group=GENERAL, group_shown="1")
    post(host, event, person, "ask", note="When?")
    client = Client()
    client.force_login(host)
    url = reverse("tournament:application_decide", kwargs={"slug": event.slug, "pk": person.pk})
    client.post(url, old)
    person.refresh_from_db()
    assert person.chosen_at is None
