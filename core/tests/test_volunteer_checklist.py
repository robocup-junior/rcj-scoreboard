"""A volunteer's checklist (on ``/t/<slug>/volunteer/``): the state of each step as the
application moves on, and the T-shirt step that the tournament's switch adds or removes. The
privacy step is open in every row here; core/tests/test_consent_pages.py closes it."""

import datetime

import pytest
from django.urls import reverse

from core.people.checklist import checklist
from core.people.drafts import save_draft
from core.tests.factories import make_applicant
from core.tests.volunteer_form_helpers import volunteer as volunteer
from tests.facets import facet, run_facets

pytestmark = pytest.mark.django_db


def _checklist(client, tournament):
    url = reverse("tournament:volunteer_form", kwargs={"slug": tournament.slug})
    return client.get(url)


def _states(page):
    return {row["step"].key: row["state"] for row in page.context["rows"]}


def facet_each_step_shows_where_the_volunteer_stands(client, volunteer, public_tournament):
    for applied, expected, done in [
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
    ]:
        with facet(
            (
                applied,
                expected,
                done,
            )
        ):
            make_applicant(tournament=public_tournament, user=volunteer, **applied)
            page = _checklist(client, public_tournament)
            assert _states(page) == {**expected, "privacy": "todo"}
            assert page.context["done"] == done
            html = page.content.decode()
            for key in expected:  # every step has its own way to ask
                assert f"/contact/?tournament={public_tournament.slug}&amp;step={key}" in html


def facet_checklist_uses_the_tournament_day_at_midnight(public_tournament, volunteer):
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


def facet_a_saved_draft_is_named_as_not_yet_sent(volunteer, public_tournament):
    save_draft(public_tournament, volunteer, {"first_name": "Grace"})
    row = checklist(public_tournament, volunteer)[0]
    assert (row["step"].key, row["state"]) == ("application", "todo")
    assert "draft" in row["detail"].lower()


def facet_a_tournament_without_t_shirts_has_no_t_shirt_step(client, volunteer, public_tournament):
    public_tournament.tshirts_enabled = False
    public_tournament.save(update_fields=["tshirts_enabled"])
    make_applicant(tournament=public_tournament, user=volunteer, status="approved")
    page = _checklist(client, public_tournament)
    assert _states(page) == {"application": "done", "privacy": "todo", "accepted": "done"}
    assert page.context["done"] == 2
    assert "step=tshirt" not in page.content.decode()


def facet_another_tournaments_application_does_not_count(client, volunteer, public_tournament):
    make_applicant(user=volunteer, status="approved")  # a different tournament
    assert checklist(public_tournament, volunteer)[0]["state"] == "todo"
    assert _checklist(client, public_tournament).context.get("rows") is None


def facet_a_declined_applicant_has_no_checklist(client, volunteer, public_tournament):
    make_applicant(tournament=public_tournament, user=volunteer, status="declined")
    rows = {row["step"].key: row["state"] for row in checklist(public_tournament, volunteer)}
    assert rows["accepted"] == "closed"
    assert _checklist(client, public_tournament).context.get("rows") is None


def test_the_volunteer_checklist_follows_the_application(client, volunteer, public_tournament):
    """One world, many facets, each rolled back (``run_facets``): the world is paid for once."""
    run_facets(
        locals(),
        facet_each_step_shows_where_the_volunteer_stands,
        facet_checklist_uses_the_tournament_day_at_midnight,
        facet_a_saved_draft_is_named_as_not_yet_sent,
        facet_a_tournament_without_t_shirts_has_no_t_shirt_step,
        facet_another_tournaments_application_does_not_count,
        facet_a_declined_applicant_has_no_checklist,
    )
