"""List order in the referee answers is no change, but for the home region (the first of
``regions``): a re-send that only reorders sets no Updated mark and no row."""

import pytest
from django.utils import timezone

from core.people.service import give_role, referee_role
from core.people.updates import keep_application, referee_rows, settle_application, shown_state
from core.tests import person_updates_helpers as updates_tests
from soccer.models import Referee
from tests.helpers import change

pytestmark = pytest.mark.django_db

tour, volunteer = updates_tests.tour, updates_tests.volunteer  # their fixtures
RESCUE_JUDGE, _change = updates_tests.RESCUE_JUDGE, updates_tests._change


def _saved_by_another_sports_committee(person):
    """What the person's page does on a save by a Rescue committee, which does not read the
    referee side (the page posts the tokens of what it showed: the stored state)."""
    person.refresh_from_db()
    settle_application(person, by=person.user, shown=shown_state(person), referee_reader=False)
    person.refresh_from_db()


def test_a_reordered_resend_keeps_no_mark_after_another_sports_committee_saves(volunteer):
    decided = {"can": [1, 2], "conflict_teams": [3, 4], "regions": ["DE", "AT", "CH"]}
    _change(
        volunteer,
        preferred_roles=[RESCUE_JUDGE],
        application_decided={"wishes": [RESCUE_JUDGE], "note": "First note"},
        referee_answers={"can": [2, 1], "conflict_teams": [4, 3], "regions": ["DE", "CH", "AT"]},
        referee_answers_decided=decided,
        wishes_changed_at=timezone.now(),
    )
    _saved_by_another_sports_committee(volunteer)
    assert volunteer.wishes_changed_at is None  # nothing new for the Soccer committee

    _change(
        volunteer,
        referee_answers={**decided, "regions": ["AT", "DE", "CH"]},
        wishes_changed_at=timezone.now(),
    )
    _saved_by_another_sports_committee(volunteer)
    assert volunteer.wishes_changed_at is not None  # another home region is a change


def test_referee_rows_ignore_the_order_of_other_regions_but_not_the_home_region(tour, volunteer):
    give_role(volunteer, referee_role(tour))
    referee = Referee.objects.get(person=volunteer)
    answers = {"regions": ["DE", "AT", "CH"], "organizations": ["A", "B"]}
    _change(volunteer, referee_answers=answers, referee_answers_decided=answers)
    change(referee, organizations=["A", "B"], regions=["DE", "AT", "CH"])

    # Sending the form again compares the lists the same way.
    referee_wish = {"role_name": "Referee", "league": None, "rank": 2}
    _change(volunteer, preferred_roles=[RESCUE_JUDGE, referee_wish])
    keep_application(volunteer)
    reordered = {**answers, "organizations": ["B", "A"]}
    person = updates_tests._apply(volunteer, referee=True, referee_answers=reordered)
    person.refresh_from_db()
    assert person.wishes_changed_at is None
    moved = {**answers, "regions": ["AT", "DE", "CH"]}
    person = updates_tests._apply(volunteer, referee=True, referee_answers=moved)
    person.refresh_from_db()
    assert person.wishes_changed_at is not None

    _change(volunteer, referee_answers={"regions": ["DE", "CH", "AT"], "organizations": ["B", "A"]})
    assert referee_rows(Referee.objects.get(pk=referee.pk)) == []

    _change(volunteer, referee_answers={**answers, "regions": ["AT", "DE", "CH"]})
    assert [row.key for row in referee_rows(Referee.objects.get(pk=referee.pk))] == ["regions"]
