"""A region that already exists with its committee, added by a site admin.

Such a region is not founded here: it has no founders, no letters of intent to collect, no
check and no application (``regional.founding.founded_here``). It is one of the regions the
scoreboard files tournaments under (``core.regions``), which only a site admin may name, and
it is accredited from the start. Its board does not come from elections held here: the site
admin invites the chair by e-mail, and the chair then invites the rest of the board, every
seat marked as entered by hand (``regional.invitations``).
"""

import datetime

from django.db import transaction
from django.utils import timezone

from core import regions as listed_regions
from regional import founding, invitations, leagues
from regional.models import Region, Seat


class Refused(Exception):
    """The region was not added; the message is a sentence for the page."""


def addable() -> list[listed_regions.Region]:
    """The entries of the scoreboard's list of regions that can be added: every region with
    a country that no region of this site has named."""
    held = set(
        Region.objects.exclude(state=Region.State.DECLINED)
        .exclude(listed_as="")
        .values_list("listed_as", flat=True)
    )
    return [
        entry
        for entry in listed_regions.RCJ_REGIONS
        if entry.country_codes and entry.slug not in held
    ]


@transaction.atomic
def add_region(
    by,
    *,
    listed_as: str,
    league_keys: list[str],
    accredited_on: datetime.date | None,
    chair_email: str,
    chair_branch: str,
) -> Region:
    """Add the region of the entry ``listed_as`` with the leagues it runs, accredited
    (``accredited_on`` is None when the date is not known), and invite its chair of
    ``chair_branch`` by e-mail. All or nothing: an invitation that is refused or does not
    go out leaves no region. Raises ``Refused``, or ``regional.invitations.Refused`` with
    the sentence of the invitation.
    """
    if not by.is_superuser:
        raise Refused("Only a site admin adds a region that already exists.")
    entry = listed_regions.REGIONS.get(listed_as)
    if entry is None or not entry.country_codes:
        raise Refused("Pick a region from the list of regions that tournaments are filed under.")
    taken = founding.listing_refusal(
        entry.slug, Region(), countries=entry.country_codes, by_admin=True
    )
    if taken:
        raise Refused(f"{entry.name} is on this site already. {taken}")
    league_keys = [key for key in dict.fromkeys(league_keys) if key in leagues.BY_KEY]
    if not league_keys:
        raise Refused("Pick the leagues the region runs.")
    if chair_branch not in {leagues.branch_of(key) for key in league_keys}:
        raise Refused(
            f"The region runs no {leagues.BRANCH_NAMES.get(chair_branch, chair_branch)} "
            "league, so it has no chair for that branch."
        )
    region = Region.objects.create(
        name=entry.name,
        slug=founding.unique_slug(entry.name),
        countries=list(entry.country_codes),
        leagues=league_keys,
        listed_as=entry.slug,
        state=Region.State.ACCREDITED,
        accredited_on=accredited_on,
        added_with_committee=True,
        created_by=by,
        reviewed_by=by,
        reviewed_at=timezone.now(),
    )
    invitations.invite(
        region,
        by,
        chair_email,
        invitations.BOARD_SEAT,
        seat={
            "role": Seat.Role.CHAIR,
            "branch": chair_branch,
            "league": "",
            "starts_on": timezone.localdate(),
        },
    )
    return region
