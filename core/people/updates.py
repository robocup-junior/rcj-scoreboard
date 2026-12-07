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
"""

import json
from dataclasses import dataclass, field

from django.utils import timezone

from core.affiliation import regions_text
from core.people.models import Person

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
        labels = {KEEP: "Keep current", TAKE: "Use this"}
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
    return [UpdateRow("wishes", "Their wishes", "", "", ())]


def settle_application(person, *, by) -> None:
    """The person's page was saved: the wishes are the ones a decider has now seen, and the mark
    for a decider is cleared (the save counts as the decision). A person with no copy yet gets
    one."""
    if person.status != Person.Status.APPROVED:
        return
    seen = dict(person.application_decided or {})
    if seen:
        seen["wishes"] = snapshot(person)["wishes"]
        person.application_decided = seen
        person.save(update_fields=["application_decided"])
    else:
        keep_application(person)
    if person.wishes_changed_at is not None:
        person.wishes_changed_at = None
        person.decided_at = timezone.now()
        person.decided_by = by
        person.save(update_fields=["wishes_changed_at", "decided_at", "decided_by"])


def read_note(person) -> None:
    """*Mark as read*: the note as it is now is the one a reader has seen."""
    seen = dict(person.application_decided or {})
    seen["note"] = person.application_note or ""
    person.application_decided = seen
    person.save(update_fields=["application_decided"])


# -- the rows of the referee part -------------------------------------------------------------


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
    from core.people.referee_answers import _leagues, answer_names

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
                return ", ".join(names_of[pk] for pk in sorted(ids) if pk in names_of) or "none"

            return f"Can: {join(can_ids)}. Wants: {join(want_ids)}"

        rows.append(
            UpdateRow(
                "leagues",
                "Leagues",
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
    if orgs != seen_orgs and orgs != list(referee.organizations or []):
        rows.append(
            UpdateRow(
                "organizations",
                "Organizations",
                "; ".join(referee.organizations or []) or "none",
                "; ".join(orgs) or "none",
                (TAKE, KEEP),
                fill=[{"name": "referee-organizations", "value": "; ".join(orgs)}],
            )
        )
    regions, seen_regions = answers.get("regions") or [], seen.get("regions") or []
    if regions != seen_regions and regions != list(referee.regions or []):
        rows.append(
            UpdateRow(
                "regions",
                "Regions",
                regions_text(referee.regions) or "none",
                regions_text(regions) or "none",
                (TAKE, KEEP),
                fill=[
                    {"name": "referee-home_region", "value": regions[0] if regions else ""},
                    {"name": "referee-other_regions", "values": list(regions[1:])},
                ],
            )
        )
    held = set(referee.conflicts.values_list("team_id", flat=True))
    asked = list(answers.get("conflict_teams") or [])
    adds = [pk for pk in asked if pk not in held]
    if set(asked) != set(seen.get("conflict_teams") or []) and adds:
        rows.append(
            UpdateRow(
                "conflict_teams",
                "Conflicts with teams",
                _team_names(sorted(held), teams) or "none",
                f"adds {_team_names(adds, teams)}",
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
        rows.append(UpdateRow("conflict_note", "Other conflicts", "", note, (KEEP,)))
    return rows


def _matches_text(referee, team_ids) -> str:
    """The matches still to play where the referee is assigned against a team their answers
    name that the record does not hold: nothing is unassigned for them, the committee decides."""
    from soccer.referees.assignments import scheduled_assignments_against

    matches = scheduled_assignments_against(referee, set(team_ids))
    if not matches:
        return ""
    return (
        f"{referee.person.first_name} referees {', '.join(str(match) for match in matches)} "
        "against them."
    )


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
