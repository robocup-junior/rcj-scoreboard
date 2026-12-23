"""#382 past events: prefill from the larger of two counts, shown on hover, never overwritten."""

import datetime
import zoneinfo

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from core.models import Person
from core.people.service import link_people
from core.tests.factories import (
    LeagueFactory,
    PersonFactory,
    StageFactory,
    TournamentFactory,
    UserFactory,
    VolunteerEventFactory,
)
from soccer.models import Match, Referee
from soccer.referees.past_events import counts_for, fill_if_blank
from soccer.tests.calendar_moves_helpers import run_variants
from soccer.tests.factories import (
    MatchFactory,
    MatchRefereeFactory,
    RefereeFactory,
    report_match,
)

pytestmark = pytest.mark.django_db


def _worked(referee, status=Match.Status.COMPLETED):
    """One assignment of ``referee``, in its own tournament; a played match unless told so."""
    tournament = referee.tournament
    stage = StageFactory(league=LeagueFactory(tournament=tournament))
    start = datetime.datetime.combine(
        tournament.start_date, datetime.time(9), tzinfo=zoneinfo.ZoneInfo(tournament.timezone)
    )
    match = MatchFactory(
        stage=stage,
        scheduled_start=start,
        duration=datetime.timedelta(minutes=25),
    )
    MatchRefereeFactory(match=match, referee=referee)
    if status != Match.Status.SCHEDULED:  # played, or cancelled: it carries a status
        goals = (None, None) if status == Match.Status.CANCELLED else (2, 1)
        report_match(match, *goals, status=status)


def _worked_elsewhere(user, events):
    for _ in range(events):
        _worked(RefereeFactory(tournament=TournamentFactory(), person__user=user))


def _volunteer(user, tournament, ticks):
    volunteer = Person.objects.filter(tournament=tournament, user=user).first() or PersonFactory(
        tournament=tournament, user=user
    )
    for _ in range(ticks):
        volunteer.experience.add(VolunteerEventFactory(tournament=tournament))
    return volunteer


def _the_count_is_the_larger_of_the_two_and_each_is_kept_for_the_hover(tournament):
    user = UserFactory()
    referee = RefereeFactory(tournament=tournament, person__user=user)
    _worked_elsewhere(user, 2)
    _volunteer(user, tournament, 4)
    counts = counts_for(referee)
    assert (counts.system, counts.volunteer, counts.suggested) == (2, 4, 4)
    assert (
        "Worked in our system (played matches): 2" in counts.hover
        and "Volunteer ticked: 4" in counts.hover
    )


def _this_tournament_does_not_count_as_a_past_event(tournament):
    user = UserFactory()
    referee = RefereeFactory(tournament=tournament, person__user=user)
    _worked(referee)
    assert counts_for(referee).system == 0


def _a_referee_without_an_account_has_nothing_to_suggest(tournament):
    counts = counts_for(RefereeFactory(tournament=tournament))
    assert counts.suggested is None and "unknown" in counts.hover


def _linking_fills_a_blank_but_never_overwrites_a_number(tournament):
    user = UserFactory(email="ada@example.test")
    _worked_elsewhere(user, 3)
    blank = RefereeFactory(tournament=tournament, person__email="ada@example.test")
    link_people(user)
    blank.refresh_from_db()
    assert (blank.person.user, blank.past_events) == (user, 3)

    user2 = UserFactory(email="bo@example.test")
    _worked_elsewhere(user2, 5)
    entered = RefereeFactory(tournament=tournament, person__email="bo@example.test", past_events=1)
    link_people(user2)
    entered.refresh_from_db()
    assert (entered.person.user, entered.past_events) == (user2, 1)


def _fill_if_blank_leaves_a_number_alone(tournament):
    user = UserFactory()
    _worked_elsewhere(user, 3)
    referee = RefereeFactory(tournament=tournament, person__user=user, past_events=0)
    assert fill_if_blank(referee) is False
    referee.refresh_from_db()
    assert referee.past_events == 0


def _the_edit_form_prefills_and_shows_both_numbers_on_hover(host_client, tournament):
    user = UserFactory()
    referee = RefereeFactory(tournament=tournament, person__user=user)
    _worked_elsewhere(user, 2)
    _volunteer(user, tournament, 3)
    url = reverse("tournament:referee_detail", kwargs={"slug": tournament.slug, "pk": referee.pk})
    html = host_client.get(url, follow=True).content.decode()
    assert 'name="referee-past_events"' in html and 'value="3"' in html
    assert "Worked in our system (played matches): 2" in html and "Volunteer ticked: 3" in html


def _the_detail_page_asks_when_the_stored_number_differs(host_client, tournament):
    user = UserFactory()
    referee = RefereeFactory(tournament=tournament, person__user=user, past_events=1)
    _worked_elsewhere(user, 2)
    _volunteer(user, tournament, 4)
    url = reverse("tournament:referee_detail", kwargs={"slug": tournament.slug, "pk": referee.pk})
    html = host_client.get(url, follow=True).content.decode()
    assert "data-past-events-ask" in html and "Use 4" in html
    assert "Worked in our system (played matches): 2" in html  # hover on the number
    pick = reverse(
        "tournament:referee_past_events", kwargs={"slug": tournament.slug, "pk": referee.pk}
    )
    assert host_client.post(pick, {"past_events": "4"}).status_code == 302
    referee.refresh_from_db()
    assert referee.past_events == 4
    assert "data-past-events-ask" not in host_client.get(url, follow=True).content.decode()


def _nothing_is_asked_when_the_numbers_agree(host_client, tournament):
    user = UserFactory()
    referee = RefereeFactory(tournament=tournament, person__user=user, past_events=2)
    _worked_elsewhere(user, 2)
    url = reverse("tournament:referee_detail", kwargs={"slug": tournament.slug, "pk": referee.pk})
    assert "data-past-events-ask" not in host_client.get(url, follow=True).content.decode()


# --- import ------------------------------------------------------------------------------

HEADER = "first_name,last_name,past_events\n"


def _import(client, tournament, rows, **confirm):
    upload = reverse("tournament:referee_import", kwargs={"slug": tournament.slug})
    body = (HEADER + "".join(f"{row}\n" for row in rows)).encode()
    preview = client.post(upload, {"file": SimpleUploadedFile("r.csv", body)})
    stash = client.session[f"referee_import:{tournament.pk}"]
    data = {"preview_id": stash["preview_id"], "confirm_overwrite": "on", **confirm}
    client.post(
        reverse("tournament:referee_import_confirm", kwargs={"slug": tournament.slug}), data
    )
    return preview


def _an_import_that_would_replace_a_number_asks_and_keeps_it_by_default(host_client, tournament):
    referee = RefereeFactory(
        tournament=tournament, person__first_name="Mia", person__last_name="Ng", past_events=5
    )
    preview = _import(host_client, tournament, ["Mia,Ng,2"])
    assert "data-past-events-choice" in preview.content.decode()
    referee.refresh_from_db()
    assert referee.past_events == 5


def _an_import_takes_the_files_number_only_when_the_host_chose_it(host_client, tournament):
    referee = RefereeFactory(
        tournament=tournament, person__first_name="Mia", person__last_name="Ng", past_events=5
    )
    row_number = 2
    _import(host_client, tournament, ["Mia,Ng,2"], **{f"past_events_choice_{row_number}": "file"})
    referee.refresh_from_db()
    assert referee.past_events == 2


def _an_import_fills_a_blank_without_asking(host_client, tournament):
    referee = RefereeFactory(
        tournament=tournament, person__first_name="Mia", person__last_name="Ng"
    )
    preview = _import(host_client, tournament, ["Mia,Ng,2"])
    assert "data-past-events-choice" not in preview.content.decode()
    referee.refresh_from_db()
    assert referee.past_events == 2
    assert Referee.objects.filter(tournament=tournament).count() == 1


def _only_played_matches_count_as_worked(tournament):
    user = UserFactory()
    referee = RefereeFactory(tournament=tournament, person__user=user)
    for status in (Match.Status.SCHEDULED, Match.Status.CANCELLED):
        _worked(RefereeFactory(tournament=TournamentFactory(), person__user=user), status=status)
    assert counts_for(referee).system == 0
    _worked(RefereeFactory(tournament=TournamentFactory(), person__user=user))
    assert counts_for(referee).system == 1


def test_past_events(tournament, host_client, host):
    """One world, each case a variant rolled back afterwards: building the world per test costs more than
    most cases spend checking."""
    run_variants(
        [
            _the_count_is_the_larger_of_the_two_and_each_is_kept_for_the_hover,
            _this_tournament_does_not_count_as_a_past_event,
            _a_referee_without_an_account_has_nothing_to_suggest,
            _linking_fills_a_blank_but_never_overwrites_a_number,
            _fill_if_blank_leaves_a_number_alone,
            _the_edit_form_prefills_and_shows_both_numbers_on_hover,
            _the_detail_page_asks_when_the_stored_number_differs,
            _nothing_is_asked_when_the_numbers_agree,
            _an_import_that_would_replace_a_number_asks_and_keeps_it_by_default,
            _an_import_takes_the_files_number_only_when_the_host_chose_it,
            _an_import_fills_a_blank_without_asking,
            _only_played_matches_count_as_worked,
        ],
        tournament=tournament,
        host_client=host_client,
        host=host,
    )
