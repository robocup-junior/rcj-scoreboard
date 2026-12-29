"""User navigation through the shipped JS, with DOM transport doubles and real Django saves."""

import pytest
from django.urls import reverse

from core.setup import wizard
from core.tests.tournament_views_helpers import _update_payload
from core.tests.wizard_navigation_save_helpers import Forms, run_js

pytestmark = pytest.mark.django_db


@pytest.fixture
def continue_navigation(host_client, tournament):
    wizard.enable(tournament)
    wizard.go(tournament, wizard.Position("remind"))
    html = host_client.get(
        reverse("tournament:notification_settings", kwargs={"slug": tournament.slug})
    ).content.decode()
    form = next(f for f in Forms(html).forms if f["inputs"].get("action") == "continue")
    return {"moveAttrs": form["attrs"], "action": form["inputs"]["action"]}


@pytest.mark.parametrize("close", [False, True])
def test_form_save_uses_current_server_move_and_return_urls(close):
    result = run_js(formDirty=True, close=close, action="close" if close else "continue")
    assert result["moves"][0]["url"] == "/t/new/setup/move/"
    if close:
        assert result["moves"][0]["next"] == "/t/new/edit/"


def test_real_basics_slug_save_moves_under_the_new_slug_and_an_invalid_one_keeps_state(
    host_client, tournament
):
    wizard.enable(tournament)
    # An invalid slug keeps the state and has no navigation header.
    before = tournament.slug
    response = host_client.post(
        reverse("tournament:edit", kwargs={"slug": before}),
        _update_payload(tournament, slug="Invalid Slug!"),
        HTTP_X_REQUESTED_WITH="wizard",
    )
    assert response.status_code == 400
    assert "X-Wizard-Move" not in response
    tournament.refresh_from_db()
    assert tournament.slug == before
    assert wizard.position(tournament).step == "basics"

    # A real slug save supplies the move URL and moves under the new slug.
    old_url = reverse("tournament:edit", kwargs={"slug": tournament.slug})
    response = host_client.post(
        old_url, _update_payload(tournament, slug="wizard-renamed"), HTTP_X_REQUESTED_WITH="wizard"
    )
    assert response.status_code == 204
    assert response["X-Wizard-Saved"] == "1"
    tournament.refresh_from_db()
    assert tournament.slug == "wizard-renamed"
    expected = reverse("tournament:setup_move", kwargs={"slug": tournament.slug})
    assert response["X-Wizard-Move"] == expected
    assert response["X-Wizard-Location"] == reverse(
        "tournament:edit", kwargs={"slug": tournament.slug}
    )
    moved = host_client.post(expected, {"action": "continue", "step": "basics"}, follow=True)
    assert moved.status_code == 200
    tournament.refresh_from_db()
    assert wizard.position(tournament).step == "leagues"
    assert host_client.get(old_url).status_code == 404
