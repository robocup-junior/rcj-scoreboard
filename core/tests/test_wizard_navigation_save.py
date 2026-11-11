"""User navigation through the shipped JS, with DOM transport doubles and real Django saves."""

import json
import shutil
import subprocess
from html.parser import HTMLParser
from pathlib import Path

import pytest
from django.conf import settings
from django.urls import reverse

from core import wizard
from core.tests.test_tournament_views import _update_payload

pytestmark = pytest.mark.django_db


class Forms(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.forms = []
        self.current = None
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "form":
            self.current = {"attrs": attrs, "inputs": {}}
            self.forms.append(self.current)
        elif tag == "input" and self.current is not None:
            self.current["inputs"][attrs.get("name")] = attrs.get("value", "")

    def handle_endtag(self, tag):
        if tag == "form":
            self.current = None


def run_js(**config):
    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    script = Path(__file__).parent / "js/wizard_navigation.cjs"
    result = subprocess.run(
        ["node", str(script), json.dumps(config)],
        cwd=settings.BASE_DIR,
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(result.stdout)


@pytest.fixture
def continue_navigation(host_client, tournament):
    wizard.enable(tournament)
    wizard.go(tournament, wizard.Position("remind"))
    html = host_client.get(
        reverse("tournament:notification_settings", kwargs={"slug": tournament.slug})
    ).content.decode()
    form = next(f for f in Forms(html).forms if f["inputs"].get("action") == "continue")
    return {"moveAttrs": form["attrs"], "action": form["inputs"]["action"]}


@pytest.mark.parametrize("change", ["formDirty", "reminderDirty"])
def test_continue_saves_dirty_settings_and_current_reminder_level(continue_navigation, change):
    result = run_js(
        **continue_navigation, category="briefing", level="l:teams:42", **{change: True}
    )
    assert result["dialogs"] == 1
    assert len(result["moves"]) == 1
    assert result["moves"][0]["action"] == "continue"
    posts = [r for r in result["requests"] if r["method"] == "POST"]
    assert len(posts) == 1
    if change == "reminderDirty":
        assert posts[0]["body"] == {
            "category": "briefing",
            "level": "l:teams:42",
            "verb": "replace",
            "rows": [{"before": 23}],
            "preview": False,
        }


def test_continue_waits_for_both_dirty_form_and_reminder_save(continue_navigation):
    result = run_js(**continue_navigation, formDirty=True, reminderDirty=True)
    assert result["dialogs"] == 1
    assert len([r for r in result["requests"] if r["method"] == "POST"]) == 2
    assert len(result["moves"]) == 1


@pytest.mark.parametrize("control", ["fail", "stay"])
def test_failed_reminder_save_or_stay_keeps_edits_on_page(continue_navigation, control):
    result = run_js(**continue_navigation, reminderDirty=True, **{control: True})
    assert result["dialogs"] == 1
    assert result["moves"] == []
    if control == "fail":
        assert result["error"] == "Refused"


def test_unchanged_and_explicitly_saved_reminders_do_not_prompt(continue_navigation):
    for config in ({}, {"reminderDirty": True, "explicit": True}):
        result = run_js(**continue_navigation, **config)
        assert result["dialogs"] == 0
        assert len(result["moves"]) == 1


def test_unsaved_suggested_reminders_are_saved_before_continuing(continue_navigation):
    result = run_js(**continue_navigation, unsaved=True)
    assert result["dialogs"] == 1
    assert any(r["method"] == "POST" for r in result["requests"])
    assert len(result["moves"]) == 1


@pytest.mark.parametrize("close", [False, True])
def test_form_save_uses_current_server_move_and_return_urls(close):
    result = run_js(formDirty=True, close=close, action="close" if close else "continue")
    assert result["moves"][0]["url"] == "/t/new/setup/move/"
    if close:
        assert result["moves"][0]["next"] == "/t/new/edit/"


def test_refused_form_save_still_opens_refusal_page_without_moving():
    result = run_js(formDirty=True, refused=True)
    assert result["moves"] == []
    assert result["assigned"] == ["/login/"]


def test_real_basics_slug_save_supplies_move_url_and_moves_under_new_slug(host_client, tournament):
    wizard.enable(tournament)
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


def test_real_invalid_slug_save_keeps_state_and_has_no_navigation_header(host_client, tournament):
    wizard.enable(tournament)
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
