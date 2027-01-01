"""What of the regions goes to the audit log (``core.activity.audit``), and what never does.

Everything is logged except secret ballots. Each entry is a site entry that names its region
(``region_id``) and, where it concerns one, its institution (``institution_id``), so that the
log pages (``regional.log``) list a region's or an institution's entries. ``about`` holds the
names an entry needs to read as a sentence after its rows are renamed or gone.

Never logged, in any form:

* ``Ballot``: a secret ballot. An entry would carry the time and, through the request, the
  account that sent it.
* ``KeyCopy``: a voter's locked key. The browser writes and deletes it around voting, so the
  time of an entry could point from a ballot to its voter.

``RollEntry`` is logged, without the key itself. The roll is public and append-only, each row
already says for whom and when it was entered, and taking a ballot changes no row of the roll
(``regional.ballot.service.cast`` writes the ballot and nothing else): no entry is written
when a ballot is cast, so none stands beside one.

Masked (the log says that the value was set, changed or cleared, never what it was): the
address an invitation went to, what a person wrote when asking to act for an institution,
and a profile's contact line, which is public only where its person says so. Left out
altogether: the hash of an invitation's token and the keys on the roll.
"""

from django.core.exceptions import ObjectDoesNotExist

from core.activity.audit import audit_register_site
from regional.models.bylaws import BylawsVersion
from regional.models.election import Election, Endorsement, OpenVote, Option, RollEntry, Voter
from regional.models.institution import Institution, InstitutionAdmin, StandInTeam
from regional.models.invitation import Invitation
from regional.models.people import Member, Profile, Seat
from regional.models.region import Region

_MASK = "core.activity.audit.redact_for_audit"


def _owned(read):
    """``read`` as an ``extra_data``: a row whose parents are gone (the end of a cascade)
    says nothing, and its entry then belongs to no region's page."""

    def extra(obj) -> dict:
        try:
            found = read(obj)
        except ObjectDoesNotExist:
            return {}
        return {key: value for key, value in found.items() if value not in (None, {})}

    return extra


def _election(election, **about) -> dict:
    return {"region_id": election.region_id, "about": {"election": election.title, **about}}


def _of_institution(institution, **about) -> dict:
    return {
        "region_id": institution.region_id,
        "institution_id": institution.pk,
        "about": {"institution": institution.name, **about},
    }


def _invitation(invitation) -> dict:
    if invitation.institution_id:
        return _of_institution(invitation.institution)
    return {"region_id": invitation.region_id, "about": {"seat": invitation.seat_title}}


def register() -> None:
    audit_register_site(Profile, mask_fields=["contact"], mask_callable=_MASK)
    audit_register_site(Region, extra_data=_owned(lambda region: {"region_id": region.pk}))
    audit_register_site(
        Member,
        extra_data=_owned(
            lambda member: {"region_id": member.region_id, "about": {"user_id": member.user_id}}
        ),
    )
    audit_register_site(
        Seat,
        extra_data=_owned(
            lambda seat: {
                "region_id": seat.region_id,
                "about": {"user_id": seat.member.user_id, "title": seat.title},
            }
        ),
    )
    audit_register_site(
        Institution,
        extra_data=_owned(
            lambda institution: {
                "region_id": institution.region_id,
                "institution_id": institution.pk,
            }
        ),
    )
    audit_register_site(
        InstitutionAdmin,
        extra_data=_owned(lambda row: _of_institution(row.institution, user_id=row.user_id)),
        mask_fields=["message"],
        mask_callable=_MASK,
    )
    audit_register_site(
        StandInTeam, extra_data=_owned(lambda team: _of_institution(team.institution))
    )
    audit_register_site(
        Invitation,
        extra_data=_owned(_invitation),
        exclude_fields=["token_hash"],
        mask_fields=["email"],
        mask_callable=_MASK,
    )
    audit_register_site(
        BylawsVersion,
        extra_data=_owned(
            lambda version: {"region_id": version.region_id, "about": {"number": version.number}}
        ),
    )
    audit_register_site(
        Election, extra_data=_owned(lambda election: {"region_id": election.region_id})
    )
    audit_register_site(
        Option,
        extra_data=_owned(
            lambda option: _election(
                option.election, user_id=option.member.user_id if option.member_id else None
            )
        ),
    )
    audit_register_site(
        Endorsement,
        extra_data=_owned(lambda row: _election(row.option.election, candidate=row.option.label)),
    )
    audit_register_site(Voter, extra_data=_owned(lambda voter: _election(voter.election)))
    audit_register_site(
        RollEntry,
        extra_data=_owned(lambda entry: _election(entry.election, name=entry.voter_name)),
        exclude_fields=["public_key"],
    )
    audit_register_site(
        OpenVote,
        extra_data=_owned(
            lambda vote: _election(
                vote.election,
                voter=vote.voter.name,
                option=vote.option.label,
                team=bool(vote.voter.team_id),
            )
        ),
    )
