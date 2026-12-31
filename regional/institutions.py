"""Institutions and their teams: letters of intent, confirmations, and who acts for whom.

``acts_for``, ``admins_of`` and ``institutions_of`` are how every other module asks who an
institution's admins are; none of them reads the institution's own columns for it.
"""

from django.utils import timezone

from core.models import PendingToast
from regional.models import Institution, StandInTeam
from regional.notices import tell


def acts_for(institution: Institution, user) -> bool:
    """Whether ``user`` is an admin of the institution: signs its letter, confirms its teams."""
    return institution.account_id == user.pk


def admins_of(institution: Institution) -> list:
    """The accounts that act for the institution."""
    return [institution.account]


def acted_for_by(user):
    """The institutions ``user`` acts for, in every region."""
    return Institution.objects.filter(account=user)


def institutions_of(region, user):
    """The institutions of ``region`` that ``user`` acts for."""
    return acted_for_by(user).filter(region=region)


def with_admins(institutions):
    """The queryset, loading what ``admins_of`` reads along with each row."""
    return institutions.select_related("account")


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
    return bool(user.is_superuser or acts_for(team.institution, user))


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
