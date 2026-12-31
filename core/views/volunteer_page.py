"""What the volunteer page shows besides the application form (``core.views.volunteer_form``): the
accommodation of an accepted volunteer, and which sections start open."""

from django.utils.translation import ngettext

from core.forms.consent import BOX_FIELDS, NOTICE_FIELD
from core.forms.join import SUPPORT_FIELDS
from core.forms.referee_card import CARD_FIELDS
from core.forms.travel import TRAVEL_TIMES
from core.people.accommodation import UNANSWERED, night_words, request_of
from core.people.approval_models import ApplicationDecision
from core.people.availability import day_picks
from core.people.checklist import TODO
from core.people.models import Person
from core.people.wish_groups import preferred_leagues
from core.views.accommodation import OWN_PILLS
from documents.review_offers import offer_counts

#: The section of the page where a checklist step is done.
STEP_SECTIONS = {"tshirt": "about-you", "privacy": "your-data"}
#: The section of each field of the application form; the days' fields are in "availability".
FIELD_SECTIONS = {
    "tshirt_size": "about-you",
    **dict.fromkeys(
        (
            "first_name",
            "last_name",
            "gender",
            "region",
            "age",
            "english_proficiency",
            "languages",
            "past_tournaments",
            "dietary",
            "dietary_note",
            "other_limitations",
        ),
        "about-you",
    ),
    "preferred_groups": "league",
    "wish_roles": "roles",
    **dict.fromkeys(CARD_FIELDS, "referee-card"),
    **dict.fromkeys(SUPPORT_FIELDS, "support"),
    **dict.fromkeys(TRAVEL_TIMES, "travel-times"),
    "symposium_attending": "travel-times",
    "motivation": "motivation",
    "about": "about-you",
    "application_note": "motivation",
    **dict.fromkeys((NOTICE_FIELD, *BOX_FIELDS), "your-data"),
}


def bed_context(tournament, person) -> dict | None:
    """The accommodation card of an accepted volunteer: where their form stands. None for anyone
    else, and where no accommodation is offered."""
    if person.status != Person.Status.APPROVED or not tournament.accommodation_enabled:
        return None
    bed = request_of(person)
    return {
        "bed": bed,
        "pill": OWN_PILLS[bed.state] if bed else None,
        "due_on": bed.due_on if bed and bed.state in UNANSWERED else None,
        "asked": night_words(bed.nights, long=True) if bed else "",
        "confirmed": night_words(bed.confirmed_nights, long=True) if bed else "",
    }


def open_question(person) -> str:
    """What a decider asked ``person`` and still waits for; empty when nothing is open."""
    if person.status != Person.Status.APPLIED or not person.info_asked_at:
        return ""
    asked = person.application_decisions.filter(action=ApplicationDecision.Action.ASK)
    return asked.order_by("-pk").values_list("note", flat=True).first() or ""


def section_facts(person, wishes) -> dict[str, str]:
    """What the folded sections of the form say of what was sent, by section. ``wishes``:
    the wishes with the role names as the reader sees them, best first."""
    days = len(day_picks(person))
    return {
        "days": ngettext("%(days)s day", "%(days)s days", days) % {"days": days} if days else "",
        "about": person.full_name,
        "league": ", ".join(preferred_leagues(person)),
        "roles": ", ".join(wish["role_name"] for wish in wishes),
    }


def open_sections(rows, person, form=None) -> set[str]:
    """The sections that start open: those of a checklist step still to do, those with an error,
    and the two that only show once their role is wished, until they were answered."""
    opened = {
        STEP_SECTIONS[row["step"].key]
        for row in rows
        if row["state"] == TODO and row["step"].key in STEP_SECTIONS
    }
    if not person.referee_answers:
        opened.add("referee-card")
    if not offer_counts(person):
        opened.add("review-counts")
    if form is not None and form.errors:
        sections = {
            **FIELD_SECTIONS,
            **dict.fromkeys(form.qualification_names, "about-you"),
            **dict.fromkeys(form.review_names, "review-counts"),
        }
        opened |= {sections.get(name, "availability") for name in form.errors}
    return opened
