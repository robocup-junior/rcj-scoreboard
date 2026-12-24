"""The models of an earlier release, for tests that run its code on today's schema."""

from django.db import connection
from django.db.migrations.executor import MigrationExecutor


def earlier_release(migration):
    """The apps as they were after ``core`` ``migration``, without the tables dropped since."""
    state = MigrationExecutor(connection).loader.project_state([("core", migration)])
    if "experience" in state.models["core", "person"].fields:  # both dropped by 0036
        state.remove_field("core", "person", "experience")
        state.remove_model("core", "volunteerevent")
    return state.apps
