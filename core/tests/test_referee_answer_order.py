"""List order in the referee answers is no change, but for the home region (the first of
``regions``): a re-send that only reorders sets no Updated mark and no row."""

import pytest
from django.utils import timezone

from core.people.service import give_role, referee_role
from core.people.updates import referee_rows
from core.tests import person_updates_helpers as updates_tests
from core.tests.person_page_helpers import post_person_page
from soccer.models import Referee

pytestmark = pytest.mark.django_db

tour, volunteer = updates_tests.tour, updates_tests.volunteer  # their fixtures
RESCUE_JUDGE, _change = updates_tests.RESCUE_JUDGE, updates_tests._change


def test_a_reordered_resend_keeps_no_mark_after_another_sports_committee_saves(
    client_for, tour, volunteer
):
    decided = {"can": [1, 2], "conflict_teams": [3, 4], "regions": ["DE", "AT", "CH"]}
    _change(
        volunteer,
        preferred_roles=[RESCUE_JUDGE],
        application_decided={"wishes": [RESCUE_JUDGE], "note": "First note"},
        referee_answers={"can": [2, 1], "conflict_teams": [4, 3], "regions": ["DE", "CH", "AT"]},
        referee_answers_decided=decided,
        wishes_changed_at=timezone.now(),
    )
    post_person_page(client_for("rescue.committee"), tour, volunteer, assigned_roles=[])
    volunteer.refresh_from_db()
    assert volunteer.wishes_changed_at is None  # nothing new for the Soccer committee

    _change(
        volunteer,
        referee_answers={**decided, "regions": ["AT", "DE", "CH"]},
        wishes_changed_at=timezone.now(),
    )
    post_person_page(client_for("rescue.committee"), tour, volunteer, assigned_roles=[])
    volunteer.refresh_from_db()
    assert volunteer.wishes_changed_at is not None  # another home region is a change


def test_referee_rows_ignore_the_order_of_other_regions_but_not_the_home_region(tour, volunteer):
    give_role(volunteer, referee_role(tour))
    referee = Referee.objects.get(person=volunteer)
    answers = {"regions": ["DE", "AT", "CH"], "organizations": ["A", "B"]}
    _change(volunteer, referee_answers=answers, referee_answers_decided=answers)
    referee.organizations, referee.regions = ["A", "B"], ["DE", "AT", "CH"]
    referee.save()

    _change(volunteer, referee_answers={"regions": ["DE", "CH", "AT"], "organizations": ["B", "A"]})
    assert referee_rows(Referee.objects.get(pk=referee.pk)) == []

    _change(volunteer, referee_answers={**answers, "regions": ["AT", "DE", "CH"]})
    assert [row.key for row in referee_rows(Referee.objects.get(pk=referee.pk))] == ["regions"]
