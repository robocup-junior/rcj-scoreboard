"""Founding a region: starting one, joining it, what the check asks for, the steps to the
application, and the review decisions."""

import datetime
from dataclasses import dataclass, replace

from django.db import transaction
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone
from django.utils.text import get_text_list, slugify
from django.utils.translation import gettext as _

from core import regions as listed_regions
from core.activity.audit import audit_context
from core.models import PendingToast
from regional import board, institutions, leagues, profiles
from regional.models import INSTITUTIONS_NEEDED, Member, Profile, Region, Seat
from regional.notices import tell

#: First path parts of ``regional/urls.py`` that a region's address must not take.
RESERVED_SLUGS = frozenset({"start", "ballot", "profile", "invitation", "add"})

#: What a region is, in the order the long form asks it ...
BASIC_FIELDS = ("name", "countries", "leagues", "website", "listed_as")
#: ... and the founders' five answers.
ANSWER_FIELDS = (
    "previous_contact",
    "motivation",
    "organizational_affiliation",
    "institutional_support",
    "participants",
)
REGION_FIELDS = (*BASIC_FIELDS, *ANSWER_FIELDS)
#: What a person says about themselves when they take a part in a region: the account's name,
#: its profile, and whether this region shows the contact line.
PROFILE_FIELDS = (*profiles.ACCOUNT_FIELDS, *profiles.PROFILE_FIELDS, "contact_public")
#: What "Start a region" asks about the founder, and only where the account does not say it yet.
FOUNDER_FIELDS = (*profiles.ACCOUNT_FIELDS, "affiliation")

#: States in which a region still takes founders and may be a duplicate of a new proposal.
FORMING = (Region.State.FOUNDING, Region.State.CHECKED)

CHECK = "check"
OVERRULE = "overrule"
DECLINE = "decline"
ACCREDIT = "accredit"
#: The review actions and the states each one is open in.
REVIEW_ACTIONS = {
    CHECK: (Region.State.FOUNDING, Region.State.DECLINED),
    OVERRULE: (Region.State.FOUNDING, Region.State.DECLINED),
    DECLINE: (Region.State.FOUNDING, Region.State.CHECKED),
    ACCREDIT: (Region.State.CHECKED,),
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


def listed_entry_named(name: str) -> listed_regions.Region | None:
    """The entry of the scoreboard's list of regions that carries this name, if any."""
    slug, folded = slugify(name), name.strip().casefold()
    for entry in listed_regions.RCJ_REGIONS:
        if entry.slug == slug or entry.name.casefold() == folded:
            return entry
    return None


def name_refusal(name: str, region: Region, *, by_admin: bool) -> str:
    """Why ``region`` may not be called ``name``; empty when it may.

    A name of the scoreboard's list belongs to a region that exists already. Such a region is
    not founded here: a site admin adds it, and only a site admin gives a region its name.
    """
    entry = listed_entry_named(name)
    if entry is None or by_admin or (entry.slug == region.listed_as and region.pk):
        return ""
    return (
        f"{entry.name} is a region that already exists, so it cannot be started here. "
        "If its committee is not on this site yet, ask a site admin to add it."
    )


def listing_refusal(slug: str, region: Region, *, countries, by_admin: bool) -> str:
    """Why ``region`` may not name ``slug`` as its entry in the scoreboard's list of regions
    (``core.regions``); empty when it may.

    An entry another region of this site has named is taken. An entry the list has today
    stands for a region that exists: whether that is this region cannot be read from the data
    when the countries agree, so only a site admin names such an entry, and never one whose
    countries this region does not cover. A slug the list does not have is the entry the
    region asks for; it is free until somebody else names it.
    """
    if not slug:
        return ""
    holder = (
        Region.objects.filter(listed_as=slug)
        .exclude(state=Region.State.DECLINED)
        .exclude(pk=region.pk)
        .first()
    )
    if holder is not None:
        return f"{holder.name} has already taken the entry “{slug}”. Choose another one."
    entry = listed_regions.REGIONS.get(slug)
    if entry is None:
        return ""
    if not entry.country_codes:
        return f"“{slug}” is the entry for {entry.name} and belongs to no region."
    if not set(entry.country_codes) <= set(countries):
        return (
            f"“{slug}” is the entry of {entry.name}, which is not one of this region's "
            "countries. Choose another one."
        )
    if by_admin or (region.pk and slug == region.listed_as):
        return ""
    return (
        f"“{slug}” is the entry of {entry.name}, a region that already exists. Choose another "
        f"one, or ask a site admin to set it if this region is {entry.name}."
    )


def listing_note(region: Region) -> str:
    """What the review page says about the entry the region named."""
    if not region.listed_as:
        return "The founders have not named an entry in the scoreboard's list of regions yet."
    entry = region.listed_entry
    if entry is None:
        return (
            f"“{region.listed_as}” is not in the scoreboard's list of regions yet. It is added "
            "with a release once the region is accredited."
        )
    return f"“{entry.slug}” is in the scoreboard's list of regions today, as {entry.name}."


def own_regions(user):
    """The regions the user has a part in: as a founder or somebody who asked to join them,
    an institution admin, a mentor or a board member.

    A region that was declined stays with its founders only.
    """
    founder = Q(members__user=user, members__founder=Member.Founder.YES)
    part = (
        Q(members__user=user)
        | Q(institutions__in=institutions.acted_for_by(user))
        | Q(teams__mentor=user)
    )
    return Region.objects.filter(
        Q(part) & ~Q(state=Region.State.DECLINED) | Q(founder, state=Region.State.DECLINED)
    ).distinct()


def regions_of(user):
    """The regions the user may work in: their own, and every region for a site admin."""
    return Region.objects.all() if user.is_superuser else own_regions(user)


def your_regions(user) -> list[Region]:
    """The side menu's "Your regions": the regions the person has a part in, by name, each
    shown with its state. A site admin gets no longer list than anybody else; every region is
    on the page "Regions"."""
    return list(own_regions(user)) if user.is_authenticated else []


@dataclass(frozen=True)
class Way:
    """One way in, as a card of "Getting started" on the home page."""

    key: str
    title: str
    text: str
    label: str
    url: str
    primary: bool = False
    external: bool = False


def getting_started(user) -> list[Way]:
    """The ways into the regions that the home page shows ``user``; empty when the block is
    not shown.

    Signed-out visitors and people without a part in any region get all three. The block
    goes once the person has a part in a region ("Your regions" in the side menu takes its
    place) and is never shown to a site admin.
    """
    if user.is_authenticated and (user.is_superuser or own_regions(user).exists()):
        return []
    return [
        Way(
            "new",
            _("New to RoboCupJunior?"),
            _("What the leagues are, and how a team starts."),
            _("How to get started, on junior.robocup.org"),
            "https://junior.robocup.org/gettingstarted/",
            external=True,
        ),
        Way(
            "team",
            _("You have a team"),
            _("Register it with its league and its region. Its school or club confirms it."),
            _("Register a team"),
            reverse("regional:index"),
            primary=True,
        ),
        Way(
            "start",
            _("No regional committee where you live?"),
            _("Found one together with the schools, clubs and teams around you."),
            _("Start a region"),
            reverse("regional:start"),
        ),
    ]


def founded_here(region: Region) -> bool:
    """Whether the region goes, or went, through the founding steps. A region that a site
    admin added with the committee it already had (``regional.existing``) did not: it has no
    founders, no five answers, no check and no application, and takes no founders later."""
    return not region.added_with_committee


def founder_users(region: Region) -> list:
    members = region.members.filter(founder=Member.Founder.YES).select_related("user")
    return [member.user for member in members]


@transaction.atomic
def start_region(user, *, region: dict, person: dict) -> Region:
    """Create the proposal, write what the account lacked about its person, and make the
    person the first founder. ``region`` holds the values of ``REGION_FIELDS``; ``person``
    holds those of ``FOUNDER_FIELDS`` that the form had to ask for, and nothing the account
    or its profile said already."""
    created = Region.objects.create(
        **region,
        slug=unique_slug(region["name"]),
        state=Region.State.FOUNDING,
        created_by=user,
    )
    names = [name for name in profiles.ACCOUNT_FIELDS if name in person]
    for name in names:
        setattr(user, name, person[name])
    if names:
        user.save(update_fields=names)
    if "affiliation" in person:
        user.regional_profile, _created = Profile.objects.update_or_create(
            user=user, defaults={"affiliation": person["affiliation"]}
        )
    Member.objects.create(region=created, user=user, founder=Member.Founder.YES)
    return created


def ensure_member(region: Region, user, profile: dict) -> Member:
    """The user's part in the region. When there is none it is created, and the account's
    profile is written from ``profile``."""
    member, created = Member.objects.get_or_create(
        region=region, user=user, defaults={"contact_public": profile["contact_public"]}
    )
    if created:
        profiles.save_person(user, profile)
    return member


def ask_to_join(member: Member) -> bool:
    """Save the member as a request to join the founders; False when nothing was asked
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


def team_counts(team) -> bool:
    """A confirmed team: its institution has confirmed it and a site admin has confirmed the
    institution. The same team has a vote (``regional.electorate``)."""
    return bool(team.confirmed_at and team.institution.confirmed_at)


def _with_backing(members, schools, teams) -> list[Member]:
    members = list(members)
    for member in members:
        member.acts_for = [
            school for school in schools if institutions.acts_for(school, member.user)
        ]
        member.mentors = [team for team in teams if team.mentor_id == member.user_id]
        # Each line of "Acts for, or mentors", with the pill of what counts for the check.
        member.backing = [
            (
                f"Institution admin of {school.name}",
                "confirmed institution" if school.confirmed_at else "",
            )
            for school in member.acts_for
        ] + [
            (f"Mentor of {team.name}", "confirmed team" if team_counts(team) else "")
            for team in member.mentors
        ]
        member.backs_region = any(pill for _, pill in member.backing)
    return members


def _schools(region: Region) -> list:
    return list(institutions.with_admins(region.institutions.all()))


def with_backing(region: Region, members) -> list[Member]:
    """The members, each saying what ties the person to the region: ``acts_for`` (the
    institutions the person is an admin of), ``mentors`` (their teams), ``backing`` (a line
    and a pill for each) and ``backs_region`` (whether one of them counts for the check)."""
    return _with_backing(members, _schools(region), region.teams.select_related("institution"))


def backed_founders(founders) -> list[Member]:
    """The check rule on people. Of ``founders`` (from ``with_backing``), those who act for a
    confirmed institution or mentor a confirmed team. One is enough; the others need neither."""
    return [member for member in founders if member.backs_region]


@dataclass(frozen=True)
class Check:
    """What a site admin's check asks of a region, and what the region has of it."""

    founders: list[Member]
    #: Confirmed institutions with a letter of intent.
    ready: int
    #: The Junior leagues the region names that have no confirmed team.
    teamless: list[str]

    @property
    def backed(self) -> list[Member]:
        return backed_founders(self.founders)

    @property
    def open_steps(self) -> list[int]:
        """The numbers of the steps to the application that the check still waits for."""
        waits = (
            (2, not self.backed),
            (3, self.ready < INSTITUTIONS_NEEDED),
            (4, bool(self.teamless)),
        )
        return [number for number, open_ in waits if open_]

    @property
    def missing(self) -> list[str]:
        found = []
        if not self.backed:
            found.append(
                "a founder who acts for a confirmed institution or mentors a confirmed team"
            )
        if self.ready < INSTITUTIONS_NEEDED:
            found.append(
                f"{INSTITUTIONS_NEEDED} confirmed institutions with a letter of intent "
                f"({self.ready} so far)"
            )
        found += [f"a confirmed team in {leagues.league_name(key)}" for key in self.teamless]
        return found


def check_of(region: Region) -> Check:
    schools = _schools(region)
    teams = list(region.teams.select_related("institution"))
    founders = region.members.filter(founder=Member.Founder.YES).select_related(
        "user__regional_profile"
    )
    with_team = {team.league for team in teams if team_counts(team)}
    return Check(
        founders=_with_backing(founders, schools, teams),
        ready=sum(1 for school in schools if school.confirmed_at and school.has_letter),
        teamless=[
            key
            for key in region.leagues
            if leagues.branch_of(key) == leagues.JUNIOR and key not in with_team
        ],
    )


def missing_for_check(region: Region) -> list[str]:
    """What still keeps the region from passing a site admin's check; empty when nothing
    does, and for a region that was added with its committee, which is not checked. A site
    admin can overrule what is left with a written reason."""
    return check_of(region).missing if founded_here(region) else []


def leagues_without_rep(region: Region, seats, branch: str | None = None) -> list[str]:
    """The region's leagues (of ``branch``, when given) whose representative's seat is empty
    in ``seats``, the board of today."""
    held = {seat.league for seat in seats if seat.role == Seat.Role.LEAGUE_REP}
    return [
        key
        for key in region.leagues
        if key not in held and branch in (None, leagues.branch_of(key))
    ]


@dataclass(frozen=True)
class Step:
    """One of the eight steps to the application, as one person sees it."""

    number: int
    label: str
    who: str
    #: The words of the state pill, and its colour: "ok" done, "off" not its turn yet,
    #: "danger" declined, "" open.
    state: str
    tone: str = ""
    note: str = ""
    #: The first step this person sees that is open.
    now: bool = False


@dataclass(frozen=True)
class Guide:
    steps: list[Step]
    done: int
    total: int
    #: Founders, board members and site admins see every step; an institution admin sees
    #: steps 3 and 4, a mentor 4 and 5, and somebody with another part none.
    sees_all: bool


#: The eight steps: what each is called and who does it.
STEPS = (
    ("The region and the five answers", "Founders"),
    ("Founders, at least one of them from an institution or a team of the region", "Founders"),
    ("Three institutions with a letter of intent", "Institution admins"),
    ("A confirmed team in each Junior league", "Mentors, institution admins"),
    ("Elect the league representatives", "Teams"),
    ("Elect the chairs", "Board"),
    ("Check by a site admin", "Site admin"),
    ("Send the application", "Chair"),
)


def steps_ahead() -> list[Step]:
    """The eight steps as "Start a region" shows them beside its form: none has a state yet,
    and the first is the form itself."""
    return [
        Step(number, label, "You" if number == 1 else who, "", now=number == 1)
        for number, (label, who) in enumerate(STEPS, start=1)
    ]


def _of(have: int, total: int, word: str = "") -> tuple[str, str]:
    if total and have >= total:
        return "done", "ok"
    return f"{have} of {total}{word}", ""


def _backing_note(check: Check) -> str:
    for member in check.backed:
        for school in member.acts_for:
            if school.confirmed_at:
                return f"{member.name} acts for {school.name}."
        for team in member.mentors:
            if team_counts(team):
                return f"{member.name} mentors {team.name}."
    return ""


def _all_steps(region: Region) -> list[Step]:
    check = check_of(region)
    seats = board.current_seats(region)
    no_rep = leagues_without_rep(region, seats)
    branches = board.branches(region)
    chaired = {seat.branch for seat in seats if seat.role == Seat.Role.CHAIR}
    junior = [key for key in region.leagues if leagues.branch_of(key) == leagues.JUNIOR]

    count = len(check.founders)
    founders = (
        (f"{count} founder{'' if count == 1 else 's'}", "ok")
        if check.backed
        else ("needs an institution or a team", "")
    )
    callable_now = [
        leagues.league_name(key) for key in no_rep if key in junior and key not in check.teamless
    ]
    reps = _of(len(region.leagues) - len(no_rep), len(region.leagues), " elected")
    chairs = _of(sum(1 for branch in branches if branch in chaired), len(branches), " elected")
    if chairs[1] != "ok" and reps[1] != "ok" and not chaired:
        chairs = ("after 5", "off")

    if region.is_checked:
        checked = ("checked", "ok")
        check_note = (
            f"Marked as checked although something was missing: {region.check_overruled}"
            if region.check_overruled
            else ""
        )
    elif region.state == Region.State.DECLINED:
        checked, check_note = ("declined", "danger"), region.review_note
    else:
        check_note = (
            "A site admin reads the proposal and confirms that its people, institutions and "
            "teams are real."
        )
        if check.open_steps:
            checked = (f"needs {get_text_list(list(map(str, check.open_steps)), 'and')}", "off")
        else:
            checked = ("waiting for a site admin", "")

    waits = [
        str(number) for number, done in ((6, chairs[1] == "ok"), (7, region.is_checked)) if not done
    ]
    if region.is_official:
        application = ("accredited", "ok")
    elif waits:
        application = (f"after {get_text_list(waits, 'and')}", "off")
    else:
        application = ("ready to send", "")

    teamless = " ".join(
        f"{leagues.league_name(key)}: no confirmed team yet." for key in check.teamless
    )
    can_call = ""
    if callable_now:
        can_call = f"{get_text_list(callable_now, 'and')} " + (
            "has a confirmed team, so its election can be called now."
            if len(callable_now) == 1
            else "have a confirmed team, so their elections can be called now."
        )
    states = (
        ("done", "ok", ""),
        (*founders, _backing_note(check)),
        (*_of(check.ready, INSTITUTIONS_NEEDED), ""),
        (*_of(len(junior) - len(check.teamless), len(junior)), teamless),
        (*reps, can_call),
        (*chairs, ""),
        (*checked, check_note),
        (*application, ""),
    )
    return [
        Step(number, label, who, state, tone, note)
        for number, ((label, who), (state, tone, note)) in enumerate(
            zip(STEPS, states, strict=True), start=1
        )
    ]


def guide(region: Region, standing) -> Guide | None:
    """The steps to the application as the person of ``standing`` sees them; None for a
    region that was added with its committee, which has no such steps."""
    if not founded_here(region):
        return None
    steps = _all_steps(region)
    shown = set()
    if standing.insider:
        shown = {step.number for step in steps}
    else:
        if standing.institution_account:
            shown |= {3, 4}
        if standing.mentor:
            shown |= {4, 5}
    visible = [step for step in steps if step.number in shown]
    first_open = next((step.number for step in visible if step.tone == ""), None)
    return Guide(
        steps=[replace(step, now=step.number == first_open) for step in visible],
        done=sum(1 for step in steps if step.tone == "ok"),
        total=len(steps),
        sees_all=standing.insider,
    )


def decide(
    region: Region,
    user,
    action: str,
    *,
    note: str,
    reason: str = "",
    accredited_on: datetime.date | None = None,
) -> str:
    """Write a review decision and tell the founders; returns the sentence they are told.
    ``reason`` is why the check was overruled, and is kept until the next check or decline.
    The entry of an overruling in the audit log names what was missing."""
    missing = missing_for_check(region) if action == OVERRULE else []
    if action in (CHECK, OVERRULE):
        region.state = Region.State.CHECKED
        region.check_overruled = reason if action == OVERRULE else ""
        text = (
            f"A site admin has marked {region.name} as checked although something was "
            f"missing. The reason: {reason}"
            if action == OVERRULE
            else f"A site admin has checked {region.name}. The region can now send its "
            "application once the chairs are elected."
        )
        level = PendingToast.Level.SUCCESS
    elif action == DECLINE:
        region.state = Region.State.DECLINED
        region.check_overruled = ""
        text = f"{region.name} was declined. The region's page shows the reviewer's note."
        level = PendingToast.Level.WARNING
    else:
        region.state = Region.State.ACCREDITED
        region.accredited_on = accredited_on
        text = f"{region.name} is accredited. It is now an official RoboCup region."
        level = PendingToast.Level.SUCCESS
    region.reviewed_by = user
    region.reviewed_at = timezone.now()
    region.review_note = note
    with audit_context(additional_data={"missing": missing} if missing else None):
        region.save()
    tell(founder_users(region), text, level, by=user)
    return text
