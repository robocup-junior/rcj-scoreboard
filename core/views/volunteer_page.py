"""What the volunteer page shows besides the application form (``core.views.volunteer_form``): the
bed request of an accepted volunteer, and which sections start open."""

from django.utils.translation import ngettext

from core.forms.accommodation import VolunteerAccommodationForm, night_days
from core.forms.consent import BOX_FIELDS, NOTICE_FIELD
from core.forms.join import BED_FIELDS, REGISTRATION_FIELDS
from core.forms.referee_card import CARD_FIELDS
from core.forms.travel import TRAVEL_TIMES, times_initial
from core.people.accommodation import (
    State,
    has_proof,
    may_ask,
    night_words,
    prefilled_nights,
    request_of,
)
from core.people.approval_models import ApplicationDecision
from core.people.availability import day_picks
from core.people.checklist import TODO
from core.people.models import Person
from core.views.accommodation import OWN_PILLS
from documents.review_offers import offer_counts

#: The section of the page where a checklist step is done.
STEP_SECTIONS = {"tshirt": "tshirt", "accommodation": "accommodation", "privacy": "your-data"}
#: The section of each field of the application form; the days' fields are in "availability".
FIELD_SECTIONS = {
    "tshirt_size": "tshirt",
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
    "wish_roles": "roles",
    **dict.fromkeys(CARD_FIELDS, "referee-card"),
    **dict.fromkeys(BED_FIELDS, "accommodation"),
    **dict.fromkeys(REGISTRATION_FIELDS, "registration"),
    "application_note": "anything-else",
    **dict.fromkeys((NOTICE_FIELD, *BOX_FIELDS), "your-data"),
}


def bed_context(tournament, person, form=None) -> dict | None:
    """The accommodation section of an accepted volunteer: their request, its state and the form
    to change it (``form``: the one they just sent, with its errors). None for anyone else."""
    if not may_ask(person):
        return None
    bed = request_of(person)
    if form is None:
        initial = {
            "need_bed": bed is not None,
            "nights": prefilled_nights(person),
            "bed_token": VolunteerAccommodationForm.token_of(person, bed),
            **times_initial(person),
        }
        if bed is not None:
            initial.update(
                nights=bed.nights,
                note=bed.note,
                proof_link=bed.proof_link,
                proof_note=bed.proof_note,
            )
        form = VolunteerAccommodationForm(tournament=tournament, request=bed, initial=initial)
    pill = OWN_PILLS[bed.state] if bed else None
    return {
        "bed": bed,
        "form": form,
        "days": night_days(form["nights"]),
        "files": list(bed.files.all()) if bed else [],
        "proof": bool(bed) and has_proof(bed),
        "pill": pill,
        "confirmed": night_words(bed.confirmed_nights, long=True)
        if bed and bed.state == State.CONFIRMED and bed.confirmed_nights != bed.nights
        else "",
        "asked": night_words(bed.nights, long=True) if bed else "",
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
        "tshirt": person.get_tshirt_size_display(),
        "about": person.full_name,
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
            "staying_with_team": "accommodation" if form.asks_bed else "availability",
            **dict.fromkeys(TRAVEL_TIMES, "accommodation" if form.offers_beds else "travel-times"),
        }
        opened |= {sections.get(name, "availability") for name in form.errors}
    return opened
