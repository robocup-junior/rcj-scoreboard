"""Recording an inspection: what saving the form of the team page writes."""

from django.db import transaction
from django.utils import timezone

from core.models import tournament_tz
from inspection.models import Inspection, InspectionResult
from inspection.service import day_bounds


@transaction.atomic
def record(robot, point, form, *, occasion, day, user) -> Inspection:
    """The inspection of ``robot`` at ``point`` on ``day``, from the valid ``form``: for
    ``occasion`` (a match's or run's key) or, with "", one of the point and day.

    There is one record per robot and occasion, or per robot, point and day. Inspecting again
    starts empty on the same row: the conditions of before stay, marked replaced, among the
    robot's past conditions; the answers go (the audit log keeps them). The checklist version
    keeps what was asked, whatever is edited later. Photos taken earlier that day and not of a
    record yet are adopted."""
    now = timezone.now()
    same = {"robot": robot, "occasion": occasion}
    if not occasion:
        same |= {"point": point, "inspection_date": day}
    # One row at a time, here and below, so each is audited.
    previous = Inspection.objects.filter(**same).first()
    if previous is not None:
        for condition in previous.current_conditions():
            condition.replaced_at = now
            condition.save(update_fields=["replaced_at"])
        for old in previous.results.all():
            old.delete()
    inspection, _ = Inspection.objects.update_or_create(
        **same,
        defaults={
            "point": point,
            "inspection_date": day,
            "result": form.cleaned_data["result"],
            "notes": form.cleaned_data["notes"],
            "inspected_by": user,
            "checklist_version": point.checklist.current_version(),
            "cleared_at": None,
            "cleared_by": None,
            "cleared_how": "",
            "clear_note": "",
            # The rules order by when it was recorded, and one with the same values as the old
            # still leaves an audit entry.
            "created_at": now,
        },
    )
    for crit, values, passed, inputs in form.measurement_rows():
        InspectionResult.objects.create(
            inspection=inspection, criterion_key=crit.key, passed=passed, inputs=inputs, **values
        )
    if inspection.result == Inspection.Result.CONDITIONAL:
        for position, text in enumerate(form.condition_lines()):
            inspection.conditions.create(text=text, position=position)
    start, end = day_bounds(day, tournament_tz(robot.team.league.tournament))
    for photo in robot.photos.filter(
        inspection__isnull=True, created_at__gte=start, created_at__lt=end
    ):
        photo.inspection = inspection
        photo.save(update_fields=["inspection"])
    return inspection
