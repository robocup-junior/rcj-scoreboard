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


@pytest.mark.sweep
def test_continue_saves_what_is_dirty_and_waits_for_it(continue_navigation):
    """The Continue button's JS against the page's real form: one page render, many runs."""
    # Dirty settings or a dirty current reminder level are saved before moving on.
    for change in ("formDirty", "reminderDirty"):
        result = run_js(
            **continue_navigation, category="briefing", level="l:teams:42", **{change: True}
        )
        assert result["dialogs"] == 1, change
        assert len(result["moves"]) == 1, change
        assert result["moves"][0]["action"] == "continue", change
        posts = [r for r in result["requests"] if r["method"] == "POST"]
        assert len(posts) == 1, change
        if change == "reminderDirty":
            assert posts[0]["body"] == {
                "category": "briefing",
                "level": "l:teams:42",
                "verb": "replace",
                "rows": [{"before": 23}],
                "preview": False,
            }

    # It waits for both the dirty form and the reminder save.
    result = run_js(**continue_navigation, formDirty=True, reminderDirty=True)
    assert result["dialogs"] == 1
    assert len([r for r in result["requests"] if r["method"] == "POST"]) == 2
    assert len(result["moves"]) == 1

    # A failed reminder save, or choosing to stay, keeps the edits on the page.
    for control in ("fail", "stay"):
        result = run_js(**continue_navigation, reminderDirty=True, **{control: True})
        assert result["dialogs"] == 1, control
        assert result["moves"] == [], control
        if control == "fail":
            assert result["error"] == "Refused"

    # Unchanged and explicitly saved reminders do not prompt.
    for config in ({}, {"reminderDirty": True, "explicit": True}):
        result = run_js(**continue_navigation, **config)
        assert result["dialogs"] == 0
        assert len(result["moves"]) == 1

    # Unsaved suggested reminders are saved before continuing.
    result = run_js(**continue_navigation, unsaved=True)
    assert result["dialogs"] == 1
    assert any(r["method"] == "POST" for r in result["requests"])
    assert len(result["moves"]) == 1


@pytest.mark.sweep
@pytest.mark.parametrize("close", [False, True])
def test_form_save_uses_current_server_move_and_return_urls(close):
    result = run_js(formDirty=True, close=close, action="close" if close else "continue")
    assert result["moves"][0]["url"] == "/t/new/setup/move/"
    if close:
        assert result["moves"][0]["next"] == "/t/new/edit/"


@pytest.mark.sweep
def test_refused_form_save_still_opens_refusal_page_without_moving():
    result = run_js(formDirty=True, refused=True)
    assert result["moves"] == []
    assert result["assigned"] == ["/login/"]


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
