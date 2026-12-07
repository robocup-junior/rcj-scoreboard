"""What an application changed since a decider last decided, field by field.

Two copies are kept on the person, one per part of the application:

* ``Person.application_decided``: wishes, details with the note, days and review numbers, taken
  when any decider decides (:func:`keep_application`) and, for someone who was approved without a
  decision (a join link that approves at once), when they first send a change;
* ``Person.referee_answers_decided``: the referee card's answers, taken when an organizer or the
  Soccer committee decides (``core.people.referee_answers.keep_decided``).

A field is *updated* when the application differs from its copy. The person's page shows one
row under each such field (:func:`application_rows`, :func:`referee_rows`) and settles it on
Save: a copy that already holds the current value is the only record of "seen".

* **Already saved** (wishes, details, days, review numbers): the application wrote the value at
  once. The row says "was -> now" and offers *Keep* and *Put back*.
* **Waiting** (the referee's leagues, organizations, regions, conflicts): the record is
  unchanged. The row says "record -> their application", shown only where the two differ, and
  offers *Use this* and *Keep current*.

Which button a row offers is ``UpdateRow.actions``; the page posts the choice as
``settle__<key>`` and :func:`settle_application` / :func:`settle_referee` write it.
"""

import datetime
import json
from dataclasses import dataclass, field

from django.utils import timezone

from core.affiliation import regions_text
from core.people.availability import day_picks
from core.people.models import Person

#: The settle choices a row offers, and the field they fill in the browser.
KEEP, BACK, TAKE = "keep", "back", "take"

SETTLE_PREFIX = "settle__"


@dataclass
class UpdateRow:
    """One updated field: ``key`` names it (``wishes``, ``detail:age``, ``day:2026-12-05``,
    ``offers``, ``leagues``, ``organizations``, ``regions``, ``conflict_teams``,
    ``conflict_note``), ``was`` and ``now`` say the two values, ``actions`` the buttons. ``fill``
    lists the inputs the page sets for the button that changes a value in the browser
    (``take`` for waiting rows, ``back`` for the editable saved ones): ``{"name": ..., "value":
    ...}`` or ``{"name": ..., "values": [...]}``."""

    key: str
    label: str
    kind: str  # "saved" or "waiting"
    was: str
    now: str
    actions: tuple[str, ...]
    fill: list = field(default_factory=list)
    extra: str = ""

    @property
    def dom_id(self) -> str:
        return "upd-" + self.key.replace(":", "-").replace("_", "-")

    @property
    def input_name(self) -> str:
        return SETTLE_PREFIX + self.key

    @property
    def fill_json(self) -> str:
        return json.dumps(self.fill)

    @property
    def buttons(self) -> list[tuple[str, str]]:
        """``(choice, label)`` of the buttons the row offers."""
        saved = self.kind == "saved"
        labels = {KEEP: "Keep" if saved else "Keep current", BACK: "Put back", TAKE: "Use this"}
        return [(choice, labels[choice]) for choice in self.actions]


def _plain(value):
    return "" if value is None else value


def snapshot(person) -> dict:
    """The non-referee part of the application as stored on ``Person.application_decided``
    (JSON-safe, so a comparison needs no conversion)."""
    from core.people.applications import DETAILS
    from documents.review_offers import offer_counts

    days = {}
    for day, pick in day_picks(person).items():
        days[day.isoformat()] = (
            None if pick is None else [pick[0].strftime("%H:%M"), pick[1].strftime("%H:%M")]
        )
    return {
        "wishes": [dict(wish) for wish in person.preferred_roles or []],
        "details": {name: _plain(getattr(person, name)) for name in DETAILS},
        "days": days,
        "offers": {str(doc): count for doc, count in sorted(offer_counts(person).items())},
    }


def keep_application(person) -> None:
    """A decider has seen the application as it is now: what differs later is "updated"."""
    person.application_decided = snapshot(person)
    person.save(update_fields=["application_decided"])


# -- the rows of the already-saved part ----------------------------------------------------


def _wishes_text(wishes) -> str:
    ranked = sorted(wishes or [], key=lambda wish: wish.get("rank", 0))
    return (
        ", ".join(
            f"{wish['role_name']}{' (' + wish['league'] + ')' if wish.get('league') else ''}"
            for wish in ranked
        )
        or "none"
    )


def _pick_text(pick) -> str:
    if pick is None:
        return "whole day"
    if pick == "off":
        return "not available"
    return f"{pick[0]}\u2013{pick[1]}"


def _offers_text(offers) -> str:
    from documents.models import Document

    if not offers:
        return "none"
    docs = Document.objects.filter(pk__in=[int(pk) for pk in offers]).select_related("league")
    names = {str(doc.pk): f"{doc.league.abbrev} {doc.name}" for doc in docs}
    return ", ".join(f"{names.get(pk, pk)}: {count}" for pk, count in offers.items())


def _detail_text(name, value) -> str:
    if value in ("", None):
        return "not given"
    choices = dict(Person._meta.get_field(name).choices or ())
    return str(choices.get(value, value))


_DETAIL_LABELS = {
    "gender": "Gender",
    "age": "Age",
    "tshirt_size": "T-shirt size",
    "languages": "Languages",
    "application_note": "Their note",
}


def application_rows(person) -> list[UpdateRow]:
    """The updated fields of the already-saved part, empty for someone with no copy yet or who
    is not approved (an applicant has nothing to compare with)."""
    from core.people.applications import DETAILS

    seen = person.application_decided or {}
    if not seen or person.status != Person.Status.APPROVED:
        return []
    now = snapshot(person)
    rows = []
    if now["wishes"] != seen.get("wishes", []):
        rows.append(
            UpdateRow(
                "wishes",
                "Their wishes",
                "saved",
                _wishes_text(seen.get("wishes")),
                _wishes_text(now["wishes"]),
                (KEEP, BACK),
            )
        )
    seen_details = seen.get("details", {})
    for name in DETAILS:
        was, cur = _plain(seen_details.get(name, "")), now["details"][name]
        if was != cur:
            rows.append(
                UpdateRow(
                    f"detail:{name}",
                    _DETAIL_LABELS[name],
                    "saved",
                    _detail_text(name, was),
                    _detail_text(name, cur),
                    (KEEP, BACK),
                    fill=[] if name == "application_note" else [{"name": name, "value": was}],
                )
            )
    seen_days = seen.get("days", {})
    for iso in sorted(set(now["days"]) | set(seen_days)):
        was = seen_days.get(iso, "off")
        cur = now["days"].get(iso, "off")
        if was == cur:
            continue
        day = datetime.date.fromisoformat(iso)
        from core.calendar.hours import day_label

        fill = [{"name": "available_days", "value": iso, "checked": was != "off"}]
        if was not in ("off", None):
            fill += [
                {"name": f"from_{iso}", "value": was[0]},
                {"name": f"to_{iso}", "value": was[1]},
            ]
        else:
            fill += [{"name": f"from_{iso}", "value": ""}, {"name": f"to_{iso}", "value": ""}]
        rows.append(
            UpdateRow(
                f"day:{iso}",
                day_label(day),
                "saved",
                _pick_text(was),
                _pick_text(cur),
                (KEEP, BACK),
                fill=fill,
            )
        )
    if now["offers"] != seen.get("offers", {}):
        rows.append(
            UpdateRow(
                "offers",
                "Documents they can review",
                "saved",
                _offers_text(seen.get("offers", {})),
                _offers_text(now["offers"]),
                (KEEP, BACK),
            )
        )
    return rows


def settled(post) -> dict[str, str]:
    """``{key: choice}`` of the rows the post settled."""
    return {
        name[len(SETTLE_PREFIX) :]: value
        for name, value in post.items()
        if name.startswith(SETTLE_PREFIX) and value in (KEEP, BACK, TAKE)
    }


def _restore(person, key, seen) -> None:
    """Put the value of ``key`` back from the copy, for the keys the page cannot fill in the
    browser (wishes, the note, review numbers) and, harmlessly, the editable details."""
    from documents.review_offers import save_offers

    if key == "wishes":
        person.preferred_roles = list(seen.get("wishes", []))
        person.save(update_fields=["preferred_roles"])
    elif key.startswith("detail:"):
        name = key.split(":", 1)[1]
        setattr(person, name, seen.get("details", {}).get(name, ""))
        person.save(update_fields=[name])
    elif key == "offers":
        from documents.models import Document

        docs = {
            doc.pk: doc
            for doc in Document.objects.filter(pk__in=[int(pk) for pk in seen.get("offers", {})])
        }
        wanted = {
            docs[int(pk)]: count for pk, count in seen.get("offers", {}).items() if int(pk) in docs
        }
        save_offers(person, wanted, replace=True)


def settle_application(person, choices, *, by) -> None:
    """Write the rows the person's page settled (after it saved the person): *Put back* restores
    the old value of a field the form cannot, then every settled key takes the current value in
    the copy. A person with no copy yet gets one. When no row is open any more, the mark for a
    decider is cleared: the save counts as the decision."""
    if person.status != Person.Status.APPROVED:
        return
    seen = dict(person.application_decided or {})
    if not seen:
        keep_application(person)
        _clear_mark(person, by)
        return
    keys = [key for key in choices if key.split(":", 1)[0] in ("wishes", "detail", "day", "offers")]
    for key in keys:
        if choices[key] == BACK:
            _restore(person, key, seen)
    now = snapshot(person)
    for key in keys:
        if key == "wishes":
            seen["wishes"] = now["wishes"]
        elif key == "offers":
            seen["offers"] = now["offers"]
        elif key.startswith("detail:"):
            name = key.split(":", 1)[1]
            seen.setdefault("details", {})[name] = now["details"][name]
        elif key.startswith("day:"):
            iso = key.split(":", 1)[1]
            days = seen.setdefault("days", {})
            if iso in now["days"]:
                days[iso] = now["days"][iso]
            else:
                days.pop(iso, None)
    person.application_decided = seen
    person.save(update_fields=["application_decided"])
    if not application_rows(person):
        _clear_mark(person, by)


def _clear_mark(person, by) -> None:
    """The application has no open row: a decider has decided it."""
    if person.wishes_changed_at is None:
        return
    person.wishes_changed_at = None
    person.decided_at = timezone.now()
    person.decided_by = by
    person.save(update_fields=["wishes_changed_at", "decided_at", "decided_by"])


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
                "waiting",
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
                "waiting",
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
                "waiting",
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
                "waiting",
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
        rows.append(UpdateRow("conflict_note", "Other conflicts", "waiting", "", note, (KEEP,)))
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


def settle_referee(referee, choices) -> None:
    """Mark the referee rows the page settled as seen: the answers of that key become the copy.
    The record was saved by the Referee card (*Use this* filled its fields in the browser)."""
    keys = [key for key in choices if key in REFEREE_KEYS]
    if not keys:
        return
    person = referee.person
    answers = person.referee_answers or {}
    seen = dict(person.referee_answers_decided or {})
    for key in keys:
        for answer_key in REFEREE_KEYS[key]:
            if answer_key in answers:
                seen[answer_key] = answers[answer_key]
            else:
                seen.pop(answer_key, None)
    person.referee_answers_decided = seen
    person.save(update_fields=["referee_answers_decided"])


#: The answer keys each referee row settles.
REFEREE_KEYS = {
    "leagues": ("can", "want"),
    "organizations": ("organizations",),
    "regions": ("regions",),
    "conflict_teams": ("conflict_teams",),
    "conflict_note": ("conflict_note",),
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
