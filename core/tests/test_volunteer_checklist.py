"""A volunteer's checklist (``/t/<slug>/volunteer/checklist/``): the state of each step as the
application moves on, and the T-shirt step that the tournament's switch adds or removes. The
privacy step is open in every row here; core/tests/test_consent_pages.py closes it."""

import datetime

import pytest

from core.people.drafts import save_draft
from core.tests.factories import make_applicant
from core.tests.volunteer_form_helpers import volunteer as volunteer
from tests.facets import scenario
from tests.helpers import change, url

pytestmark = pytest.mark.django_db


def _checklist(client, tournament):
    return client.get(url("volunteer_checklist", tournament))


def _states(page):
    return {row["step"].key: row["state"] for row in page.context["rows"]}


@pytest.mark.parametrize(
    "applied, expected, done",
    [
        (None, {"application": "todo", "accepted": "waiting", "tshirt": "todo"}, 0),
        (
            {"status": "applied", "tshirt_size": "m"},
            {"application": "done", "accepted": "waiting", "tshirt": "done"},
            2,
        ),
        (
            {"status": "approved", "tshirt_size": "xl"},
            {"application": "done", "accepted": "done", "tshirt": "done"},
            3,
        ),
        (
            {"status": "declined"},
            {"application": "done", "accepted": "closed", "tshirt": "todo"},
            1,
        ),
    ],
)
def facet_each_step_shows_where_the_volunteer_stands(
    client, volunteer, public_tournament, applied, expected, done
):
    if applied is not None:
        make_applicant(tournament=public_tournament, user=volunteer, **applied)
    page = _checklist(client, public_tournament)
    assert _states(page) == {**expected, "privacy": "todo"}
    assert page.context["done"] == done
    html = page.content.decode()
    for key in expected:  # every step has its own way to ask
        assert f"volunteer/ask/?step={key}" in html


def facet_checklist_uses_the_tournament_day_at_midnight(public_tournament, volunteer):
    from core.people.checklist import checklist

    public_tournament.timezone = "Asia/Tokyo"
    make_applicant(
        tournament=public_tournament,
        user=volunteer,
        status="approved",
        applied_at=datetime.datetime(2026, 6, 30, 16, tzinfo=datetime.UTC),
        decided_at=datetime.datetime(2026, 7, 1, 16, tzinfo=datetime.UTC),
    )
    rows = {row["step"].key: row["detail"] for row in checklist(public_tournament, volunteer)}
    assert "1 Jul 2026" in rows["application"]
    assert "2 Jul 2026" in rows["accepted"]


def facet_a_saved_draft_is_named_as_not_yet_sent(client, volunteer, public_tournament):
    save_draft(public_tournament, volunteer, {"first_name": "Grace"})
    row = _checklist(client, public_tournament).context["rows"][0]
    assert (row["step"].key, row["state"]) == ("application", "todo")
    assert "draft" in row["detail"].lower()


def facet_a_tournament_without_t_shirts_has_no_t_shirt_step(client, volunteer, public_tournament):
    change(public_tournament, tshirts_enabled=False)
    make_applicant(tournament=public_tournament, user=volunteer, status="approved")
    page = _checklist(client, public_tournament)
    assert _states(page) == {"application": "done", "privacy": "todo", "accepted": "done"}
    assert page.context["done"] == 2
    assert "T-shirt" not in page.content.decode()


def facet_another_tournaments_application_does_not_count(client, volunteer, public_tournament):
    make_applicant(user=volunteer, status="approved")  # a different tournament
    assert _states(_checklist(client, public_tournament))["application"] == "todo"


test_the_volunteer_checklist_follows_the_application = scenario("volunteer", "public_tournament")
