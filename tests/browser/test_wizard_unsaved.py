"""CI browser coverage of the real wizard and API editor, without DOM transport doubles."""

import json

import pytest
from django.urls import reverse
from playwright.sync_api import expect

from core.models import ReminderRule
from core.setup import wizard

pytestmark = pytest.mark.django_db(transaction=True)


def reminders_page(host_page, smoke):
    wizard.enable(smoke.tournament)
    wizard.go(smoke.tournament, wizard.Position("remind"))
    host_page.goto(
        reverse("tournament:notification_settings", kwargs={"slug": smoke.tournament.slug})
    )
    expect(host_page.locator("[data-rem-now]")).to_contain_text("Now in effect")
    return host_page


def edit_reminders(page):
    page.locator('[data-reminder-row] input[type="number"]').first.fill("23")
    page.locator("form[data-wizard-continue] button").click()
    expect(page.locator("[data-wizard-dialog]")).to_be_visible()


def finish_modules(page, smoke):
    page.wait_for_url(
        "**" + reverse("tournament:setup_modules", kwargs={"slug": smoke.tournament.slug})
    )
    page.get_by_role("button", name="Finish setup", exact=True).click()
    page.wait_for_url("**/#todo")
    smoke.tournament.refresh_from_db()
    assert wizard.status(smoke.tournament, "modules") == wizard.DONE
    assert smoke.tournament.setup_wizard["closed"] is True


def test_continue_then_finish_saves_settings_and_reminder_rows(host_page, smoke):
    page = reminders_page(host_page, smoke)
    page.locator("#id_reply_to").fill("wizard@example.test")
    edit_reminders(page)
    page.locator("[data-wizard-save]").click()
    finish_modules(page, smoke)
    smoke.tournament.refresh_from_db()
    assert wizard.status(smoke.tournament, "remind") == wizard.DONE
    rule = ReminderRule.objects.get(
        tournament=smoke.tournament, category="match", league=None, team=None, discipline=""
    )
    assert rule.reminders == [{"before": 23}, {"before": 10}, {"before": 5}]
    assert smoke.tournament.notification_settings.reply_to == "wizard@example.test"


def test_stay_keeps_dirty_reminders_on_the_page(host_page, smoke):
    page = reminders_page(host_page, smoke)
    edit_reminders(page)
    page.locator("[data-wizard-stay]").click()
    expect(page.locator("[data-wizard-dialog]")).not_to_be_visible()
    expect(page.locator('[data-reminder-row] input[type="number"]').first).to_have_value("23")
    smoke.tournament.refresh_from_db()
    assert wizard.status(smoke.tournament, "remind") != wizard.DONE


@pytest.mark.console_errors_ok("the stubbed 400 save logs a failed resource load")
def test_failed_api_save_keeps_continue_from_advancing(host_page, smoke):
    page = reminders_page(host_page, smoke)
    page.route(
        "**/setup/reminders/",
        lambda route: (
            route.fulfill(
                status=400,
                content_type="application/json",
                body=json.dumps({"error": "Cannot save"}),
            )
            if route.request.method == "POST"
            else route.continue_()
        ),
    )
    edit_reminders(page)
    page.locator("[data-wizard-save]").click()
    expect(page.locator("[data-rem-error]")).to_have_text("Cannot save")
    expect(page.locator('[data-reminder-row] input[type="number"]').first).to_have_value("23")
    smoke.tournament.refresh_from_db()
    assert wizard.status(smoke.tournament, "remind") != wizard.DONE


@pytest.mark.parametrize("close", [False, True])
def test_slug_save_uses_the_updated_move_and_return_destination(host_page, smoke, close):
    wizard.enable(smoke.tournament)
    old_slug = smoke.tournament.slug
    host_page.goto(reverse("tournament:edit", kwargs={"slug": old_slug}))
    host_page.locator("#id_slug").fill("renamed-wizard-smoke")
    host_page.get_by_role(
        "button", name="Close" if close else "Continue to Leagues", exact=close
    ).click()
    expect(host_page.locator("[data-wizard-dialog]")).to_be_visible()
    host_page.locator("[data-wizard-save]").click()
    destination = "edit" if close else "league_select"
    expected = reverse(f"tournament:{destination}", kwargs={"slug": "renamed-wizard-smoke"})
    host_page.wait_for_url("**" + expected)
    smoke.tournament.refresh_from_db()
    assert smoke.tournament.slug == "renamed-wizard-smoke"
    assert smoke.tournament.setup_wizard.get("closed", False) is close


def test_continue_saves_reminders_before_required_enable_confirmation(host_page, smoke):
    from core.models import NotificationSettings

    config = NotificationSettings.objects.create(tournament=smoke.tournament, enabled=False)
    page = reminders_page(host_page, smoke)
    page.locator("#id_enabled").check()
    edit_reminders(page)
    page.locator("[data-wizard-save]").click()
    expect(page.get_by_role("heading", name="Switch on notifications?", exact=True)).to_be_visible()
    config.refresh_from_db()
    assert not config.enabled
    rule = ReminderRule.objects.get(
        tournament=smoke.tournament, category="match", league=None, team=None, discipline=""
    )
    assert rule.reminders == [{"before": 23}, {"before": 10}, {"before": 5}]
    smoke.tournament.refresh_from_db()
    assert wizard.status(smoke.tournament, "remind") != wizard.DONE
    page.get_by_role("button", name="Switch on and send welcome emails").click()
    page.wait_for_url(
        "**" + reverse("tournament:notification_settings", kwargs={"slug": smoke.tournament.slug})
    )
    expect(page.locator("[data-rem-now]")).to_contain_text("Now in effect")
    config.refresh_from_db()
    assert config.enabled
    page.locator("form[data-wizard-continue] button").click()
    finish_modules(page, smoke)
    rule.refresh_from_db()
    assert rule.reminders == [{"before": 23}, {"before": 10}, {"before": 5}]
