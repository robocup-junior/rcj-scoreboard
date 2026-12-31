"""Archiving a tournament blanks the personal details of its volunteers who did not tick "Retain
my data" (#692), when the site switch ``archive_deletes_data`` is on (``core.retention_switch``).
Those who ticked it keep everything.

What goes: the contact address and the id of the system a CSV came from, gender, age, country,
region, English level, languages, T-shirt size, dietary and special requirements, the
symposium and visa letter answers, when they arrive and leave, the team they travel with, the notes,
preferences, application note, why they volunteer, what they wrote about themselves and retraction
reason, the wishes and referee answers (and the copies a decider last saw), the past tournaments
they have been to, when they can help, their custom qualifications, the warnings and notes recorded
with their decisions, whether they asked for accommodation support, what did not match in Cvent,
the reason of a no-show, and the note, room and way of travelling of their request for a bed. What
stays: the name, the sign-in account, the status and roles
they had, the referee record and the matches it is on,
the decisions and comments on the application, the check-ins on site and the food vouchers
collected, their Cvent registration (asked for, sent, registered), the visa letter the organizers
uploaded, the nights and decision of their request for a bed, and the two answers themselves. So
the tournament's records (who refereed which match, who did which job, who was there) stay as they
were.

The proof of travel of every request for a bed is deleted, whatever "Retain my data" says.

The application drafts nobody sent are deleted, whatever their boxes say: a draft is no
application, so its "Retain my data" was never given. The same goes for the applications whose
address nobody confirmed (``core.people.unconfirmed``); no count or message mentions those, as
organizers must not learn of them.

Called through ``core.teams.contact_retention.purge_kept_data``: when archiving (the Archive page
or the Django admin) or later from "Delete kept data", under the tournament row lock. With the
switch off nothing calls the writes here. The writes are normal saves inside an
``archive_purge`` audit context, so the activity log says who blanked which field; it never
holds the values, before or after (every one is masked there). Unarchiving does not bring
anything back.

Dietary requirements are also cleared by the ``core_archive_diet`` database trigger (migration
0010), which fires when a tournament goes from not archived to archived, whoever writes it. That
write is not a save and has no audit entry; this module's ``BLANK`` entry for them is what the
activity log records. A rename of ``dietary`` or ``dietary_note`` has to update the trigger.
"""

from typing import NamedTuple

from django.db.models import Q

from core.activity.audit import audit_context
from core.people.accommodation import UNRETAINED_DETAILS, blank_details, delete_proofs
from core.people.approval_models import (
    ApplicationDecision,
    ApplicationDraft,
    UnconfirmedApplication,
)
from core.people.models import Person, PersonAvailability
from core.people.onsite_models import NoShow
from core.people.qualifications import PersonQualification
from core.people.registration_models import RegistrationCase

#: The blanked fields and their blank values (callables: a fresh empty list or dict each time).
BLANK = {
    "past_tournaments": list,
    "external_id": "",
    "email": "",
    "gender": "",
    "age": None,
    "country": "",
    "region": "",
    "english_proficiency": "",
    "notes": "",
    "preferences": "",
    "languages": "",
    "tshirt_size": "",
    "application_changed_at": None,
    "application_changed_parts": list,
    "dietary": list,
    "dietary_note": "",
    "other_limitations": "",
    "symposium_attending": False,
    "availability_note": "",
    "travelling_with_team": False,
    "team_name": "",
    "visa_letter": False,
    "staying_with_team": None,
    "arrival_at": None,
    "departure_at": None,
    "arrival_unknown": False,
    "departure_unknown": False,
    "application_note": "",
    "motivation": "",
    "about": "",
    "accommodation_support": False,
    "retraction_reason": "",
    "preferred_roles": list,
    "preferred_groups": list,
    "referee_answers": dict,
    "referee_answers_decided": dict,
    "application_decided": dict,
}


def _decisions_with_details():
    """The decisions that quote a value in their warnings ("this person has 15"), or hold a
    question, the volunteer's answer or a reason."""
    return ApplicationDecision.objects.exclude(warnings=[], note="")


def people_to_blank(tournament):
    """The people an archive of ``tournament`` would blank: no "Retain my data", and something
    left to blank."""
    has_details = (
        Q(availability__isnull=False)
        | Q(qualification_values__isnull=False)
        | Q(application_decisions__in=_decisions_with_details())
        | UNRETAINED_DETAILS
        | Q(registration__problem__gt="")
        | Q(no_show__reason__gt="")
    )
    for name, blank in BLANK.items():
        if blank is None:
            has_details |= Q(**{f"{name}__isnull": False})
        else:
            has_details |= ~Q(**{name: blank() if callable(blank) else blank})
    return (
        Person.objects.filter(has_details, tournament=tournament, retain_data_at__isnull=True)
        .distinct()
        .order_by("pk")
    )


def drafts_to_delete(tournament):
    """The application drafts an archive of ``tournament`` would delete: all of them, as
    sending an application deletes its draft."""
    return ApplicationDraft.objects.filter(tournament=tournament)


class Blanked(NamedTuple):
    """What :func:`blank_unretained_people` did: volunteers blanked, drafts deleted, proofs of
    travel deleted."""

    people: int
    drafts: int
    proofs: int


def blank_unretained_people(tournament, actor=None) -> Blanked:
    """Blank the personal details of everyone in ``tournament`` who did not tick "Retain my
    data", and delete the drafts nobody sent, the unconfirmed applications and every proof of
    travel. The caller holds the tournament row lock in its transaction."""
    people = list(people_to_blank(tournament))
    with audit_context(actor=actor, additional_data={"operation": "archive_purge"}):
        for person in people:
            for name, blank in BLANK.items():
                setattr(person, name, blank() if callable(blank) else blank)
            person.save(update_fields=list(BLANK))
        PersonAvailability.objects.filter(person__in=people).delete()
        PersonQualification.objects.filter(person__in=people).delete()
        blank_details(people)
        for case in RegistrationCase.objects.filter(person__in=people).exclude(problem=""):
            case.problem = ""
            case.save(update_fields=["problem", "updated_at"])
        for no_show in NoShow.objects.filter(person__in=people).exclude(reason=""):
            no_show.reason = ""
            no_show.save(update_fields=["reason"])
        # The warnings quote the age, the English level and the qualification values.
        for decision in _decisions_with_details().filter(person__in=people):
            decision.warnings, decision.note = [], ""
            decision.save(update_fields=["warnings", "note"])
        drafts = drafts_to_delete(tournament).delete()[1].get(ApplicationDraft._meta.label, 0)
        UnconfirmedApplication.objects.filter(tournament=tournament).delete()
        proofs = delete_proofs(tournament)
    return Blanked(people=len(people), drafts=drafts, proofs=proofs)
