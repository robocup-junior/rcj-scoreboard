"""Browser checks for a regional committee's vote: what the election page does with the keys
kept in the browser (static/js/regional_election.js)."""

import json

from django.urls import reverse
from playwright.sync_api import expect

from regional import electorate
from regional.ballot import ristretto, service
from regional.tests import voting
from regional.tests.factories import MemberFactory, RegionFactory, SeatFactory
from tests.browser.conftest import sign_in


def test_a_key_another_voter_left_in_the_browser_is_not_shown_as_ones_own_ballot(
    page, context, live_server, db
):
    region = RegionFactory()
    members = [SeatFactory(member=MemberFactory(region=region)).member for _ in range(3)]
    motion = service.call_motion(region, title="Budget", text="", user=region.created_by)
    service.open_voting(motion)
    for number, member in enumerate(members):
        service.enter_key(motion, member.user, electorate.OWN_SLOT, voting.key(number))
    for number in range(3):
        voting.vote(motion, number, motion.options.get(label=service.YES))
    service.close(motion)
    first, second = members[0].user, members[1].user
    # The first voter's key, as their browser keeps it: under the name used before keys were
    # kept per voter, under the first voter's name, and as if it had got under the second's.
    left_behind = json.dumps(
        {"secret": ristretto.scalar_to_bytes(voting.secret(0)).hex(), "publicKey": voting.key(0)}
    )
    names = [f"rcj.ballot.{motion.uid}.{who}me" for who in ("", f"{first.pk}.", f"{second.pk}.")]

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
