"""What an application changed since it was last seen, row by row on the person's page.

Only the role-specific parts of an application wait for a decision; a volunteer's personal
details and days are saved at once and need none (``core.people.applications.record_application``).
Three parts can be *updated*, and the person is marked while any is:

* **Wishes** (``Person.application_decided["wishes"]``, taken when any decider decides and, for
  someone approved without a decision, when they first send a change): each new wish is marked
  in their list, with one line on how to give the role (under Roles). Saving the person's page
  clears it.
* **The volunteer's note** (``application_decided["note"]``): the page shows the new note with
  *Mark as read* (:func:`read_note`).
* **The referee answers** (``Person.referee_answers_decided``, taken when an organizer or the
  Soccer committee decides): a row per field that differs from that copy **and** from the record,
  "record -> their application", with *Use this* (fills the Referee card in the browser) and
  *Keep current*. Saving the page as an organizer or the Soccer committee advances the copy.

Besides that, whoever reads an application sees when the volunteer last sent it again and which
parts changed (:data:`PARTS`, :func:`record_change`, :func:`change_line`), waiting or accepted.
"""

import json
from dataclasses import dataclass, field

from django.utils import timezone
from django.utils.crypto import salted_hmac
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, pgettext, pgettext_lazy

from core.affiliation import regions_text
from core.people.models import REFEREE_WISH, Person

#: The parts of an application a volunteer can change, as staff read them.
PARTS = {
    "days": gettext_lazy("Days"),
    "tshirt": gettext_lazy("T-shirt size"),
    "about": gettext_lazy("About them"),
    "wishes": gettext_lazy("Wishes"),
    "referee": gettext_lazy("Referee answers"),
    "reviews": gettext_lazy("Document reviews"),
    "bed": gettext_lazy("Bed request"),
    "travel": gettext_lazy("Arrival and departure"),
    "registration": gettext_lazy("Registration and visa"),
    "note": pgettext_lazy("volunteer application", "Note"),
}

#: The buttons a row offers, and the field *Use this* fills in the browser.
KEEP, TAKE = "keep", "take"


@dataclass
class UpdateRow:
    """One updated field: ``key`` names it (``wishes``, ``leagues``, ``organizations``,
    ``regions``, ``conflict_teams``, ``conflict_note``), ``was`` and ``now`` say the two values,
    ``actions`` the buttons. ``fill`` lists the inputs *Use this* sets: ``{"name": ..., "value":
    ...}`` or ``{"name": ..., "values": [...]}``."""

    key: str
    label: str
    was: str
    now: str
    actions: tuple[str, ...]
    fill: list = field(default_factory=list)
    extra: str = ""

    @property
    def dom_id(self) -> str:
        return "upd-" + self.key.replace("_", "-")

    @property
    def fill_json(self) -> str:
        return json.dumps(self.fill)

    @property
    def buttons(self) -> list[tuple[str, str]]:
        """``(choice, label)`` of the buttons the row offers."""
        labels = {KEEP: _("Keep current"), TAKE: _("Use this")}
        return [(choice, labels[choice]) for choice in self.actions]


def snapshot(person) -> dict:
    """The part of the application that waits for a decider, as stored on
    ``Person.application_decided`` (JSON-safe, so a comparison needs no conversion)."""
    return {
        "wishes": [dict(wish) for wish in person.preferred_roles or []],
        "note": person.application_note or "",
    }


def keep_application(person) -> None:
    """A decider has seen the application as it is now: what differs later is "updated"."""
    person.application_decided = snapshot(person)
    person.save(update_fields=["application_decided"])


def _seen(person) -> dict:
    """The copy to compare with: empty for someone with none yet or who is not approved (an
    applicant has nothing to compare with)."""
    return (person.application_decided or {}) if person.status == Person.Status.APPROVED else {}


def note_unread(person) -> bool:
    """The volunteer's note differs from the one a reader last marked as read."""
    seen = _seen(person)
    return bool(seen) and (seen.get("note") or "") != (person.application_note or "")


def application_rows(person) -> list[UpdateRow]:
    """The wishes row, when their wishes differ from the copy. It carries no values: the page
    marks each new wish in their list and says once how to give the role."""
    seen = _seen(person)
    if not seen or snapshot(person)["wishes"] == seen.get("wishes", []):
        return []
    return [UpdateRow("wishes", _("Their wishes"), "", "", ())]


def _digest(person, part: str, value) -> str:
    """Keyed with the secret key and the person, so the token on the page tells a viewer who may
    not read the part nothing about it (no offline guess of the referee answers from it)."""
    message = json.dumps([person.pk, part, value], sort_keys=True)
    token = salted_hmac("core.people.updates.shown_state", message, algorithm="sha256")
    return token.hexdigest()[:16]


def shown_state(person) -> dict[str, str]:
    """What a reader is about to see of the application, as one short token per part (the
    person's page posts them back): the wishes, the referee answers and the note. A save or Mark
    as read moves a stored copy only for a part whose token still matches, so a re-send that
    arrived while the page was open is never written over."""
    return {
        "wishes": _digest(person, "wishes", person.preferred_roles or []),
        "answers": _digest(person, "answers", person.referee_answers or {}),
        "note": _digest(person, "note", person.application_note or ""),
    }


def application_parts(person) -> dict:
    """What ``person``'s application says now, part by part, to compare before and after a
    change."""
    from core.forms.qualification_fields import initial_values
    from core.people.accommodation import request_of
    from core.people.availability import day_picks
    from core.people.referee_answers import normalized_answers
    from documents.review_offers import offer_counts

    bed = request_of(person)
    return {
        "days": (
            day_picks(person),
            person.availability_note,
            person.travelling_with_team,
            person.team_name,
        ),
        "tshirt": person.tshirt_size,
        "about": (
            person.first_name,
            person.last_name,
            person.gender,
            person.region,
            person.age,
            person.english_proficiency,
            person.languages,
            person.past_tournaments,
            person.dietary,
            person.dietary_note,
            person.other_limitations,
            initial_values(person),
        ),
        "wishes": [_wish_key(wish) for wish in person.preferred_roles or []],
        "referee": normalized_answers(person.referee_answers),
        "reviews": offer_counts(person),
        "bed": (person.staying_with_team, (bed.nights, bed.note) if bed else None),
        "travel": (
            person.arrival_at,
            person.arrival_unknown,
            person.departure_at,
            person.departure_unknown,
        ),
        "registration": (
            person.registration_support,
            person.symposium_attending,
            person.visa_letter,
        ),
        "note": person.application_note,
    }


def record_change(person, before: dict) -> list[str]:
    """Note on ``person`` which parts differ from ``before`` (:func:`application_parts`) and when;
    nothing when none does. Returns the keys."""
    after = application_parts(Person.objects.get(pk=person.pk))
    changed = [key for key in PARTS if after[key] != before[key]]
    if changed:
        person.application_changed_at = timezone.now()
        person.application_changed_parts = changed
        person.save(update_fields=["application_changed_at", "application_changed_parts"])
    return changed


def change_line(person, *, referee_reader: bool) -> str:
    """The parts of the last change, for staff: "Days, T-shirt size". The referee answers are
    named only to those who may read them."""
    return ", ".join(
        str(PARTS[key])
        for key in person.application_changed_parts
        if key in PARTS and (referee_reader or key != "referee")
    )


def _wish_key(wish) -> tuple:
    return (wish["role_name"], wish.get("league"))


def settle_application(person, *, by, shown, referee_reader) -> None:
    """The person's page was saved: the wishes are the ones a decider has now seen, and the mark
    for a decider is cleared (the save counts as the decision), each only for what ``shown``
    (:func:`shown_state` as the page posted it) still matches. A new Referee wish stays new for
    a saver who does not read the referee side (``referee_reader`` False: another sport's
    committee), and keeps the person marked. A person who applied and has no copy yet gets one."""
    if person.status != Person.Status.APPROVED:
        return
    current = shown_state(person)
    wishes_seen = shown.get("wishes") == current["wishes"]
    answers_seen = shown.get("answers") == current["answers"]
    seen = dict(person.application_decided or {})
    held_back = False
    if wishes_seen and (seen or person.applied_at is not None):
        wishes = snapshot(person)["wishes"]
        if not referee_reader:
            old = {_wish_key(wish) for wish in seen.get("wishes", [])}
            new_referee = [
                wish
                for wish in wishes
                if wish["role_name"] == REFEREE_WISH and _wish_key(wish) not in old
            ]
            held_back = bool(new_referee)
            wishes = [wish for wish in wishes if wish not in new_referee]
        person.application_decided = {**(seen or snapshot(person)), "wishes": wishes}
        person.save(update_fields=["application_decided"])
    if not referee_reader and not _has_referee_record(person):
        # Their answers have no row to wait in: the mark is what tells the Soccer committee.
        from core.people.referee_answers import normalized_answers

        held_back = held_back or normalized_answers(person.referee_answers) != normalized_answers(
            person.referee_answers_decided
        )
    if wishes_seen and answers_seen and not held_back and person.wishes_changed_at is not None:
        person.wishes_changed_at = None
        person.decided_at = timezone.now()
        person.decided_by = by
        person.save(update_fields=["wishes_changed_at", "decided_at", "decided_by"])


def _has_referee_record(person) -> bool:
    from soccer.models import Referee

    return Referee.objects.filter(person=person).exists()


def read_note(person, shown) -> bool:
    """*Mark as read*: the note the page showed (its token in ``shown``) is the one a reader has
    seen. False, and nothing changes, when the note was sent again since."""
    if shown.get("note") != shown_state(person)["note"]:
        return False
    seen = dict(person.application_decided or {})
    seen["note"] = person.application_note or ""
    person.application_decided = seen
    person.save(update_fields=["application_decided"])
    return True


# -- the rows of the referee part -------------------------------------------------------------


def _none() -> str:
    """What an empty list reads as."""
    return pgettext("nothing in a list", "none")


def _team_names(ids, teams) -> str:
    """``Name (LEAGUE)`` of each team id; ``teams`` is a cache that grows with the teams asked."""
    from core.models import Team

    missing = [pk for pk in ids if pk not in teams]
    if missing:
        teams.update(
            {t.pk: t for t in Team.objects.filter(pk__in=missing).select_related("league")}
        )
    return ", ".join(f"{teams[pk].name} ({teams[pk].league.abbrev})" for pk in ids if pk in teams)


def referee_rows(referee, names=None) -> list[UpdateRow]:
    """The updated fields of the referee's answers: those that differ from the copy the Soccer
    committee or an organizer last decided on **and** from the record. ``names``:
    ``core.people.referee_answers.answer_names``."""
    from core.people.referee_answers import _leagues, answer_names, normalized_answers

    person = referee.person
    answers = person.referee_answers or {}
    if not answers:
        return []
    seen = person.referee_answers_decided or {}
    teams = (names or answer_names([person]))[1]
    can, want = _leagues(answers)
    seen_can, seen_want = _leagues(seen)
    rec = {row.league_id: row.wants for row in referee.league_eligibilities.all()}
    rec_can, rec_want = set(rec), {pk for pk, wants in rec.items() if wants}
    rows = []

    if (set(can), set(want)) != (set(seen_can), set(seen_want)) and (set(can), set(want)) != (
        rec_can,
        rec_want,
    ):
        from core.models import League

        names_of = dict(League.objects.filter(pk__in={*can, *want, *rec}).values_list("pk", "name"))

        def leagues_text(can_ids, want_ids):
            def join(ids):
                return ", ".join(names_of[pk] for pk in sorted(ids) if pk in names_of) or _none()

            return _("Can: %(can)s. Wants: %(wants)s") % {
                "can": join(can_ids),
                "wants": join(want_ids),
            }

        rows.append(
            UpdateRow(
                "leagues",
                _("Leagues"),
                leagues_text(rec_can, rec_want),
                leagues_text(can, want),
                (TAKE, KEEP),
                fill=[
                    {"name": "referee-leagues", "values": [str(pk) for pk in can]},
                    {"name": "referee-wanted_leagues", "values": [str(pk) for pk in want]},
                ],
            )
        )
    orgs, seen_orgs = answers.get("organizations") or [], seen.get("organizations") or []
    if set(orgs) != set(seen_orgs) and set(orgs) != set(referee.organizations or []):
        rows.append(
            UpdateRow(
                "organizations",
                _("Organizations"),
                "; ".join(referee.organizations or []) or _none(),
                "; ".join(orgs) or _none(),
                (TAKE, KEEP),
                fill=[{"name": "referee-organizations", "value": "; ".join(orgs)}],
            )
        )
    regions = answers.get("regions") or []
    norm = normalized_answers({"regions": regions})["regions"]
    if (
        norm != normalized_answers(seen).get("regions", [])
        and norm != normalized_answers({"regions": list(referee.regions or [])})["regions"]
    ):
        rows.append(
            UpdateRow(
                "regions",
                _("Regions"),
                regions_text(referee.regions) or _none(),
                regions_text(regions) or _none(),
                (TAKE, KEEP),
                fill=[
                    {"name": "referee-home_region", "value": regions[0] if regions else ""},
                    {"name": "referee-other_regions", "values": list(regions[1:])},
                ],
            )
        )
    held = {conflict.team_id for conflict in referee.conflicts.all()}  # the prefetched rows
    asked = list(answers.get("conflict_teams") or [])
    adds = [pk for pk in asked if pk not in held]
    if set(asked) != set(seen.get("conflict_teams") or []) and adds:
        rows.append(
            UpdateRow(
                "conflict_teams",
                _("Conflicts with teams"),
                _team_names(sorted(held), teams) or _none(),
                _("adds %(teams)s") % {"teams": _team_names(adds, teams)},
                (TAKE, KEEP),
                fill=[
                    {
                        "name": "referee-conflict_teams",
                        "values": [str(pk) for pk in sorted({*held, *adds})],
                    }
                ],
                extra=_matches_text(referee, adds),
            )
        )
    note = (answers.get("conflict_note") or "").strip()
    if note and note != (seen.get("conflict_note") or "").strip():
        rows.append(UpdateRow("conflict_note", _("Other conflicts"), "", note, (KEEP,)))
    return rows


def _matches_text(referee, team_ids) -> str:
    """The matches still to play where the referee is assigned against a team their answers
    name that the record does not hold: nothing is unassigned for them, the committee decides."""
    from soccer.referees.assignments import scheduled_assignments_against

    matches = scheduled_assignments_against(referee, set(team_ids))
    if not matches:
        return ""
    return _("%(name)s referees %(matches)s against them.") % {
        "name": referee.person.first_name,
        "matches": ", ".join(str(match) for match in matches),
    }


# -- who sees an update ---------------------------------------------------------------------


def referee_updated_ids(staff, people) -> set[int]:
    """The ids among ``people`` whose referee answers have an open row, for whoever may read
    them (organizers and the Soccer committee), else none."""
    from core.people.referee_answers import answer_names, may_see_answers
    from soccer.models import Referee

    if not may_see_answers(staff):
        return set()
    people = [person for person in people if person.referee_answers]
    if not people:
        return set()
    names = answer_names(people)
    referees = Referee.objects.filter(person__in=people).select_related("person")
    referees = referees.prefetch_related("league_eligibilities", "conflicts")
    return {referee.person_id for referee in referees if referee_rows(referee, names)}
