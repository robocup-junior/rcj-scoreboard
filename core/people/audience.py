"""People in an audience: an item's seated people added to, or taken out of, its audience."""

from core.audience import empty
from core.people.service import split_key


def _referee_sections(audience):
    return [s for s in audience.get("sections", ()) if s.get("kind") == "referees"]


def with_people(audience: dict, people) -> dict:
    """``audience`` naming every one of ``people`` (``SeatPerson`` keys or ``SeatPerson``s): whoever
    runs an item is told about it and has it on their schedule."""
    a = {**(audience or empty())}
    a["sections"] = [dict(s) for s in a.get("sections", ())]
    users = set(a.get("people", ()))
    referees = set()
    for person in people:
        found = split_key(getattr(person, "key", person))
        if found is None:
            continue
        (users if found[0] == "user" else referees).add(found[1])
    a["people"] = sorted(users)
    if referees:
        sections = _referee_sections(a)
        if sections:
            section = sections[0]
        else:
            section = {
                "kind": "referees",
                "discipline": "soccer",
                "all": False,
                "leagues": [],
                "people": [],
            }
            a["sections"].append(section)
        section["people"] = sorted(set(section.get("people", ())) | referees)
    return a


def without_people(audience: dict, keys) -> dict:
    """``audience`` without the named ``keys`` (the item's seated people, edited in their own
    rows); a referee section left naming nobody goes."""
    a = {**(audience or empty())}
    users, referees = set(), set()
    for key in keys:
        found = split_key(key)
        if found is not None:
            (users if found[0] == "user" else referees).add(found[1])
    a["people"] = [u for u in a.get("people", ()) if u not in users]
    sections = []
    for section in a.get("sections", ()):
        section = dict(section)
        if section.get("kind") == "referees" and "people" in section:
            section["people"] = [r for r in section["people"] if r not in referees]
            if not (section.get("all") or section.get("leagues") or section["people"]):
                continue
        sections.append(section)
    a["sections"] = sections
    return a
