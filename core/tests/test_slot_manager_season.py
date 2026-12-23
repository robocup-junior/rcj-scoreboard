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


def test_the_slot_manager_season_is_shown_saved_validated_and_never_lost(host_client, tournament):
    # Entered here: the field starts hidden (present, so the script only reveals it).
    html = host_client.get(_url(tournament)).content.decode()
    assert " hidden" in _season_box(html)
    assert 'name="slot_manager_season"' in html
    assert "<noscript>" in html  # without the script it is shown anyway

    # Slot manager saves the season, and the field starts open.
    response = _post(host_client, tournament, people_source=SLOT, slot_manager_season="2027")
    assert response.status_code == 302
    tournament.refresh_from_db()
    assert (tournament.people_source, tournament.slot_manager_season) == (SLOT, 2027)
    html = host_client.get(_url(tournament)).content.decode()
    assert " hidden" not in _season_box(html)
    assert 'value="2027"' in html

    # A bad season shows the error with the field open, and keeps the stored source selected
    # whether the source is sent, blank or omitted.
    for season, source_fields in (
        ("1999", {"people_source": SLOT}),
        ("2101", {"people_source": ""}),
        ("abc", {}),
    ):
        response = _post(host_client, tournament, slot_manager_season=season, **source_fields)
        assert response.status_code == 400, (season, source_fields)  # a failed save
        form = response.context["form"]
        html = response.content.decode()
        assert "slot_manager_season" in form.errors
        assert form["people_source"].value() == SLOT
        assert " hidden" not in _season_box(html)
        assert 'href="#id_slot_manager_season"' in html  # the summary links to the open field
        tournament.refresh_from_db()
        assert tournament.slot_manager_season == 2027

    # Entered here ignores the season and keeps the stored one, also when it would not validate.
    _set(tournament, HERE, 2026)
    for sent in ("2030", "abc"):
        response = _post(host_client, tournament, people_source=HERE, slot_manager_season=sent)
        assert response.status_code == 302
        tournament.refresh_from_db()
        assert (tournament.people_source, tournament.slot_manager_season) == (HERE, 2026)

    # Switching back to entered here keeps the season for later.
    _set(tournament, SLOT, 2027)
    response = _post(host_client, tournament, people_source=HERE, slot_manager_season="2027")
    assert response.status_code == 302
    tournament.refresh_from_db()
    assert (tournament.people_source, tournament.slot_manager_season) == (HERE, 2027)
    html = host_client.get(_url(tournament)).content.decode()
    assert " hidden" in _season_box(html) and 'value="2027"' in html
