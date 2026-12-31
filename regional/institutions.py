"""Institutions and their teams: letters of intent, confirmations, and who acts for whom."""

from django.utils import timezone

from core.models import PendingToast
from regional.founding import tell
from regional.models import Institution, StandInTeam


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
