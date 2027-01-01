"""Invitations by e-mail to a seat on a region's board or to act for an institution.

``invite`` writes the invitation and mails the link; ``accept`` gives the signed-in account
what it was invited to. Both raise ``Refused`` with a sentence for the page.

What keeps an address private:

* ``invite`` never looks up whether the address has an account. Every refusal it raises
  (the day's limit, an open invitation, a seat that cannot be given, a mail that did not go
  out) depends on the inviting person, the region and the seat only.
* The link carries a random token of which only the SHA-256 is stored. A link that is
  unknown, used, taken back or too old finds nothing (``by_token``).
* ``accept`` takes the invitation for the signed-in account only when the account's address
  is the invited one. The rule on chair terms is read here and not in ``invite``, where its
  answer would tell whether the address is somebody of the region.
"""

import datetime
import hashlib
import logging
import secrets
import smtplib

from django.conf import settings
from django.core.mail import send_mail
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone
from django_ratelimit.core import is_ratelimited

from core import site_address
from core.models import PendingToast, User
from core.views.auth import _site_mail_key
from regional import board, founding, institutions, leagues
from regional.bylaws import template
from regional.models import Institution, Invitation, Member, Region, Seat
from regional.models.invitation import KEPT_DAYS
from regional.notices import tell

logger = logging.getLogger(__name__)

#: Invitations one person can send in 24 hours, counted over all regions and both kinds.
A_DAY = 5
KEPT = datetime.timedelta(days=KEPT_DAYS)

BOARD_SEAT = Invitation.Kind.BOARD_SEAT
INSTITUTION_ADMIN = Invitation.Kind.INSTITUTION_ADMIN

LIMIT_REACHED = (
    f"You have sent {A_DAY} invitations in the last 24 hours, and that is the most one "
    "person can send in a day. Nothing was sent. Try again tomorrow."
)
BUSY = "Too many invitations are being sent right now. Nothing was sent. Try again later."
NOT_SENT = "The invitation could not be sent. Nothing was saved. Try again later."
GONE = (
    "This invitation cannot be accepted any more. Ask the person who invited you to send a new one."
)
NOT_YOURS = (
    "This invitation was sent to another address. Sign out, then sign in with the address "
    "the invitation was sent to."
)


class Refused(Exception):
    """The invitation was not sent or not accepted; the message is a sentence for the page."""


def normalise(email: str) -> str:
    return (email or "").strip().lower()


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def open_invitations(now: datetime.datetime | None = None):
    """The invitations that can still be accepted."""
    now = now or timezone.now()
    return Invitation.objects.filter(
        accepted_at__isnull=True, taken_back_at__isnull=True, created_at__gt=now - KEPT
    )


def by_token(token: str) -> Invitation | None:
    """The invitation a link still opens; None for an unknown, used, taken-back or expired
    link, and the caller tells none of those apart."""
    return (
        open_invitations()
        .filter(token_hash=token_hash(token or ""))
        .select_related("region", "institution", "invited_by")
        .first()
    )


def _chair_taken(region: Region, branch: str, starts_on: datetime.date) -> str:
    """Why a chair cannot be seated by hand from ``starts_on``: the branch has one then."""
    held = Seat.objects.filter(region=region, role=Seat.Role.CHAIR, branch=branch)
    if any(seat.last_day >= starts_on for seat in held):
        return (
            f"{region.name} has a chair for the {leagues.BRANCH_NAMES[branch]} leagues whose "
            "term has not ended. A chair is replaced by an election."
        )
    return ""


def _seat_fields(region: Region, seat: dict) -> dict:
    """The seat of an invitation, checked: which seats are given by hand at all.

    In a region founded here only Major members and Major league representatives are: the
    Junior representatives and both chairs are elected. A region that a site admin added
    with its committee (``added_with_committee``) enters its whole board this way.
    """
    role, branch = seat["role"], seat["branch"]
    league, starts_on = seat.get("league") or "", seat["starts_on"]
    if role not in Seat.Role.values or branch not in leagues.BRANCH_NAMES:
        raise Refused("Pick a role and a branch for the seat.")
    whole_board = region.added_with_committee
    if role == Seat.Role.CHAIR:
        if not whole_board:
            raise Refused("A chair is elected and cannot be entered by hand.")
        if taken := _chair_taken(region, branch, starts_on):
            raise Refused(taken)
    if branch == leagues.JUNIOR and not whole_board:
        raise Refused("Junior board members are elected and cannot be entered by hand.")
    if role == Seat.Role.LEAGUE_REP:
        if league not in leagues.BY_KEY or leagues.branch_of(league) != branch:
            raise Refused("Pick the league this person represents.")
    else:
        league = ""
    return {"role": role, "branch": branch, "league": league, "starts_on": starts_on}


def _link(token: str) -> str:
    """The address of the accept page for ``token``; empty when the site's address is not
    known (no ``PUBLIC_BASE_URL`` and no request being answered)."""
    base = settings.PUBLIC_BASE_URL or site_address.answering() or site_address.served()
    return f"{base}{reverse('regional:invitation')}?token={token}" if base else ""


def mail_text(invitation: Invitation, link: str) -> tuple[str, str]:
    """Subject and plain text of the invitation mail: the region, who invites, what for, and
    the link. The same words for every address."""
    region, inviter = invitation.region, institutions.person_name(invitation.invited_by)
    if invitation.kind == INSTITUTION_ADMIN:
        subject = f"Invitation to act for {invitation.institution.name} in {region.name}"
        what = (
            f"{inviter} invites you to act for {invitation.institution.name} in the region "
            f"{region.name} on the RCJ Scoreboard. An institution admin signs the "
            "institution's letter of intent and confirms its teams."
        )
    else:
        subject = f"Invitation to the board of {region.name}"
        what = (
            f"{inviter} invites you to a seat on the board of the region {region.name} on "
            f"the RCJ Scoreboard: {invitation.seat_title}, from "
            f"{invitation.starts_on:%-d %B %Y}."
        )
    text = (
        f"{what}\n\n"
        f"Open this link to read the invitation and accept it:\n\n{link}\n\n"
        "You sign in with this e-mail address first. If you have no account yet, signing in "
        f"creates one. The link works for {KEPT_DAYS} days. If you do not want to accept, "
        "ignore this e-mail and nothing happens.\n"
    )
    return subject, text


def _send(invitation: Invitation, token: str) -> bool:
    link = _link(token)
    if not link:
        logger.warning("invitation not sent: the site's address is not known")
        return False
    subject, text = mail_text(invitation, link)
    try:
        send_mail(subject=subject, message=text, from_email=None, recipient_list=[invitation.email])
    except (ValueError, smtplib.SMTPException, OSError) as exc:
        # The text of the exception can hold the address.
        logger.warning("send_mail failed for an invitation: %s", type(exc).__name__)
        return False
    return True


def _site_rate(_group, _request):
    return f"{settings.REGIONAL_INVITATIONS_PER_HOUR}/h"


def _site_ceiling_reached() -> bool:
    """Count one invitation mail against the site's hourly ceiling
    (``REGIONAL_INVITATIONS_PER_HOUR``), the way the sign-in counts new accounts; True when
    this one is over it. One bucket for the whole site: no request is looked at."""
    return is_ratelimited(
        None, group="regional-invitation-site", key=_site_mail_key, rate=_site_rate, increment=True
    )


@transaction.atomic
def invite(
    region: Region,
    by,
    email: str,
    kind: str,
    *,
    institution: Institution | None = None,
    seat: dict | None = None,
) -> Invitation:
    """Invite ``email`` to the seat ``seat`` (``role``, ``branch``, ``league``, ``starts_on``)
    on the board of ``region``, or to act for ``institution``, and mail the link.

    Whether ``by`` may invite is the caller's to check. Raises ``Refused`` when ``by`` has
    sent ``A_DAY`` invitations in the last 24 hours, when an invitation of this kind to the
    address is open in the region, when the seat is not one that is given by hand, when the
    whole site has sent ``REGIONAL_INVITATIONS_PER_HOUR`` invitations this hour, or when the
    mail did not go out; nothing is kept then. Does the same for an address with and
    without an account.
    """
    email, now = normalise(email), timezone.now()
    # Two invitations sent at once by one person are counted one after the other.
    User.objects.select_for_update().get(pk=by.pk)
    sent = Invitation.objects.filter(invited_by=by, created_at__gt=now - datetime.timedelta(days=1))
    if sent.count() >= A_DAY:
        raise Refused(LIMIT_REACHED)
    if kind == BOARD_SEAT:
        fields = _seat_fields(region, seat)
    else:
        if institution is None or institution.region_id != region.pk:
            raise Refused("Pick the institution the person is invited to act for.")
        fields = {"institution": institution}
    still_open = (
        f"An invitation to {email} is already open in {region.name}. Take it back before "
        "you send a new one."
    )
    same = Invitation.objects.filter(
        region=region, email=email, kind=kind, accepted_at__isnull=True, taken_back_at__isnull=True
    )
    if same.filter(created_at__gt=now - KEPT).exists():
        raise Refused(still_open)
    same.delete()  # expired; the open-once constraint would hold them against the new one
    # Last of the refusals, so only an invitation that would go out is counted.
    if _site_ceiling_reached():
        logger.warning("invitation not sent: the site's hourly ceiling is reached")
        raise Refused(BUSY)
    token = secrets.token_urlsafe(32)
    try:
        with transaction.atomic():
            invitation = Invitation.objects.create(
                region=region,
                email=email,
                kind=kind,
                token_hash=token_hash(token),
                invited_by=by,
                created_at=now,
                **fields,
            )
    except IntegrityError:
        # Somebody else invited the address between the check and the write.
        raise Refused(still_open) from None
    if not _send(invitation, token):
        raise Refused(NOT_SENT)
    return invitation


def is_for(invitation: Invitation, user) -> bool:
    """Whether the signed-in account is the one that was invited: same address."""
    return user.is_authenticated and normalise(user.email) == invitation.email


def _seat(invitation: Invitation, member: Member) -> Seat:
    """The seat of the invitation for ``member``, for the term the bylaws in force give it.
    The rules on a chair are read now: how long this person has been chair, and whether the
    branch got a chair since the invitation was sent."""
    region, role, branch = invitation.region, invitation.role, invitation.branch
    starts_on = invitation.starts_on
    terms, _ = template.in_force(region)
    years = terms["rep_term_years"]
    if role == Seat.Role.CHAIR:
        bar = _chair_taken(region, branch, starts_on) or board.chair_bar(member, branch, starts_on)
        if bar:
            raise Refused(bar)
        years = terms["chair_term_years"]
    return Seat.objects.create(
        region=region,
        member=member,
        role=role,
        branch=branch,
        league=invitation.league,
        starts_on=starts_on,
        ends_on=board.term_end(starts_on, years),
        by_hand=True,
    )


@transaction.atomic
def accept(invitation: Invitation, user, *, profile: dict | None = None) -> Invitation:
    """Give ``user`` what the invitation is for: the seat on the board, created now from the
    fields kept on the invitation, or a place among the institution's admins.

    Raises ``Refused`` when the invitation is not open any more, when ``user`` is not the
    account of the invited address, or when the rule on chair terms bars the seat. ``profile``
    (the values of ``regional.founding.PROFILE_FIELDS``) is written when the person has no
    part in the region yet and the accept page asked who they are.
    """
    invitation = (
        Invitation.objects.select_for_update(of=("self",))
        .select_related("region", "institution", "invited_by")
        .get(pk=invitation.pk)
    )
    if not invitation.is_open():
        raise Refused(GONE)
    if not is_for(invitation, user):
        raise Refused(NOT_YOURS)
    region = invitation.region
    if profile is None:
        member, _ = Member.objects.get_or_create(region=region, user=user)
    else:
        member = founding.ensure_member(region, user, profile)
    if invitation.kind == INSTITUTION_ADMIN:
        institutions.add_admin(invitation.institution, user, by=invitation.invited_by)
        got = f"now acts for {invitation.institution.name}"
    else:
        _seat(invitation, member)
        got = f"accepted the seat on the board of {region.name}: {invitation.seat_title}"
    invitation.accepted_at, invitation.accepted_by = timezone.now(), user
    invitation.save(update_fields=["accepted_at", "accepted_by"])
    tell(
        [invitation.invited_by],
        f"{institutions.person_name(user)} {got}.",
        PendingToast.Level.SUCCESS,
        by=user,
    )
    return invitation


def may_take_back(invitation: Invitation, user, standing) -> bool:
    """Who takes an open invitation back: the person who sent it, a manager of the region,
    and for an invitation to an institution one of its admins."""
    if invitation.invited_by_id == user.pk or standing.manager:
        return True
    return invitation.kind == INSTITUTION_ADMIN and institutions.acts_for(
        invitation.institution, user
    )


@transaction.atomic
def take_back(invitation: Invitation) -> bool:
    """Close an open invitation so its link stops working; False when it was not open. It
    still counts towards the day's limit of the person who sent it."""
    current = Invitation.objects.select_for_update().get(pk=invitation.pk)
    if not current.is_open():
        return False
    current.taken_back_at = timezone.now()
    current.save(update_fields=["taken_back_at"])
    return True
