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


@pytest.mark.console_errors_ok("the stubbed 400 save logs a failed resource load")
def test_stay_and_a_failed_save_keep_the_dirty_reminders_and_continue_then_finish_saves(
    host_page, smoke
):
    page = reminders_page(host_page, smoke)
    page.locator("#id_reply_to").fill("wizard@example.test")
    rows = page.locator('[data-reminder-row] input[type="number"]')

    def not_done():
        smoke.tournament.refresh_from_db()
        return wizard.status(smoke.tournament, "remind") != wizard.DONE

    # Stay keeps the dirty reminders on the page.
    edit_reminders(page)
    page.locator("[data-wizard-stay]").click()
    expect(page.locator("[data-wizard-dialog]")).not_to_be_visible()
    expect(rows.first).to_have_value("23")
    assert not_done()

    # A failed API save keeps Continue from advancing.
    def fail_post(route):
        if route.request.method == "POST":
            route.fulfill(
                status=400,
                content_type="application/json",
                body=json.dumps({"error": "Cannot save"}),
            )
        else:
            route.continue_()

    page.route("**/setup/reminders/", fail_post)
    page.locator("form[data-wizard-continue] button").click()
    expect(page.locator("[data-wizard-dialog]")).to_be_visible()
    page.locator("[data-wizard-save]").click()
    expect(page.locator("[data-rem-error]")).to_have_text("Cannot save")
    expect(rows.first).to_have_value("23")
    assert not_done()

    # Continue then Save saves the settings and the reminder rows, and the wizard finishes.
    page.unroute("**/setup/reminders/", fail_post)
    page.locator("form[data-wizard-continue] button").click()
    expect(page.locator("[data-wizard-dialog]")).to_be_visible()
    page.locator("[data-wizard-save]").click()
    finish_modules(page, smoke)
    smoke.tournament.refresh_from_db()
    assert wizard.status(smoke.tournament, "remind") == wizard.DONE
    rule = ReminderRule.objects.get(
        tournament=smoke.tournament, category="match", league=None, team=None, discipline=""
    )
    assert rule.reminders == [{"before": 23}, {"before": 10}, {"before": 5}]
    assert smoke.tournament.notification_settings.reply_to == "wizard@example.test"


def test_slug_save_uses_the_updated_move_and_return_destination(host_page, smoke):
    slug = smoke.tournament.slug
    for close in (False, True):
        wizard.enable(smoke.tournament)
        old_slug, slug = slug, f"renamed-wizard-smoke-{int(close)}"
        host_page.goto(reverse("tournament:edit", kwargs={"slug": old_slug}))
        host_page.locator("#id_slug").fill(slug)
        host_page.get_by_role(
            "button", name="Close" if close else "Continue to Leagues", exact=close
        ).click()
        expect(host_page.locator("[data-wizard-dialog]")).to_be_visible()
        host_page.locator("[data-wizard-save]").click()
        destination = "edit" if close else "league_select"
        host_page.wait_for_url("**" + reverse(f"tournament:{destination}", kwargs={"slug": slug}))
        smoke.tournament.refresh_from_db()
        assert smoke.tournament.slug == slug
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
