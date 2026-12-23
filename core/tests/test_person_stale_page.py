"""A person page shown again after an error, or after the details changed meanwhile: it keeps the
tokens its first page posted, so the next save is judged against what was shown then, and a
refused save offers a fresh page to start from."""

import re

import pytest

from core.calendar.hours import tournament_days
from core.people.availability import day_picks
from core.people.service import give_role, referee_role
from core.tests import person_updates_helpers as updates_tests
from core.tests.facet_runner import rolled_back, run_facets
from core.tests.person_page_helpers import (
    opened_page,
    person_page_data,
    person_url,
    shown_inputs,
)
from soccer.models import Referee

pytestmark = pytest.mark.django_db

tour, volunteer = updates_tests.tour, updates_tests.volunteer  # their fixtures
_apply = updates_tests._apply


def _shown_again(response) -> dict:
    """The ``shown_*`` inputs of a page that came back with an error, as its next save posts them."""
    assert response.context["form"].errors
    return shown_inputs(response)


def _size_shown(response) -> dict:
    """The T-shirt size the page ticks, as its next save posts it (nothing when none is ticked)."""
    for tag in re.findall(r'<input[^>]*name="tshirt_size"[^>]*>', response.content.decode()):
        if re.search(r"\schecked\b", tag):
            return {"tshirt_size": re.search(r'value="([^"]*)"', tag).group(1)}
    return {}


def facet_the_page_shown_again_after_an_error_saves_once_corrected(host_client, tour, volunteer):
    page = opened_page(host_client, tour, volunteer, tshirt_size="xl")
    again = host_client.post(person_url(tour, volunteer), {**page, "first_name": ""})

    response = host_client.post(person_url(tour, volunteer), {**page, **_shown_again(again)})

    assert response.status_code == 302
    volunteer.refresh_from_db()
    assert volunteer.tshirt_size == "xl"


def facet_a_refused_stale_save_offers_the_current_details_and_saving_from_there_works(
    host_client, tour, volunteer
):
    page = opened_page(host_client, tour, volunteer, tshirt_size="xl")
    day = tournament_days(tour)[1]
    _apply(volunteer, details={"languages": "English, German"}, availability={day: None})

    refused = host_client.post(person_url(tour, volunteer), page)

    assert refused.status_code == 409
    html = refused.content.decode()
    assert ("Tshirt size", "xl") in refused.context["form"].stale_changes
    [link] = re.findall(r'href="([^"]+)" target="_blank" rel="noopener" data-stale-reload', html)
    # Posting the refused page again is refused again; the fresh page is the way out.
    assert (
        host_client.post(person_url(tour, volunteer), {**page, **_shown_again(refused)}).status_code
        == 409
    )
    fresh = host_client.get(link)
    assert fresh.status_code == 200 and "data-stale-reload" not in fresh.content.decode()
    volunteer.refresh_from_db()  # the fresh page shows the stored details
    entered = {**shown_inputs(fresh), **person_page_data(volunteer, tshirt_size="xl")}

    assert host_client.post(person_url(tour, volunteer), entered).status_code == 302
    volunteer.refresh_from_db()
    assert volunteer.tshirt_size == "xl" and volunteer.languages == "English, German"
    assert day in day_picks(volunteer)  # the volunteer's day survives


def facet_a_person_edit_does_not_remove_a_new_custom_role(host_client, tour, volunteer):
    from core.tests.factories import RoleFactory

    page = opened_page(host_client, tour, volunteer, first_name="My draft")
    role = RoleFactory(tournament=tour, permission="", is_referee=False)
    give_role(volunteer, role)
    assert host_client.post(person_url(tour, volunteer), page).status_code == 409
    assert volunteer.assignments.filter(role=role).exists()


def facet_a_break_inside_a_day_counts_as_a_change(host_client, tour, volunteer):
    import datetime

    from core.models import PersonAvailability

    page = opened_page(host_client, tour, volunteer)
    row = volunteer.availability.get()
    end = row.ends_at
    row.ends_at = end - datetime.timedelta(hours=1)
    row.save()
    PersonAvailability.objects.create(
        person=volunteer, starts_at=end - datetime.timedelta(minutes=30), ends_at=end
    )
    assert host_client.post(person_url(tour, volunteer), page).status_code == 409


def facet_the_page_shown_again_after_an_error_keeps_a_referee_role_given_meanwhile(
    host_client, tour, volunteer
):
    # Granting a referee role also adds soccer. Isolate a change to roles here.
    volunteer.set_disciplines(["soccer"])
    volunteer.save()
    page = opened_page(host_client, tour, volunteer)
    give_role(volunteer, referee_role(tour))
    again = host_client.post(person_url(tour, volunteer), {**page, "first_name": ""})

    response = host_client.post(person_url(tour, volunteer), {**page, **_shown_again(again)})

    assert response.status_code == 302
    assert Referee.objects.filter(person=volunteer).exists()
    assert volunteer.assignments.filter(role=referee_role(tour)).exists()


def facet_a_concurrent_edit_to_either_half_refuses_the_whole_person_page(
    host_client, tour, volunteer
):
    for card in [False, True]:
        with rolled_back((card,)):
            give_role(volunteer, referee_role(tour))
            volunteer.refresh_from_db()
            page = opened_page(host_client, tour, volunteer, first_name="My draft")
            if card:
                referee = Referee.objects.get(person=volunteer)
                referee.active = not referee.active
                referee.save()
            else:
                volunteer.notes = "New notes"
                volunteer.save()

            refused = host_client.post(person_url(tour, volunteer), page)

            assert refused.status_code == 409
            assert refused.context["form"]["first_name"].value() == "My draft"
            assert refused.context["referee_form" if card else "form"].stale
            volunteer.refresh_from_db()
            assert volunteer.first_name != "My draft"
            if card:
                old = referee.active
                referee.refresh_from_db()
                assert referee.active == old
            else:
                assert volunteer.notes == "New notes"


def facet_a_page_opened_while_t_shirts_were_off_keeps_the_stored_size(host_client, tour, volunteer):
    """The page shows no size while the tournament gives no T-shirt; saving it keeps the stored
    size, also when T-shirts were switched on before the save (the field is back then, and the
    post has no value for it) and when the page came back with an error first."""
    for switched_on_meanwhile, after_an_error in [(False, False), (True, False), (False, True)]:
        with rolled_back(
            (
                switched_on_meanwhile,
                after_an_error,
            )
        ):
            volunteer.tshirt_size = "xl"
            volunteer.save(update_fields=["tshirt_size"])
            tour.tshirts_enabled = False
            tour.save(update_fields=["tshirts_enabled"])
            page = opened_page(host_client, tour, volunteer, tshirt_size=None)
            if switched_on_meanwhile:
                tour.tshirts_enabled = True
                tour.save(update_fields=["tshirts_enabled"])
            if after_an_error:
                again = host_client.post(person_url(tour, volunteer), {**page, "first_name": ""})
                page = {**page, **_shown_again(again), **_size_shown(again)}

            assert host_client.post(person_url(tour, volunteer), page).status_code == 302
            volunteer.refresh_from_db()
            assert volunteer.tshirt_size == "xl"


def test_a_person_page_shown_again_or_stale_keeps_its_tokens(
    host_client, tour, volunteer, client, host
):
    """One world, many facets, each rolled back (``run_facets``): the world is paid for once."""
    run_facets(
        locals(),
        facet_the_page_shown_again_after_an_error_saves_once_corrected,
        facet_a_refused_stale_save_offers_the_current_details_and_saving_from_there_works,
        facet_a_person_edit_does_not_remove_a_new_custom_role,
        facet_a_break_inside_a_day_counts_as_a_change,
        facet_the_page_shown_again_after_an_error_keeps_a_referee_role_given_meanwhile,
        facet_a_concurrent_edit_to_either_half_refuses_the_whole_person_page,
        facet_a_page_opened_while_t_shirts_were_off_keeps_the_stored_size,
    )
