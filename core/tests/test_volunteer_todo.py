"""The volunteer to-dos of the tournament's list (``core.people.todo``, Shape 9): one item for each
application, enquiry and rejection notice the viewer may act on, oldest first; a dismissal is the
viewer's own, and the dashboard's category filter keeps one category."""

from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from auditlog.models import LogEntry
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from core.enquiries import service
from core.enquiries.models import Enquiry, EnquiryMailbox, EnquiryMessage
from core.enquiries.overdue import REASON, release_overdue_assignments
from core.management.commands.generate_regular_notifications import run_timed_work
from core.models import RoleRequirement
from core.people import response_times
from core.people.approval_models import ApprovalMode, Side
from core.people.models import Person
from core.people.service import assign_role
from core.people.updates import keep_application, referee_rows, settle_application, shown_state
from core.scopes import StaffSnapshot, staff_snapshot
from core.setup.todo import TodoItem, Urgency, build_panel, tournament_todo
from core.tests.factories import (
    LeagueFactory,
    PersonFactory,
    RoleFactory,
    UserFactory,
    group_member,
    make_applicant,
)
from core.tests.person_updates_helpers import _apply
from core.tests.person_updates_helpers import tour as tour
from core.tests.person_updates_helpers import volunteer as volunteer
from soccer.tests.factories import RefereeFactory
from tests.facets import run_facets
from tests.helpers import decide_data, make_caller

pytestmark = pytest.mark.django_db


def _key(category, obj):
    return f"volunteers:{category}:{obj.pk}"


def _volunteer_items(tournament, user):
    """``{key: item}`` of ``user``'s volunteer to-dos, in the list's order."""
    grouped = tournament_todo(tournament, staff=staff_snapshot(user, tournament), user=user)
    return {
        item.key: item
        for items in grouped.values()
        for item in items
        if item.key.startswith("volunteers:")
    }


def _url(name, tournament, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tournament.slug, **kwargs})


def _decide(client, tournament, person, decision):
    url = _url("application_decide", tournament, pk=person.pk)
    return client.post(url, decide_data(person, decision))


def _dismiss(client, tournament, key):
    assert client.post(_url("todo_dismiss", tournament), {"key": key}).status_code == 302


def _question(tournament, **fields):
    return service.open_enquiry(
        tournament,
        **{"source": Enquiry.Source.FORM, "from_email": "ada@example.org", "body": "Parking?"}
        | fields,
    )


def _row(name, tournament, person):
    """The to-do link to ``person``'s row on the Applications tab ``name``."""
    return _url(name, tournament) + f"?q=&once=1#person-{person.pk}"


def _dashboard_keys(client, tournament, **query):
    """The keys of the open to-dos the dashboard shows, in their order."""
    response = client.get(_url("dashboard", tournament), query)
    panel = response.context["todo_panel"]
    return [row.item.key for _, _, rows in panel.groups for row in rows] if panel else []


def facet_a_volunteer_item_is_tagged_with_the_leagues_it_counts_for(tournament, host):
    """A wished league tags the item; a wish of a sport only, every league of that sport at once."""
    first = LeagueFactory(
        tournament=tournament, abbrev="S1", name="First", league_type="soccer", order=1
    )
    LeagueFactory(tournament=tournament, abbrev="S2", name="Second", league_type="soccer", order=2)
    named = make_applicant(tournament=tournament, leagues=[first], last_name="Named")
    anywhere = make_applicant(tournament=tournament, last_name="Anywhere")  # Referee, no league
    question = _question(tournament)

    items = _volunteer_items(tournament, host)

    assert items[_key("applications", named)].tags == [("S1", "First")]
    sport = items[_key("applications", anywhere)]
    assert sport.tags == [("Soccer", "Every Soccer league")]
    assert {league.abbrev for league in sport.leagues} == {"S1", "S2"}
    assert not sport.tournament_wide
    general = items[_key("enquiries", question)]
    assert general.tournament_wide and general.tags == [("Whole tournament", "")]


def facet_a_changed_application_counts_for_its_decided_and_its_new_leagues(tour, host, volunteer):
    line = LeagueFactory(tournament=tour, abbrev="RL", name="Line", league_type="rescue", order=1)
    maze = LeagueFactory(tournament=tour, abbrev="RM", name="Maze", league_type="rescue", order=2)
    decided = {"role_name": "Judge", "league": "Line", "rank": 1}
    volunteer.application_decided = {**volunteer.application_decided, "wishes": [decided]}
    volunteer.preferred_roles = [{"role_name": "Judge", "league": "Maze", "rank": 1}]
    volunteer.wishes_changed_at = timezone.now()
    volunteer.save()

    item = _volunteer_items(tour, host)[_key("changes", volunteer)]

    assert item.leagues == (line, maze)
    assert item.tags == [("RL", "Line"), ("RM", "Maze")]


def facet_narrowing_a_referee_wish_keeps_the_previous_leagues_on_the_change(tour, host, volunteer):
    first = LeagueFactory(tournament=tour, league_type="soccer", name="First", order=1)
    second = LeagueFactory(tournament=tour, league_type="soccer", name="Second", order=2)
    any_league = {"role_name": "Referee", "league": None, "rank": 1}
    volunteer.application_decided = {**volunteer.application_decided, "wishes": [any_league]}
    volunteer.preferred_roles = [{**any_league, "league": first.name}]
    volunteer.wishes_changed_at = timezone.now()
    volunteer.save()

    item = _volunteer_items(tour, host)[_key("changes", volunteer)]
    assert {first.pk, second.pk} <= item.league_ids


def facet_each_application_is_an_item_for_those_who_decide_it(tournament, host):
    soccer = make_caller("soccer.committee", tournament)
    rescue = make_caller("rescue.committee", tournament)
    member = group_member(tournament, Side.LOCAL.value)
    # Two offer to referee (soccer); one wishes only a role of no sport, which organizers and
    # groups decide but no committee.
    referees = [make_applicant(tournament=tournament, last_name=n) for n in ("Byron", "King")]
    photographer = make_applicant(
        tournament=tournament,
        referee=False,
        preferred_roles=[{"role_name": "Photographer", "league": None, "rank": 1}],
    )
    make_applicant(tournament=tournament, status=Person.Status.APPROVED)  # decided already

    everyone = {_key("applications", person) for person in [*referees, photographer]}
    assert set(_volunteer_items(tournament, host)) == everyone
    assert set(_volunteer_items(tournament, member)) == everyone
    soccers = _volunteer_items(tournament, soccer)
    assert set(soccers) == {_key("applications", person) for person in referees}
    assert not _volunteer_items(tournament, rescue)  # not their sport
    assert not _volunteer_items(tournament, referees[0].user)
    item = soccers[_key("applications", referees[0])]
    assert item.title == "Application from Ada Byron waits for your decision"
    assert item.url == _row("applications", tournament, referees[0])
    # An approval group member decides on the dashboard: no Volunteer applications page.
    assert all(i.url.endswith("#decide") for i in _volunteer_items(tournament, member).values())


def facet_a_held_application_waits_only_for_the_side_that_confirms_it(
    tournament, host, host_client
):
    tournament.approval_mode = ApprovalMode.INTERNATIONAL
    tournament.save(update_fields=["approval_mode"])
    committee = make_caller("soccer.committee", tournament)
    held, waiting = make_applicant(tournament=tournament), make_applicant(tournament=tournament)

    _decide(host_client, tournament, held, "hold")

    held.refresh_from_db()
    assert held.status == Person.Status.HELD
    assert set(_volunteer_items(tournament, host)) == {_key("applications", waiting)}
    items = _volunteer_items(tournament, committee)
    assert set(items) == {_key("held", held), _key("applications", waiting)}
    assert items[_key("held", held)].url == _row("applications_held", tournament, held)
    # Its hold ends when the other side has not answered: that is when it is due.
    assert items[_key("held", held)].due == held.hold_until


def facet_an_application_link_shows_the_row_through_the_saved_filter(tournament, host, host_client):
    person = make_applicant(tournament=tournament, last_name="Byron")
    applications = _url("applications", tournament)
    host_client.get(applications, {"q": "Nobody"})  # the host's saved filter hides the row
    assert person not in host_client.get(applications).context["people"]

    url = _volunteer_items(tournament, host)[_key("applications", person)].url

    assert person in host_client.get(url).context["people"]
    assert person not in host_client.get(applications).context["people"]  # still saved


def facet_volunteer_items_sort_by_due_time_inside_their_urgency_group(
    tournament, host, host_client
):
    tournament.todo_notices_days, tournament.todo_applications_days = 1, 7
    tournament.save(update_fields=["todo_notices_days", "todo_applications_days"])
    now = timezone.now()
    vetoed = make_applicant(tournament=tournament, applied_at=now - timedelta(days=20))
    _decide(host_client, tournament, vetoed, "decline")
    notice = vetoed.application_decisions.get(notice_state="pending")
    notice.created_at = now - timedelta(days=3)  # due two days ago
    notice.save(update_fields=["created_at"])
    older = make_applicant(tournament=tournament, applied_at=now - timedelta(days=8))  # due -1 day
    later = make_applicant(tournament=tournament, applied_at=now - timedelta(days=2))  # due +5
    question = _question(tournament)
    message = question.messages.get()
    message.created_at = now - timedelta(days=1)  # due in a day
    message.save(update_fields=["created_at"])

    # Oldest first would put the application before the notice and ``later`` before the
    # question: inside Overdue and Before the event, the sooner due time comes first.
    assert _dashboard_keys(host_client, tournament, todo="volunteers") == [
        _key("notices", notice),
        _key("applications", older),
        _key("enquiries", question),
        _key("applications", later),
    ]


def facet_setup_items_keep_their_order_between_the_volunteer_items():
    now = datetime(2026, 11, 5, 12, tzinfo=UTC)

    def item(key, days):
        return TodoItem(
            key=key, league=None, stage=None, phase=0, title=key, hint="", url=None, cap=None,
            required=True, due=now + timedelta(days=days), done=False,
        )  # fmt: skip

    listed = [
        item("setup:b", 9),
        item("volunteers:applications:1", 8),
        item("setup:a", 7),
        item("volunteers:enquiries:2", 6),
    ]
    panel = build_panel(listed, staff=StaffSnapshot(everything=True), now=now)
    [(_, _, rows)] = panel.groups
    assert [row.item.key for row in rows] == [
        "setup:b",
        "volunteers:enquiries:2",
        "setup:a",
        "volunteers:applications:1",
    ]


def facet_a_dismissal_hides_only_that_item_and_only_from_the_viewer(tournament, host, host_client):
    soccer = make_caller("soccer.committee", tournament)
    member = group_member(tournament, Side.LOCAL.value)
    dismissed, other = make_applicant(tournament=tournament), make_applicant(tournament=tournament)

    _dismiss(host_client, tournament, _key("applications", dismissed))

    mine = _volunteer_items(tournament, host)
    assert mine[_key("applications", dismissed)].dismissed
    assert not mine[_key("applications", other)].dismissed
    assert not _volunteer_items(tournament, soccer)[_key("applications", dismissed)].dismissed
    assert not _volunteer_items(tournament, member)[_key("applications", dismissed)].dismissed


def facet_enquiries_are_items_for_those_who_answer_them_while_they_wait(tournament, host):
    soccer = make_caller("soccer.committee", tournament)
    member = group_member(tournament, Side.LOCAL.value)
    league_soccer = _question(tournament, category=Enquiry.Category.LEAGUE, sport="soccer")
    league_rescue = _question(tournament, category=Enquiry.Category.LEAGUE, sport="rescue")
    general = _question(tournament, from_name="Ada Lovelace", subject="Parking")
    answered = _question(tournament)
    answered.awaits_staff = False
    answered.save(update_fields=["awaits_staff"])
    closed = _question(tournament)
    closed.status = Enquiry.Status.CLOSED
    closed.save(update_fields=["status"])

    mine = _volunteer_items(tournament, host)
    assert set(mine) == {_key("enquiries", q) for q in (league_soccer, league_rescue, general)}
    # Without a Rescue league, the League picker can only find this under "No league".
    assert mine[_key("enquiries", league_rescue)].tournament_wide
    assert mine[_key("enquiries", general)].title == (
        "Question from Ada Lovelace waits for a reply: Parking"
    )
    assert mine[_key("enquiries", general)].url == _url(
        "mail_enquiry_detail", tournament, pk=general.pk
    )
    assert set(_volunteer_items(tournament, soccer)) == {
        _key("enquiries", q) for q in (league_soccer, general)
    }
    # An approval group decides applications; it does not answer the enquiries.
    assert not _volunteer_items(tournament, member)


def facet_a_dismissed_enquiry_comes_back_when_the_asker_writes_again(tournament, host, host_client):
    enquiry = _question(tournament)
    _dismiss(host_client, tournament, _key("enquiries", enquiry))
    service.add_note(enquiry, host, "Ask the venue.")
    assert _volunteer_items(tournament, host)[_key("enquiries", enquiry)].dismissed

    service.add_inbound(enquiry, from_email=enquiry.from_email, body="Any news?")

    assert not _volunteer_items(tournament, host)[_key("enquiries", enquiry)].dismissed


def facet_the_mailbox_is_an_item_while_it_fails_lags_or_sets_mail_aside(
    tournament, host, host_client, settings
):
    address = "ask@example.org"
    settings.ENQUIRY_MAILBOXES = {
        address: {"host": "imap.example.org", "tournament_ids": [tournament.pk]}
    }
    now = timezone.now()
    mailbox = EnquiryMailbox.objects.create(tournament=tournament, address=address)
    key = _key("mailbox", mailbox)

    def read(**fields):
        EnquiryMailbox.objects.filter(pk=mailbox.pk).update(**fields)
        return _volunteer_items(tournament, host).get(key)

    assert read() is None  # not read yet: nothing to count from
    assert read(last_checked_at=now - timedelta(minutes=50)) is None
    late = read(last_checked_at=now - timedelta(hours=2))
    assert late.title == f"Enquiries sent to {address} may not arrive"
    assert late.due == now - timedelta(hours=1)
    assert late.url == _url("mail_enquiries", tournament)

    # Dismissed, it stays away until something new goes wrong: here a failure. A committee that
    # answers enquiries dismisses it for itself.
    _dismiss(host_client, tournament, key)
    assert _volunteer_items(tournament, host)[key].dismissed
    soccer = make_caller("soccer.committee", tournament)
    assert not _volunteer_items(tournament, soccer)[key].dismissed
    committee = Client()
    committee.force_login(soccer)
    _dismiss(committee, tournament, key)
    assert _volunteer_items(tournament, soccer)[key].dismissed
    failing = read(last_error="The mailbox refused the sign-in.")
    assert not failing.dismissed
    assert "The mailbox refused the sign-in." in failing.hint

    aside = read(last_checked_at=now, last_error="", set_aside=2, set_aside_reason="Too large.")
    assert "2 e-mails were set aside: Too large." in aside.hint
    # Dismissed, it stays away that day, also once one is handled; one more brings it back, and
    # so does the next day, or a later e-mail set aside for the same reason would stay hidden.
    _dismiss(host_client, tournament, key)
    assert read(set_aside=1).dismissed
    assert not read(set_aside=3).dismissed
    assert read(set_aside=0) is None
    assert not read(set_aside=1, last_checked_at=now + timedelta(days=1)).dismissed
    # A mailbox the deployment no longer reads gives no item.
    settings.ENQUIRY_MAILBOXES = {}
    assert read(last_checked_at=now - timedelta(days=1)) is None


def facet_a_rejection_notice_is_a_to_do_until_it_is_sent(tournament, host, host_client):
    rescue = make_caller("rescue.committee", tournament)
    vetoed = make_applicant(tournament=tournament, first_name="Bob", last_name="Smith")
    _decide(host_client, tournament, vetoed, "decline")
    notice = vetoed.application_decisions.get(notice_state="pending")

    item = _volunteer_items(tournament, host)[_key("notices", notice)]
    assert item.title == "Rejection notice to Bob Smith not sent"
    assert item.url == _url("application_rejection", tournament, pk=vetoed.pk)
    assert not _volunteer_items(tournament, rescue)  # not an approver of a soccer referee

    host_client.post(
        _url("application_rejection", tournament, pk=vetoed.pk),
        {"action": "send", "subject": "Sorry", "body": "<p>No</p>", "notice": notice.pk},
    )

    assert not _volunteer_items(tournament, host)


def facet_the_category_filter_keeps_only_that_category(tournament, host_client):
    LeagueFactory(tournament=tournament)  # a league without teams: a to-do of its own
    applicant = make_applicant(tournament=tournament)
    enquiry = _question(tournament)
    application, question = _key("applications", applicant), _key("enquiries", enquiry)

    everything = _dashboard_keys(host_client, tournament)
    assert {application, question} <= set(everything)
    assert any(not key.startswith("volunteers:") for key in everything)
    # The question is due in two days, the application in three.
    assert _dashboard_keys(host_client, tournament, todo="volunteers") == [question, application]
    assert _dashboard_keys(host_client, tournament, todo="enquiries") == [question]
    # Saved: the next visit restores it; a link's ``once=1`` filter does not replace it.
    assert _dashboard_keys(host_client, tournament, todo="applications", once=1) == [application]
    assert _dashboard_keys(host_client, tournament) == [question]
    assert _dashboard_keys(host_client, tournament, todo="nonsense") == everything


def _name(user):
    return user.get_full_name() or user.email


def facet_the_due_time_is_the_sooner_of_the_days_and_the_date():
    tz = ZoneInfo("Europe/London")
    sent = datetime(2026, 11, 2, 15, 30, tzinfo=UTC)

    def due(days=None, by=None, since=sent):
        tournament = SimpleNamespace(
            start_date=date(2026, 11, 20),
            end_date=date(2026, 11, 22),
            todo_applications_days=days,
            todo_applications_by=by,
        )
        return response_times.due(tournament, "applications", since, tz)

    assert due() is None
    assert due(days=3) == sent + timedelta(days=3)
    assert due(by=date(2026, 11, 4)) == datetime(2026, 11, 4, tzinfo=tz)
    assert due(days=3, by=date(2026, 11, 4)) == datetime(2026, 11, 4, tzinfo=tz)
    assert due(days=1, by=date(2026, 11, 4)) == sent + timedelta(days=1)
    assert due(days=3, since=None) is None
    # A wait that starts on a day of the tournament is due at once, if the kind has a due time.
    during = datetime(2026, 11, 21, 9, tzinfo=UTC)
    assert due(days=3, since=during) == during
    assert due(since=during) is None


def facet_an_application_sent_on_a_tournament_day_is_overdue_at_once(tournament, host):
    tournament.start_date = timezone.localdate(timezone=ZoneInfo(tournament.timezone))
    tournament.end_date = tournament.start_date + timedelta(days=2)
    tournament.save(update_fields=["start_date", "end_date"])
    person = make_applicant(tournament=tournament)

    item = _volunteer_items(tournament, host)[_key("applications", person)]

    assert item.due == person.applied_at
    assert item.urgency(timezone.now()) == Urgency.OVERDUE


def facet_the_organizers_set_the_response_times_on_the_settings_tab(tournament, host_client):
    blank = {name: "" for kind in response_times.KINDS for name in (kind.days_field, kind.by_field)}
    host_client.post(
        _url("applications_response_times", tournament),
        blank | {"todo_applications_days": "5", "todo_applications_by": "2026-12-01"},
    )

    tournament.refresh_from_db()
    assert (tournament.todo_applications_days, tournament.todo_applications_by) == (
        5,
        date(2026, 12, 1),
    )
    assert (tournament.todo_notices_days, tournament.todo_notices_by) == (None, None)
    page = host_client.get(_url("applications_settings", tournament)).content.decode()
    assert all(f'data-response-time="{kind.key}"' in page for kind in response_times.KINDS)


def facet_a_skipped_notice_stays_due_and_says_why_and_whom_it_asks(tournament, host, host_client):
    soccer = make_caller("soccer.committee", tournament)
    rescue = make_caller("rescue.committee", tournament)
    vetoed = make_applicant(tournament=tournament)
    _decide(host_client, tournament, vetoed, "decline")
    notice = vetoed.application_decisions.get(notice_state="pending")
    notice.created_at = timezone.now() - timedelta(days=3)
    notice.save(update_fields=["created_at"])
    due = _volunteer_items(tournament, host)[_key("notices", notice)].due
    editor = _url("application_rejection", tournament, pk=vetoed.pk)

    # The Rescue committee handles no notice to a Soccer referee: it can't be asked.
    host_client.post(editor, {"action": "skip", "skip_note": "Wait", "skip_asked": rescue.pk})
    notice.refresh_from_db()
    assert notice.notice_state == "pending"

    host_client.post(
        editor,
        {
            "action": "skip",
            "skip_note": "Ask the venue first",
            "skip_asked": soccer.pk,
            "notice": notice.pk,
        },
    )

    notice.refresh_from_db()
    assert notice.notice_state == "skipped"
    entries = LogEntry.objects.get_for_object(notice)
    assert any("notice_state" in entry.changes for entry in entries)
    assert all("skip_note" not in entry.changes for entry in entries)
    mine = _volunteer_items(tournament, host)[_key("notices", notice)]
    theirs = _volunteer_items(tournament, soccer)[_key("notices", notice)]
    assert mine.due == theirs.due == due
    assert mine.urgency(timezone.now()) == Urgency.OVERDUE
    assert mine.hint.endswith(
        f"Skipped by {_name(host)}: Ask the venue first. Asked {_name(soccer)} to look."
    )
    assert theirs.hint.endswith("Asked you to look.")


def facet_the_timed_job_frees_an_enquiry_whose_assignee_let_it_go_overdue(
    tournament, host, host_client
):
    soccer = make_caller("soccer.committee", tournament)
    now = timezone.now()
    tournament.timezone = "Asia/Tokyo"
    tournament.save(update_fields=["timezone"])
    overdue, kept = _question(tournament, subject="Parking"), _question(tournament, subject="Lunch")
    for enquiry in (overdue, kept):
        message = enquiry.messages.get()
        message.created_at = now - timedelta(days=3)  # the reply was due a day ago
        message.save(update_fields=["created_at"])
    overdue.assignee, overdue.assigned_at = soccer, now - timedelta(days=3)
    overdue.save(update_fields=["assignee", "assigned_at"])
    kept.assignee, kept.assigned_at = soccer, now  # taken on when it was overdue already
    kept.save(update_fields=["assignee", "assigned_at"])
    assigned = f"Assigned to {_name(soccer)}."
    assert _volunteer_items(tournament, host)[_key("enquiries", overdue)].hint.endswith(assigned)

    assert run_timed_work(tournament.pk, now)
    assert run_timed_work(tournament.pk, now)  # once is enough

    overdue.refresh_from_db()
    kept.refresh_from_db()
    assert (overdue.assignee, overdue.unassigned_from) == (None, soccer)
    assert kept.assignee == soccer
    [note] = overdue.messages.filter(kind=EnquiryMessage.Kind.NOTE)
    assert note.body.startswith(f"No longer assigned to {_name(soccer)}: the reply was due ")
    assert "JST" in note.body
    [entry] = [
        entry
        for entry in LogEntry.objects.get_for_object(overdue)
        if (entry.additional_data or {}).get("reason") == REASON
    ]
    assert "assignee" in entry.changes_dict
    released = f"No longer assigned to {_name(soccer)}: it was overdue."
    for viewer in (host, soccer):
        item = _volunteer_items(tournament, viewer)[_key("enquiries", overdue)]
        assert item.hint.endswith(released)
    # The note has no author: the enquiry's page shows it from "Staff".
    detail = _url("mail_enquiry_detail", tournament, pk=overdue.pk)
    assert note.body in host_client.get(detail).content.decode()

    host_client.post(
        detail, {"action": "update", "status": "open", "assignee": host.pk, "category": "general"}
    )

    overdue.refresh_from_db()
    assert (overdue.assignee, overdue.unassigned_from) == (host, None)


def facet_the_timed_job_keeps_the_assignee_of_an_enquiry_answered_meanwhile(
    tournament, monkeypatch
):
    soccer = make_caller("soccer.committee", tournament)
    now = timezone.now()
    enquiry = _question(tournament)
    message = enquiry.messages.get()
    message.created_at = now - timedelta(days=3)  # the reply was due a day ago
    message.save(update_fields=["created_at"])
    enquiry.assignee, enquiry.assigned_at = soccer, now - timedelta(days=3)
    enquiry.save(update_fields=["assignee", "assigned_at"])
    due = response_times.due

    def answered_meanwhile(*args, **kwargs):
        # deliver_reply, which takes only the enquiry's row lock, ends the wait after the timed
        # job read the list.
        answered = Enquiry.objects.get(pk=enquiry.pk)
        answered.awaits_staff = False
        answered.save(update_fields=["awaits_staff"])
        return due(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(response_times, "due", answered_meanwhile)
        assert run_timed_work(tournament.pk, now)

    enquiry.refresh_from_db()
    assert enquiry.assignee == soccer
    assert not enquiry.messages.filter(kind=EnquiryMessage.Kind.NOTE).exists()


def facet_a_request_to_retract_is_an_item_for_those_who_may_delete_the_application(
    tournament, host
):
    soccer = make_caller("soccer.committee", tournament)
    person = make_applicant(tournament=tournament, status=Person.Status.APPROVED, last_name="Byron")
    person.retraction_requested_at = timezone.now() - timedelta(days=1)
    person.save(update_fields=["retraction_requested_at"])

    item = _volunteer_items(tournament, host)[_key("retractions", person)]

    assert item.title == "Ada Byron asks to retract their application"
    assert item.url == _url("application_delete", tournament, pk=person.pk)
    assert item.due == person.retraction_requested_at + timedelta(days=7)
    assert _key("retractions", person) not in _volunteer_items(tournament, soccer)


def facet_an_accepted_volunteer_who_changes_their_note_is_an_item_for_the_approvers(
    tour, host, volunteer
):
    member = group_member(tour, Side.LOCAL.value)
    assert not _volunteer_items(tour, host)

    _apply(volunteer, details={"application_note": "Second note"})

    volunteer.refresh_from_db()
    assert volunteer.note_changed_at is not None and volunteer.wishes_changed_at is None
    item = _volunteer_items(tour, host)[_key("changes", volunteer)]
    assert item.title == f"{volunteer.full_name} changed their application after it was accepted"
    assert item.hint.startswith("Changed their note on ")
    assert item.due == volunteer.note_changed_at + timedelta(days=7)
    assert item.url == _row("applications_approved", tour, volunteer)
    # A group member decides on the dashboard: the Accepted tab, which settles a change, is not
    # theirs.
    assert not _volunteer_items(tour, member)


def facet_changed_referee_answers_stay_an_item_after_another_committee_saves_the_page(tour, host):
    answers = {"organizations": ["Robo Club"]}
    referee = RefereeFactory(
        tournament=tour,
        person__user=UserFactory(),
        person__status=Person.Status.APPROVED,
        person__applied_at=timezone.now(),
        person__referee_answers=answers,
        person__referee_answers_decided=answers,
    )
    person = referee.person
    keep_application(person)

    _apply(person, referee_answers={"organizations": ["Robo Club", "Other Club"]})
    person.refresh_from_db()
    # The Rescue committee saves the page: it does not read the answers, so they still wait.
    rescue = make_caller("rescue.committee", tour)
    settle_application(person, by=rescue, shown=shown_state(person), referee_reader=False)

    person.refresh_from_db()
    assert person.wishes_changed_at is None
    assert [row.key for row in referee_rows(referee)] == ["organizations"]
    item = _volunteer_items(tour, host)[_key("changes", person)]
    assert item.hint.startswith("Changed their referee answers on ")
    assert item.due == person.referee_answers_changed_at + timedelta(days=7)
    # Answers changed before their change time was kept still have their item, due from the
    # decision, also when a later note waits too.
    person.referee_answers_changed_at = None
    person.application_note, person.note_changed_at = "Later note", timezone.now()
    person.save(update_fields=["referee_answers_changed_at", "application_note", "note_changed_at"])
    item = _volunteer_items(tour, host)[_key("changes", person)]
    assert item.hint.startswith("Changed their referee answers and note on ")
    assert item.due == person.decided_at + timedelta(days=7)


def facet_the_applications_page_links_to_the_viewers_volunteer_items(tournament, host_client):
    make_applicant(tournament=tournament)
    _question(tournament)

    page = host_client.get(_url("applications", tournament))

    assert page.context["todo_count"] == 2
    link = f'href="{_url("dashboard", tournament)}?todo=volunteers&amp;once=1#todo-dashboard"'
    assert link in page.content.decode()


def facet_a_follow_up_on_a_tournament_day_keeps_the_assignee(tournament):
    tz = ZoneInfo(tournament.timezone)
    now = timezone.now()
    tournament.start_date = timezone.localdate(timezone=tz) - timedelta(days=1)
    tournament.end_date = tournament.start_date + timedelta(days=3)
    tournament.save(update_fields=["start_date", "end_date"])
    soccer = make_caller("soccer.committee", tournament)
    enquiry = _question(tournament)
    message = enquiry.messages.get()
    message.created_at = now - timedelta(minutes=30)
    message.save(update_fields=["created_at"])
    enquiry.assignee, enquiry.assigned_at = soccer, now - timedelta(minutes=20)
    enquiry.save(update_fields=["assignee", "assigned_at"])
    EnquiryMessage.objects.create(
        enquiry=enquiry, kind=EnquiryMessage.Kind.INBOUND, body="Any news?"
    )

    assert release_overdue_assignments(tournament, now + timedelta(minutes=1)) == 0
    enquiry.refresh_from_db()
    assert enquiry.assignee == soccer


def _role_asking_age(tournament, name, minimum, **fields):
    role = RoleFactory(tournament=tournament, name=name, **fields)
    age = tournament.qualifications.get(name="Age")
    RoleRequirement.objects.create(role=role, qualification=age, minimum=minimum)
    return role


def facet_a_person_short_of_their_roles_is_one_item_for_those_who_decide_on_them(tournament, host):
    person = PersonFactory(tournament=tournament, status=Person.Status.APPROVED, age=14)
    unknown = PersonFactory(tournament=tournament, status=Person.Status.APPROVED, age=None)
    judge = _role_asking_age(tournament, "IR Judge", "16", sport="soccer")
    driver = _role_asking_age(tournament, "Driver", "18")
    for role in (judge, driver):
        assign_role(person, role, by=host)
        assign_role(unknown, role, by=host)

    [item] = _volunteer_items(tournament, host).values()
    assert item.key == _key("requirements", person)
    assert item.url == _url("person_edit", tournament, pk=person.pk)
    assert "IR Judge" in item.title and "Driver" in item.title
    # A committee: only the roles of its sport.
    [item] = _volunteer_items(tournament, make_caller("soccer.committee", tournament)).values()
    assert "IR Judge" in item.title and "Driver" not in item.title + item.hint
    assert not _volunteer_items(tournament, make_caller("rescue.committee", tournament))

    person.age = 18
    person.save(update_fields=["age"])
    assert not _volunteer_items(tournament, host)


def facet_an_accepted_shortfall_comes_back_only_when_something_new_falls_short(
    tournament, host, host_client
):
    person = PersonFactory(tournament=tournament, status=Person.Status.APPROVED, age=14)
    judge = _role_asking_age(tournament, "IR Judge", "16")
    driver = _role_asking_age(tournament, "Driver", "18")
    for role in (judge, driver):
        assign_role(person, role, by=host)
    key = _key("requirements", person)
    assert key in _dashboard_keys(host_client, tournament, todo="requirements")
    _dismiss(host_client, tournament, key)
    assert _volunteer_items(tournament, host)[key].dismissed

    person.assignments.filter(role=driver).delete()  # one of two solved
    assert _volunteer_items(tournament, host)[key].dismissed

    requirement = judge.requirements.get()
    requirement.minimum = "17"
    requirement.save()
    assert not _volunteer_items(tournament, host)[key].dismissed
    requirement.minimum = "16"
    requirement.save()
    person.age = 13
    person.save(update_fields=["age"])
    assert not _volunteer_items(tournament, host)[key].dismissed


def facet_a_committee_member_dismisses_and_restores_their_own_requirements_item(
    tournament, host, client
):
    person = PersonFactory(tournament=tournament, status=Person.Status.APPROVED, age=14)
    judge = _role_asking_age(tournament, "IR Judge", "16", sport="soccer")
    assign_role(person, judge, by=host)
    applicant = make_applicant(tournament=tournament)  # Referee: the soccer committee decides
    committee = make_caller("soccer.committee", tournament)
    client.force_login(committee)
    key = _key("requirements", person)

    def rows():
        panel = client.get(_url("dashboard", tournament)).context["todo_panel"]
        return {row.item.key: row for _, _, group in panel.groups for row in group}

    assert rows()[key].can_dismiss
    _dismiss(client, tournament, key)
    assert key not in rows()
    assert not _volunteer_items(tournament, host)[key].dismissed

    assert client.post(_url("todo_restore", tournament), {"key": key}).status_code == 302
    assert key in rows()

    # Another committee does not see it, and other volunteer items stay the organizers' to dismiss.
    other = _key("applications", applicant)
    assert not rows()[other].can_dismiss
    assert client.post(_url("todo_dismiss", tournament), {"key": other}).status_code == 403
    client.force_login(make_caller("rescue.committee", tournament))
    assert client.post(_url("todo_dismiss", tournament), {"key": key}).status_code == 400


def test_the_volunteer_to_dos_of_applications_enquiries_and_notices(
    tournament, host, host_client, monkeypatch, client, settings
):
    """One world, many facets, each rolled back (``run_facets``): the world is paid for once."""
    run_facets(
        locals(),
        facet_a_volunteer_item_is_tagged_with_the_leagues_it_counts_for,
        facet_each_application_is_an_item_for_those_who_decide_it,
        facet_a_held_application_waits_only_for_the_side_that_confirms_it,
        facet_an_application_link_shows_the_row_through_the_saved_filter,
        facet_volunteer_items_sort_by_due_time_inside_their_urgency_group,
        facet_setup_items_keep_their_order_between_the_volunteer_items,
        facet_a_dismissal_hides_only_that_item_and_only_from_the_viewer,
        facet_enquiries_are_items_for_those_who_answer_them_while_they_wait,
        facet_a_dismissed_enquiry_comes_back_when_the_asker_writes_again,
        facet_the_mailbox_is_an_item_while_it_fails_lags_or_sets_mail_aside,
        facet_a_rejection_notice_is_a_to_do_until_it_is_sent,
        facet_the_category_filter_keeps_only_that_category,
        facet_the_due_time_is_the_sooner_of_the_days_and_the_date,
        facet_an_application_sent_on_a_tournament_day_is_overdue_at_once,
        facet_the_organizers_set_the_response_times_on_the_settings_tab,
        facet_a_skipped_notice_stays_due_and_says_why_and_whom_it_asks,
        facet_the_timed_job_frees_an_enquiry_whose_assignee_let_it_go_overdue,
        facet_the_timed_job_keeps_the_assignee_of_an_enquiry_answered_meanwhile,
        facet_a_request_to_retract_is_an_item_for_those_who_may_delete_the_application,
        facet_the_applications_page_links_to_the_viewers_volunteer_items,
        facet_a_follow_up_on_a_tournament_day_keeps_the_assignee,
        facet_a_person_short_of_their_roles_is_one_item_for_those_who_decide_on_them,
        facet_an_accepted_shortfall_comes_back_only_when_something_new_falls_short,
        facet_a_committee_member_dismisses_and_restores_their_own_requirements_item,
    )
