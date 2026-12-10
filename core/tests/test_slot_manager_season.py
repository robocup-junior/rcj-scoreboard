"""The Slot manager season on the tournament settings: shown only while people come from the
slot manager, and ignored (never lost) otherwise."""

import re

import pytest
from django.urls import reverse

from core.models import Tournament

pytestmark = pytest.mark.django_db

SLOT = Tournament.PeopleSource.SLOT_MANAGER
HERE = Tournament.PeopleSource.STANDALONE


def _url(tournament):
    return reverse("tournament:edit", kwargs={"slug": tournament.slug})


def _post(client, tournament, **overrides):
    data = {
        "name": tournament.name,
        "slug": tournament.slug,
        "timezone": tournament.timezone,
        "start_date": tournament.start_date.isoformat(),
        "end_date": tournament.end_date.isoformat(),
        **overrides,
    }
    return client.post(_url(tournament), data)


def _season_box(html):
    """The wrapper of the season field: its opening tag."""
    return re.search(r'<div id="slot-manager-season-field"[^>]*>', html).group(0)


def _set(tournament, source, season=None):
    tournament.people_source, tournament.slot_manager_season = source, season
    tournament.save(update_fields=["people_source", "slot_manager_season"])


def test_the_season_field_starts_hidden_for_entered_here(host_client, tournament):
    html = host_client.get(_url(tournament)).content.decode()
    assert " hidden" in _season_box(html)
    assert 'name="slot_manager_season"' in html  # present: the script only reveals it
    assert "<noscript>" in html  # without the script it is shown anyway


def test_the_season_field_starts_open_for_slot_manager(host_client, tournament):
    _set(tournament, SLOT, 2027)
    html = host_client.get(_url(tournament)).content.decode()
    assert " hidden" not in _season_box(html)
    assert 'value="2027"' in html


def test_slot_manager_saves_the_season(host_client, tournament):
    response = _post(host_client, tournament, people_source=SLOT, slot_manager_season="2027")
    assert response.status_code == 302
    tournament.refresh_from_db()
    assert (tournament.people_source, tournament.slot_manager_season) == (SLOT, 2027)


@pytest.mark.parametrize("season", ["1999", "2101", "abc"])
def test_a_bad_season_shows_the_error_with_the_field_open(host_client, tournament, season):
    response = _post(host_client, tournament, people_source=SLOT, slot_manager_season=season)
    assert response.status_code == 400  # a failed save
    html = response.content.decode()
    assert "slot_manager_season" in response.context["form"].errors
    assert " hidden" not in _season_box(html)
    assert 'href="#id_slot_manager_season"' in html  # the summary links to the open field
    tournament.refresh_from_db()
    assert tournament.slot_manager_season is None


@pytest.mark.parametrize("source_fields", [{}, {"people_source": ""}], ids=["omitted", "blank"])
def test_a_bad_season_keeps_the_stored_source_selected(host_client, tournament, source_fields):
    _set(tournament, SLOT, 2027)
    response = _post(host_client, tournament, slot_manager_season="1999", **source_fields)

    assert response.status_code == 400
    form = response.context["form"]
    assert "slot_manager_season" in form.errors
    assert form["people_source"].value() == SLOT
    html = response.content.decode()
    assert " hidden" not in _season_box(html)
    assert 'href="#id_slot_manager_season"' in html


def test_entered_here_ignores_the_season_and_keeps_the_stored_one(host_client, tournament):
    _set(tournament, HERE, 2026)
    # Sent by a script or an old form: a new value, and one that would not validate.
    for sent in ("2030", "abc"):
        assert (
            _post(host_client, tournament, people_source=HERE, slot_manager_season=sent).status_code
            == 302
        )
        tournament.refresh_from_db()
        assert (tournament.people_source, tournament.slot_manager_season) == (HERE, 2026)


def test_switching_back_to_entered_here_keeps_the_season_for_later(host_client, tournament):
    _set(tournament, SLOT, 2027)
    assert (
        _post(host_client, tournament, people_source=HERE, slot_manager_season="2027").status_code
        == 302
    )
    tournament.refresh_from_db()
    assert (tournament.people_source, tournament.slot_manager_season) == (HERE, 2027)
    html = host_client.get(_url(tournament)).content.decode()
    assert " hidden" in _season_box(html) and 'value="2027"' in html
