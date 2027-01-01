"""Who may see and do what in a region.

Four circles, each inside the next:

* a site admin reviews every region;
* *managers* (founders, chairs and site admins) run the region: they call elections, enter
  board members by hand and upload letters;
* *insiders* (managers and everybody holding a seat) see the whole workspace, the founders'
  answers and contact details included;
* *participants* (insiders, institution accounts, team mentors and everybody with a part in
  the region) see what concerns them: their institution and teams, the elections, the board and
  the bylaws.

Everybody else sees the region's public pages, from the day it is started: its name, countries
and leagues, the words that it is not an official region yet, its board and its candidates.
A region that was declined has no public page; outside its people it is a 404.
"""

from dataclasses import dataclass

from django.http import Http404
from django.shortcuts import get_object_or_404
from django.utils import timezone

from regional import institutions
from regional.models import Member, Region, Seat, StandInTeam

PUBLIC = "public"
PARTICIPANT = "participant"
INSIDER = "insider"
MANAGER = "manager"
ADMIN = "admin"


def is_site_admin(user) -> bool:
    return bool(user.is_authenticated and user.is_superuser)


@dataclass(frozen=True)
class Standing:
    """One user's relation to one region."""

    member: Member | None = None
    admin: bool = False
    founder: bool = False
    chair: bool = False
    seated: bool = False
    institution_account: bool = False
    mentor: bool = False

    @property
    def manager(self) -> bool:
        return self.admin or self.founder or self.chair

    @property
    def insider(self) -> bool:
        return self.manager or self.seated

    @property
    def participant(self) -> bool:
        return self.insider or self.member is not None or self.institution_account or self.mentor

    def allows(self, need: str, region: Region) -> bool:
        if need == PUBLIC:
            return region.is_public or self.participant
        return {
            PARTICIPANT: self.participant,
            INSIDER: self.insider,
            MANAGER: self.manager,
            ADMIN: self.admin,
        }[need]


def standing(region: Region, user) -> Standing:
    if not user.is_authenticated:
        return Standing()
    member = Member.objects.filter(region=region, user=user).first()
    today = timezone.localdate()
    seats = [
        seat
        for seat in Seat.objects.filter(region=region, member__user=user)
        if seat.is_current(today)
    ]
    return Standing(
        member=member,
        admin=user.is_superuser,
        founder=bool(member and member.is_founder),
        chair=any(seat.role == Seat.Role.CHAIR for seat in seats),
        seated=bool(seats),
        institution_account=institutions.institutions_of(region, user).exists(),
        mentor=StandInTeam.objects.filter(region=region, mentor=user).exists(),
    )


def region_for(user, slug: str, need: str) -> tuple[Region, Standing]:
    """The region and the user's standing in it; 404 when the user may not do ``need``.

    A 404, never a 403: a region being founded is not to be confirmed to people outside it.
    """
    region = get_object_or_404(Region, slug=slug)
    found = standing(region, user)
    if not found.allows(need, region):
        raise Http404
    return region, found
