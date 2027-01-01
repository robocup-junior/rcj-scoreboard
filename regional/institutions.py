"""Institutions and their teams: letters of intent, confirmations, and who acts for whom.

``acts_for``, ``admins_of`` and ``institutions_of`` are how every other module asks who an
institution's admins are; none of them reads ``InstitutionAdmin`` for it. Several people can
act for one institution, and one that nobody acts for is unclaimed.
"""

from django.db import transaction
from django.db.models import Prefetch
from django.utils import timezone

from core.activity.audit import audit_context
from core.models import PendingToast, User
from regional.models import Institution, InstitutionAdmin, StandInTeam
from regional.notices import tell

ASKED = InstitutionAdmin.State.ASKED
YES = InstitutionAdmin.State.YES


def _rows(institution: Institution):
    """The institution's admin rows with their accounts; from the prefetch of ``with_admins``
    when the row came through it."""
    cached = getattr(institution, "_prefetched_objects_cache", {}).get("admin_rows")
    return cached if cached is not None else institution.admin_rows.select_related("user")


def acts_for(institution: Institution, user) -> bool:
    """Whether ``user`` is an admin of the institution: signs its letter, confirms its teams.
    Somebody who only asked to act for it is not."""
    return any(row.state == YES and row.user_id == user.pk for row in _rows(institution))


def admins_of(institution: Institution) -> list:
    """The accounts that act for the institution, longest first; none while it is unclaimed."""
    return [row.user for row in _rows(institution) if row.state == YES]


def acted_for_by(user):
    """The institutions ``user`` acts for, in every region."""
    return Institution.objects.filter(admin_rows__user=user, admin_rows__state=YES)


def institutions_of(region, user):
    """The institutions of ``region`` that ``user`` acts for."""
    return acted_for_by(user).filter(region=region)


def with_admins(institutions):
    """The queryset, loading what ``admins_of`` and ``acts_for`` read along with each row."""
    return institutions.prefetch_related(
        Prefetch("admin_rows", queryset=InstitutionAdmin.objects.select_related("user"))
    )


def locked(institution: Institution) -> Institution:
    """The row, locked until the transaction ends: a change to who acts for an institution
    is checked and written under this lock, so two of them cannot both pass a rule."""
    return Institution.objects.select_for_update().get(pk=institution.pk)


@transaction.atomic
def add_admin(institution: Institution, user, by=None) -> InstitutionAdmin:
    """Make ``user`` an admin of the institution; a request of theirs is thereby accepted.
    ``by`` accepted or invited them, and is None for the person who registered it."""
    locked(institution)
    row, created = InstitutionAdmin.objects.get_or_create(
        institution=institution, user=user, defaults={"state": YES, "added_by": by}
    )
    if not created and row.state != YES:
        row.state, row.added_by, row.added_at = YES, by, timezone.now()
        row.save(update_fields=["state", "added_by", "added_at"])
    return row


def add_unclaimed(region, name: str, by) -> Institution:
    """An institution a mentor typed with a team: a name and nothing else, and nobody acts
    for it. Its country is the region's when the region has one country."""
    country = region.countries[0] if len(region.countries) == 1 else ""
    return Institution.objects.create(
        region=region, name=name, kind=Institution.Kind.OTHER, country=country, added_by=by
    )


def may_invite(institution: Institution, user, *, manager: bool) -> bool:
    """Who invites a person to act for the institution: its admins. While it has none, the
    person who added it and the region's managers, so that somebody can get it claimed."""
    if acts_for(institution, user):
        return True
    return not admins_of(institution) and (manager or institution.added_by_id == user.pk)


def requests_for(institution: Institution):
    """The people who asked to act for the institution and wait for an answer."""
    return institution.admin_rows.filter(state=ASKED).select_related("user")


def may_decide(institution: Institution, user) -> bool:
    """Who answers a request to act for the institution and removes an admin: its admins.
    While it has none, and only then, a site admin answers requests."""
    if acts_for(institution, user):
        return True
    return bool(user.is_superuser) and not admins_of(institution)


def _site_admins() -> list:
    return list(User.objects.filter(is_active=True, is_superuser=True))


@transaction.atomic
def ask(institution: Institution, user, message: str) -> bool:
    """``user`` asks to act for the institution. False when they already act for it or have
    asked; nothing is written or told then."""
    locked(institution)
    _, created = InstitutionAdmin.objects.get_or_create(
        institution=institution, user=user, defaults={"state": ASKED, "message": message}
    )
    if created:
        tell(
            admins_of(institution) or _site_admins(),
            f"{person_name(user)} asked to act for {institution.name} in "
            f"{institution.region.name}.",
            by=user,
        )
    return created


@transaction.atomic
def decide(institution: Institution, row_pk: int, by, *, accept: bool) -> bool:
    """Answer the request ``row_pk``. False when it is not waiting any more or ``by`` may not
    answer it (checked under the lock: the institution may have got an admin meanwhile)."""
    institution = locked(institution)
    row = requests_for(institution).filter(pk=row_pk).first()
    if row is None or not may_decide(institution, by):
        return False
    if accept:
        row.state, row.added_by, row.added_at = YES, by, timezone.now()
        row.save(update_fields=["state", "added_by", "added_at"])
        text, level = f"You now act for {institution.name}.", PendingToast.Level.SUCCESS
    else:
        row.delete()
        text = f"Your request to act for {institution.name} was declined."
        level = PendingToast.Level.INFO
    tell([row.user], text, level, by=by)
    return True


def removal_bar(institution: Institution, user) -> str:
    """Why ``user`` cannot stop being an admin of the institution; empty when they can.

    The last admin stays while the institution has teams waiting for its confirmation or a
    letter of intent in force: somebody has to answer for both."""
    others = [admin for admin in admins_of(institution) if admin.pk != user.pk]
    if others:
        return ""
    if institution.teams.filter(confirmed_at__isnull=True).exists():
        return (
            f"{institution.name} has teams waiting for its confirmation, and nobody else "
            "acts for it. Confirm the teams or add another institution admin first."
        )
    if institution.has_letter:
        return (
            f"{institution.name} has a letter of intent in force, and nobody else acts for "
            "it. Add another institution admin first."
        )
    return ""


def may_remove(institution: Institution, by) -> bool:
    """An admin removes any admin of the institution, themselves included (stepping down); a
    site admin removes any."""
    return bool(by.is_superuser) or acts_for(institution, by)


@transaction.atomic
def remove_admin(institution: Institution, row_pk: int, by) -> str:
    """Remove the admin ``row_pk``; returns why not, or an empty string once it is done.
    The rule is read under the lock, so two admins cannot remove each other at once."""
    institution = locked(institution)
    row = institution.admin_rows.filter(state=YES, pk=row_pk).select_related("user").first()
    if row is None or not may_remove(institution, by):
        return "Nothing was changed: that person does not act for the institution any more."
    bar = removal_bar(institution, row.user)
    if bar:
        return bar
    row.delete()
    tell([row.user], f"You no longer act for {institution.name}.", by=by)
    return ""


def person_name(user) -> str:
    return user.get_full_name() or user.email


def sign_letter(institution: Institution, user) -> None:
    """Record who signed the letter of intent held on ``institution``, and when. The entry
    of the signing in the audit log holds the whole letter as it was signed, also the parts
    that did not change since the letter before."""
    institution.letter_signed_by = user
    institution.letter_signed_at = timezone.now()
    letter = {
        "leagues": institution.letter_league_names,
        "resources": institution.letter_resources,
        "roadmap": institution.letter_roadmap,
        "signed_name": institution.letter_signed_name,
    }
    with audit_context(additional_data={"letter": letter}):
        institution.save()


def confirm_institution(institution: Institution, user) -> None:
    institution.confirmed_by = user
    institution.confirmed_at = timezone.now()
    institution.save(update_fields=["confirmed_by", "confirmed_at", "updated_at"])


def vote_bar(team: StandInTeam) -> str:
    """Why the team has no vote yet, as a sentence; empty when it has one. A team votes when
    a site admin has confirmed its institution and the institution has confirmed the team,
    and an institution nobody acts for can do neither."""
    school = team.institution
    if not admins_of(school):
        return f"No vote yet. Somebody has to claim {school.name} first."
    if not school.confirmed_at:
        return f"No vote yet. A site admin has to confirm {school.name}."
    if not team.confirmed_at:
        return f"No vote yet. {school.name} has to confirm the team."
    return ""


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
