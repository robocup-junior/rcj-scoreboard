"""The models of an earlier release, for tests that run its code on today's schema."""

from django.db import connection
from django.db.migrations.executor import MigrationExecutor

#: The columns ``core`` 0032 to 0034 dropped.
DROPPED = {
    "person": ("held_side", "hold_until", "vetoed_side", "registration_support"),
    "role": ("beds_loc_only",),
    "tournament": (
        "approval_hold_hours",
        "peer_approval_from",
        "volunteers_may_decide_requests",
    ),
    "approvalgroup": ("kind", "side"),
    "volunteerprofile": ("age",),
    "registrationcase": ("added_by",),
    "accommodationrequest": (
        *("change_block", "change_nights", "change_note", "changed_at", "changed_by"),
        *("international_at", "international_by"),
    ),
}


def earlier_release(migration):
    """The apps as they were after ``core`` ``migration``, without the tables and columns dropped since."""
    state = MigrationExecutor(connection).loader.project_state([("core", migration)])
    if "experience" in state.models["core", "person"].fields:  # both dropped by 0026
        state.remove_field("core", "person", "experience")
        state.remove_model("core", "volunteerevent")
    for model, fields in DROPPED.items():
        if ("core", model) not in state.models:  # newer than ``migration``
            continue
        for field in fields:
            if field in state.models["core", model].fields:
                state.remove_field("core", model, field)
    return state.apps
