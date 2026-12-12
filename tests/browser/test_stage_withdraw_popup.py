"""Withdraw on a stage's Fixtures page asks in a pop-up (rcj.dialog) with the confirmation page's
question; Cancel changes nothing, and the pop-up's Withdraw withdraws the team and comes back to
the Fixtures page."""

import pytest
from django.urls import reverse
from playwright.sync_api import expect

from core.models import StageEntry
from core.tests.factories import StageEntryFactory, TeamFactory
from soccer.tests.factories import make_soccer_stage


@pytest.fixture
def stage(smoke):
    """A round-robin stage in the smoke league with four teams entered, nothing generated."""
    stage, _ = make_soccer_stage(league=smoke.league, rr_legs=1)
    for name in ("Team A", "Team B", "Team C", "Team D"):
        StageEntryFactory(stage=stage, team=TeamFactory(league=smoke.league, name=name))
    return stage


def test_withdraw_asks_in_a_pop_up_and_withdraws_on_yes(host_page, smoke, stage):
    page = host_page
    kw = {"slug": smoke.tournament.slug, "abbrev": smoke.league.abbrev, "pk": stage.pk}
    fixtures = reverse("tournament:entry_list", kwargs=kw)
    entry = stage.entries.get(team__name="Team A")
    withdraw = reverse("tournament:entry_withdraw", kwargs={**kw, "eid": entry.pk})
    page.goto(fixtures)
    page.wait_for_function("window.rcj && rcj.dialog")
    link = page.locator(f'a[data-withdraw-popup][href="{withdraw}"]').first
    dialog = page.locator(".rcj-dialog")

    link.click()
    expect(dialog).to_contain_text(f"Withdraw Team A from {stage.name}?")
    expect(dialog.locator('[data-rcj="action"]')).to_have_text("Yes, withdraw Team A")
    dialog.locator('[data-rcj="cancel"]').click()
    expect(dialog).to_have_count(0)
    assert page.url.endswith(fixtures)
    entry.refresh_from_db()
    assert entry.status == StageEntry.Status.ACTIVE

    link.click()
    dialog.locator('[data-rcj="action"]').click()
    page.wait_for_url(f"**{fixtures}")
    expect(page.locator(f'a[data-withdraw-popup][href="{withdraw}"]')).to_have_count(0)
    entry.refresh_from_db()
    assert entry.status == StageEntry.Status.WITHDRAWN
