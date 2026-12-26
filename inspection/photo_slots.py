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
        team = team or checklist.team_photo
        for slot in checklist.photo_slots:
            if slot["key"] not in seen:
                seen.add(slot["key"])
                slots.append(slot)
    return PhotoPlan(tuple(slots), team)


def plan_of(inspection, live: PhotoPlan) -> PhotoPlan:
    """What ``inspection`` was checked against: the slots and team photo of its checklist
    version, so editing the checklist later does not change a recorded inspection. ``live``
    (``league_plan``, the checklists as they are now) is for no inspection."""
    if inspection is None:
        return live
    version = inspection.checklist_version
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


# Upload order: a robot photo's number is its place in it (``slot_blocks``, ``numbered``).
UPLOAD_ORDER = ("created_at", "pk")


def photo_context(photos, day=None) -> dict:
    """``photos`` newest first: the one shown, the older ones behind it. With ``day``, only a
    photo of that day is shown; anything earlier stays behind it."""
    photos = list(photos)
    newest = photos[0] if photos and (day is None or photos[0].photo_date == day) else None
    return {"newest": newest, "older": photos[1:] if newest else photos, "count": len(photos)}


def slot_blocks(robot, slots, day=None):
    """The robot's photos by slot: one block per slot of ``slots`` (with ``missing`` set for a
    required slot that has no photo of ``day``) and the rest (the "Other photos", also the
    photos of a slot the checklist no longer has). Every photo carries its ``number``: its place
    among the robot's photos in upload order, the first one 1 (as ``numbered`` gives it)."""
    photos = list(robot.photos.order_by(*UPLOAD_ORDER))
    for number, photo in enumerate(photos, start=1):
        photo.number = number
    photos.reverse()  # newest first
    keys = {slot["key"] for slot in slots}
    blocks = []
    for slot in slots:
        shown = photo_context([p for p in photos if p.slot == slot["key"]], day)
        blocks.append(
            {
                "slot": slot,
                "photos": shown,
                "missing": slot["required"] and day is not None and shown["newest"] is None,
            }
        )
    return blocks, photo_context([p for p in photos if p.slot not in keys])


def numbered(photos, robot):
    """``photos`` (of ``robot``), each with its ``number`` as ``slot_blocks`` gives it."""
    order = robot.photos.order_by(*UPLOAD_ORDER).values_list("pk", flat=True)
    numbers = {pk: index for index, pk in enumerate(order, start=1)}
    for photo in photos:
        photo.number = numbers[photo.pk]
    return photos
