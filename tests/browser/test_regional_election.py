"""Browser checks for a regional committee's vote: what the election page does with the keys
kept in the browser (static/js/regional_election.js)."""

import json

import pytest
from django.urls import reverse
from playwright.sync_api import expect

from regional import electorate
from regional.ballot import ristretto, service
from regional.models import KeyCopy
from regional.tests import voting
from regional.tests.factories import MemberFactory, RegionFactory, SeatFactory
from tests.browser.conftest import sign_in


def _board_motion():
    """A motion being voted on by three board members, member ``n`` with key ``n`` on the roll."""
    region = RegionFactory()
    members = [SeatFactory(member=MemberFactory(region=region)).member for _ in range(3)]
    motion = service.call_motion(region, title="Budget", text="", user=region.created_by)
    service.open_voting(motion)
    for number, member in enumerate(members):
        service.enter_key(motion, member.user, electorate.OWN_SLOT, voting.key(number))
    return region, members, motion


def _kept(number):
    """Voter ``number``'s key as the browser keeps it."""
    secret = ristretto.scalar_to_bytes(voting.secret(number)).hex()
    return json.dumps({"secret": secret, "publicKey": voting.key(number)})


@pytest.mark.console_errors_ok("the browser logs the 409 that refuses the copy")
def test_a_copy_locked_while_the_key_is_replaced_is_not_stored_for_the_new_key(
    page, context, live_server, db
):
    region, members, motion = _board_motion()
    voter = members[0].user
    sign_in(context, live_server, voter)
    key_page = reverse("regional:election_key", args=[region.slug, motion.pk])
    page.goto(key_page)
    page.evaluate(
        "([name, value]) => localStorage.setItem(name, value)",
        [f"rcj.ballot.{motion.uid}.{voter.pk}.me", _kept(0)],
    )
    page.reload()
    expect(page.get_by_text("This browser holds the key")).to_be_visible()
    # Locking takes a moment in a real browser; here it waits until the test lets it go on.
    page.evaluate(
        """() => {
            const lock = RcjBallot.lockKey;
            window.locked = new Promise((resolve) => { window.letLockFinish = resolve; });
            RcjBallot.lockKey = async (...args) => {
                const copy = await lock(...args);
                await window.locked;
                return copy;
            };
        }"""
    )
    page.get_by_label("Passphrase").fill("correct horse battery")

    page.get_by_role("button", name="Save online copy").click()
    page.get_by_role("button", name="Replace my key…").click()
    page.locator("dialog[open]").get_by_role("button", name="Replace key").click()
    expect(page.get_by_text("This vote has a new key")).to_be_visible()
    page.evaluate("window.letLockFinish()")

    expect(page.get_by_text("This vote has another key on the roll now")).to_be_visible()
    assert not KeyCopy.objects.exists()


def test_a_key_another_voter_left_in_the_browser_is_not_shown_as_ones_own_ballot(
    page, context, live_server, db
):
    region, members, motion = _board_motion()
    for number in range(3):
        voting.vote(motion, number, motion.options.get(label=service.YES))
    service.close(motion)
    first, second = members[0].user, members[1].user
    # The first voter's key, as their browser keeps it: under the name used before keys were
    # kept per voter, and under the first voter's name.
    left_behind = _kept(0)
    names = [f"rcj.ballot.{motion.uid}.{who}me" for who in ("", f"{first.pk}.")]

    sign_in(context, live_server, second)
    page.goto(reverse("regional:election", args=[region.slug, motion.pk]))
    page.evaluate(
        "([names, value]) => names.forEach((name) => localStorage.setItem(name, value))",
        [names, left_behind],
    )
    page.reload()
    page.get_by_role("button", name="Check the count in this browser").click()

    expect(page.get_by_text("counting again gives the numbers shown above")).to_be_visible()
    expect(page.get_by_text("This browser holds no key for this election")).to_be_visible()
    expect(page.get_by_role("button", name="Show what it says")).to_have_count(0)
