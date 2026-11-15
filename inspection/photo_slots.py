"""Robot photo slots: the labelled photos a checklist asks of every robot.

A checklist keeps its slots as ``[{"key", "label", "required"}]`` (``ChecklistTemplate.photo_slots``,
frozen into each ``ChecklistVersion``). The key is what ``Photo.slot`` stores and never changes when
the label does; "other" is the key of the free extra photos every robot may have.
"""

from dataclasses import dataclass

from django.utils.text import slugify

from inspection.checklists import points_for
from inspection.models import Photo

OTHER = Photo.SLOT_OTHER
LABEL_MAX = 40


def clean_label(raw) -> str:
    return " ".join((raw or "").split())


def label_key(label: str) -> str:
    return slugify(label)[:LABEL_MAX]


def new_key(label: str, taken) -> str:
    """The key of a new slot: the label as a slug, numbered when ``taken`` has it. "other" is
    reserved for the extra photos."""
    base = label_key(label) or "photo"
    key, n = base, 2
    while key in taken or key == OTHER:
        key, n = f"{base}-{n}", n + 1
    return key


@dataclass(frozen=True)
class PhotoPlan:
    """What a league's checklists ask for: the robot slots (one per key, first point first) and
    whether the team is photographed."""

    slots: tuple
    team_photo: bool

    @property
    def keys(self) -> frozenset:
        return frozenset(slot["key"] for slot in self.slots)


def league_plan(league) -> PhotoPlan:
    slots, seen, team = [], set(), False
    for point in points_for(league):
        checklist = point.checklist
        if checklist is None:
            continue
        team = team or checklist.team_photo
        for slot in checklist.photo_slots:
            if slot["key"] not in seen:
                seen.add(slot["key"])
                slots.append(slot)
    return PhotoPlan(tuple(slots), team)


def plan_of(inspection, live: PhotoPlan) -> PhotoPlan:
    """What ``inspection`` was checked against: the slots and team photo of its checklist
    version, so editing the checklist later does not change a recorded inspection. ``live``
    (``league_plan``, the checklists as they are now) is for no inspection, or one recorded
    before versions were pinned."""
    version = inspection.checklist_version if inspection is not None else None
    if version is None:
        return live
    return PhotoPlan(tuple(version.photo_slots), version.team_photo)


def missing_required(robot, checklist, day) -> list[str]:
    """Labels of the required slots of ``checklist`` that ``robot`` has no photo of on ``day``."""
    required = [s for s in (checklist.photo_slots if checklist else ()) if s["required"]]
    if not required:
        return []
    have = set(
        robot.photos.filter(photo_date=day, slot__in=[s["key"] for s in required]).values_list(
            "slot", flat=True
        )
    )
    return [s["label"] for s in required if s["key"] not in have]
