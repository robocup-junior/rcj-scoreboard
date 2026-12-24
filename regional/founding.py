"""Founding a region: starting one, joining it, letters of intent, and the review decisions."""

import datetime

from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.text import slugify

from core.models import PendingToast
from regional.models import Institution, Member, Region, StandInTeam

#: First path parts of ``regional/urls.py`` that a region's address must not take.
RESERVED_SLUGS = frozenset({"start", "ballot"})

REGION_FIELDS = (
    "name",
    "countries",
    "leagues",
    "website",
    "previous_contact",
    "motivation",
    "organizational_affiliation",
    "institutional_support",
    "participants",
)
PROFILE_FIELDS = ("name", "affiliation", "bio", "contact", "contact_public")

#: States in which a region still takes founders and may be a duplicate of a new proposal.
FORMING = (Region.State.FOUNDING, Region.State.ADMITTED)

LET_IN = "admit"
DECLINE = "decline"
ACCREDIT = "accredit"
#: The review actions and the states each one is open in.
REVIEW_ACTIONS = {
    LET_IN: (Region.State.FOUNDING, Region.State.DECLINED),
    DECLINE: (Region.State.FOUNDING, Region.State.ADMITTED),
    ACCREDIT: (Region.State.ADMITTED,),
}


def unique_slug(name: str) -> str:
    """A free address for a region of this name: never a reserved word, numbered on a clash."""
    base = slugify(name)[:110] or "region"
    slug, number = base, 1
    while slug in RESERVED_SLUGS or Region.objects.filter(slug=slug).exists():
        number += 1
        slug = f"{base}-{number}"
    return slug


def similar_regions(name: str, countries) -> list[Region]:
    """Regions still forming that have this name or cover one of these countries."""
    wanted = set(countries)
    name = name.strip().casefold()
    return [
        region
        for region in Region.objects.filter(state__in=FORMING)
        if region.name.casefold() == name or wanted.intersection(region.countries)
    ]


def regions_of(user):
    """The regions the user takes part in; every region for a site admin.

    A region that was declined stays with its founders and the site admins only.
    """
    if user.is_superuser:
        return Region.objects.all()
    founder = Q(members__user=user, members__founder=Member.Founder.YES)
    part = Q(members__user=user) | Q(institutions__account=user) | Q(teams__mentor=user)
    return Region.objects.filter(
        Q(part) & ~Q(state=Region.State.DECLINED) | Q(founder, state=Region.State.DECLINED)
    ).distinct()


def founder_users(region: Region) -> list:
    members = region.members.filter(founder=Member.Founder.YES).select_related("user")
    return [member.user for member in members]


def tell(users, text: str, level=PendingToast.Level.INFO, *, by=None) -> None:
    """A toast each of ``users`` sees on their next page. ``by`` did the thing and is told
    by the page that saved it, so gets no toast."""
    PendingToast.objects.bulk_create(
        PendingToast(recipient=user, level=level, text=text) for user in users if user != by
    )


@transaction.atomic
def start_region(user, *, region: dict, profile: dict) -> Region:
    """Create the proposal and its first founder. ``region`` and ``profile`` hold the values
    of ``REGION_FIELDS`` and ``PROFILE_FIELDS``."""
    created = Region.objects.create(
        **region,
        slug=unique_slug(region["name"]),
        state=Region.State.FOUNDING,
        created_by=user,
    )
    Member.objects.create(region=created, user=user, founder=Member.Founder.YES, **profile)
    return created


def ensure_member(region: Region, user, profile: dict) -> Member:
    """The user's profile in the region, created from ``profile`` when there is none."""
    member, _ = Member.objects.get_or_create(region=region, user=user, defaults=profile)
    return member


def ask_to_join(member: Member) -> bool:
    """Save the profile as a request to join the founders; False when nothing was asked
    because the person is a founder already."""
    asked = not member.is_founder
    if asked:
        member.founder = Member.Founder.ASKED
    member.save()
    if asked:
        tell(
            founder_users(member.region),
            f"{member.name} asked to join the founders of {member.region.name}.",
        )
    return asked


def accept_founder(member: Member) -> None:
    member.founder = Member.Founder.YES
    member.save(update_fields=["founder", "updated_at"])
    tell(
        [member.user],
        f"You are now a founder of {member.region.name}.",
        PendingToast.Level.SUCCESS,
    )


def sign_letter(institution: Institution, user) -> None:
    """Record who signed the letter of intent held on ``institution``, and when."""
    institution.letter_signed_by = user
    institution.letter_signed_at = timezone.now()
    institution.save()


def confirm_institution(institution: Institution, user) -> None:
    institution.confirmed_by = user
    institution.confirmed_at = timezone.now()
    institution.save(update_fields=["confirmed_by", "confirmed_at", "updated_at"])


def may_confirm_team(team: StandInTeam, user) -> bool:
    return bool(user.is_superuser or team.institution.account_id == user.pk)


def confirm_team(team: StandInTeam, user) -> None:
    team.confirmed_by = user
    team.confirmed_at = timezone.now()
    team.save(update_fields=["confirmed_by", "confirmed_at"])
    tell(
        [team.mentor],
        f"{team.institution.name} confirmed your team {team.name}.",
        PendingToast.Level.SUCCESS,
        by=user,
    )


def decide(
    region: Region, user, action: str, *, note: str, accredited_on: datetime.date | None = None
) -> str:
    """Write a review decision and tell the founders; returns the sentence they are told."""
    if action == LET_IN:
        region.state = Region.State.ADMITTED
        text = f"{region.name} was let in. You can now call elections."
        level = PendingToast.Level.SUCCESS
    elif action == DECLINE:
        region.state = Region.State.DECLINED
        text = f"{region.name} was declined. The region's page shows the reviewer's note."
        level = PendingToast.Level.WARNING
    else:
        region.state = Region.State.ACCREDITED
        region.accredited_on = accredited_on
        text = f"{region.name} is accredited. Its page is now public."
        level = PendingToast.Level.SUCCESS
    region.reviewed_by = user
    region.reviewed_at = timezone.now()
    region.review_note = note
    region.save()
    tell(founder_users(region), text, level, by=user)
    return text
