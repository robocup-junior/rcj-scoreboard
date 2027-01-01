"""The log of a region and the log of an institution: who may read each, and what they read.

Both pages read the scoreboard's one audit log (``core.activity.audit``); the regions keep no
log of their own. What is written there, masked there and never written there is
``regional.models.audit``. Each entry names its region and, where it has one, its institution;
``regional.log.sentences`` turns an entry into a line.

Who reads what:

* A region's log: its founders, its board members and site admins. Nobody else; a 404.
  They read names, never e-mail addresses, which only a site admin reads. The address an
  invitation went to is read by who could see the invitation itself: a site admin, and for an
  invitation to the board the region's founders and chairs. A signed letter of intent is a
  line without the letter; the letter is in the institution's log.
* An institution's log: its admins and site admins read everything, the letters as signed
  included. The region's founders and board members read it too, and see of a letter only
  that it was signed, when and by whom, and no invited address. Nobody else; a 404.

What a person wrote when asking to act for an institution and a profile's contact line are
masked in the log itself, so no page shows them to anybody.
"""

import datetime
from dataclasses import dataclass

from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType
from django.http import Http404

from core.activity.audit import audit_context, site_entries
from core.models import User
from regional import access, institutions
from regional.log import sentences
from regional.log.sentences import Letter, Line
from regional.models import Institution, Invitation, Region

__all__ = [
    "LIMIT",
    "Letter",
    "Line",
    "Log",
    "acting",
    "institution_log",
    "letter_replaced",
    "may_read_institution_log",
    "may_read_region_log",
    "region_log",
]

#: The newest entries a log page reads.
LIMIT = 500


def acting(user):
    """Attribute every entry written inside the block to ``user``. A request does this by
    itself; it is for what runs outside one (the demo data, a command)."""
    return audit_context(actor=user)


@dataclass(frozen=True)
class Log:
    lines: list[Line]
    #: Older entries than the page's ``LIMIT`` exist and are not in ``lines``.
    truncated: bool = False


def may_read_region_log(standing: access.Standing) -> bool:
    """Founders, board members and site admins."""
    return standing.insider


def may_read_institution_log(institution: Institution, user, standing: access.Standing) -> bool:
    """The institution's admins, and who reads the log of its region."""
    return standing.insider or institutions.acts_for(institution, user)


def _entries(**owner) -> tuple[list[LogEntry], bool]:
    types = ContentType.objects.get_for_models(*sentences.MODELS).values()
    found = list(
        site_entries()
        .filter(
            content_type__in=types,
            **{f"additional_data__{key}": value for key, value in owner.items()},
        )
        .select_related("content_type")[: LIMIT + 1]
    )
    return found[:LIMIT], len(found) > LIMIT


def _log(region: Region, reader: sentences.Reader, **owner) -> Log:
    entries, truncated = _entries(**owner)
    user_ids, invitation_ids = set(), set()
    for entry in entries:
        user_ids.add(entry.actor_id)
        data = entry.additional_data if isinstance(entry.additional_data, dict) else {}
        about = data.get("about")
        if isinstance(about, dict):
            user_ids.add(about.get("user_id"))
        if entry.content_type.model_class() is Invitation:
            invitation_ids.add(entry.object_pk)
    reader.users = User.objects.in_bulk([pk for pk in user_ids if isinstance(pk, int)])
    if reader.invited and invitation_ids:
        reader.invitations = Invitation.objects.filter(
            region=region, kind__in=reader.invited
        ).in_bulk([int(pk) for pk in invitation_ids if pk.isdigit()])
    lines = [found for entry in entries if (found := sentences.line(entry, reader))]
    return Log(lines=lines, truncated=truncated)


def region_log(region: Region, user, standing: access.Standing | None = None) -> Log:
    """The lines of the region's log that ``user`` may read, newest first; a 404 for somebody
    who may not read the log. ``standing`` is the user's in the region, when the caller has
    it."""
    standing = standing or access.standing(region, user)
    if not may_read_region_log(standing):
        raise Http404
    invited = set()
    if standing.admin:
        invited = set(Invitation.Kind.values)
    elif standing.manager:
        invited = {Invitation.Kind.BOARD_SEAT}
    reader = sentences.Reader(
        emails=standing.admin, invited=frozenset(invited), letters=False, name_institutions=True
    )
    return _log(region, reader, region_id=region.pk)


def institution_log(institution: Institution, user, standing: access.Standing | None = None) -> Log:
    """The lines of the institution's log that ``user`` may read, newest first; a 404 for
    somebody who may not read the log."""
    region = institution.region
    standing = standing or access.standing(region, user)
    if not may_read_institution_log(institution, user, standing):
        raise Http404
    full = standing.admin or institutions.acts_for(institution, user)
    reader = sentences.Reader(
        emails=standing.admin,
        invited=frozenset({Invitation.Kind.INSTITUTION_ADMIN}) if full else frozenset(),
        letters=full,
        name_institutions=False,
    )
    return _log(region, reader, institution_id=institution.pk)


def letter_replaced(institution: Institution) -> datetime.datetime | None:
    """When the letter was signed that the letter in force replaced; None when the letter in
    force is the first, or when the log does not know of an earlier one. For the sentence
    "This letter replaced the one signed on ..." of the institution's page."""
    if not institution.letter_signed_at:
        return None
    signings = site_entries().filter(
        content_type=ContentType.objects.get_for_model(Institution),
        object_pk=str(institution.pk),
        action=LogEntry.Action.UPDATE,
        changes__has_key="letter_signed_at",
    )
    newest = signings.first()
    pair = newest.changes_dict.get("letter_signed_at") if newest else None
    if not pair or pair[0] in (sentences.NONE, ""):
        return None
    try:
        # auditlog writes a time without its zone, in UTC.
        return datetime.datetime.fromisoformat(pair[0]).replace(tzinfo=datetime.UTC)
    except ValueError:
        return None
