"""Archiving a tournament blanks the personal details of its volunteers who did not tick "Retain
my data" (#692). Those who ticked it keep everything.

What goes: the contact address and the id of the system a CSV came from, gender, age, country,
English level, languages, T-shirt size, the notes, preferences, application note and retraction
reason, the wishes and referee answers (and the copies a decider last saw), the past tournaments
they worked at, when they can help and their custom qualifications. What stays: the name, the
sign-in account, the status and roles they had, the referee record and the matches it is on,
the decisions and comments on the application, and the two answers themselves. So the
tournament's records (who refereed which match, who did which job) stay as they were.

Called by ``core.teams.contact_retention.archive_tournament`` and the Django admin, under the
tournament row lock in the archiving transaction. The writes are normal saves inside an
``archive_purge`` audit context, so the activity log says who blanked what. Unarchiving does
not bring anything back.
"""

from django.db.models import Q

from core.activity.audit import audit_context
from core.people.models import Person, PersonAvailability
from core.people.qualifications import PersonQualification

#: The blanked fields and their blank values (callables: a fresh empty list or dict each time).
BLANK = {
    "external_id": "",
    "email": "",
    "gender": "",
    "age": None,
    "country": "",
    "english_proficiency": "",
    "notes": "",
    "preferences": "",
    "languages": "",
    "tshirt_size": "",
    "application_note": "",
    "retraction_reason": "",
    "preferred_roles": list,
    "referee_answers": dict,
    "referee_answers_decided": dict,
    "application_decided": dict,
}


def people_to_blank(tournament):
    """The people an archive of ``tournament`` would blank: no "Retain my data", and something
    left to blank."""
    has_details = (
        Q(age__isnull=False)
        | Q(experience__isnull=False)
        | Q(availability__isnull=False)
        | Q(qualification_values__isnull=False)
        | ~Q(preferred_roles=[])
        | ~Q(referee_answers={})
        | ~Q(referee_answers_decided={})
        | ~Q(application_decided={})
    )
    for name, blank in BLANK.items():
        if blank == "":
            has_details |= ~Q(**{name: ""})
    return (
        Person.objects.filter(has_details, tournament=tournament, retain_data_at__isnull=True)
        .distinct()
        .order_by("pk")
    )


def blank_unretained_people(tournament, actor=None) -> int:
    """Blank the personal details of everyone in ``tournament`` who did not tick "Retain my
    data". The caller holds the tournament row lock in its transaction. Returns how many."""
    people = list(people_to_blank(tournament))
    with audit_context(actor=actor, additional_data={"operation": "archive_purge"}):
        for person in people:
            for name, blank in BLANK.items():
                setattr(person, name, blank() if callable(blank) else blank)
            person.save(update_fields=list(BLANK))
            person.experience.clear()
        PersonAvailability.objects.filter(person__in=people).delete()
        PersonQualification.objects.filter(person__in=people).delete()
    return len(people)
