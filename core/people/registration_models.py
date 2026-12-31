"""Cvent system registration (Shape 7): where an accepted volunteer of an international
tournament stands with their RoboCup registration in Cvent.

Every accepted volunteer needs one, except those who register with their team
(``Person.travelling_with_team``). A row is only made once someone works it: until then the
volunteer has not started (``core.people.registration``). The row is a tournament record:
archiving keeps it, and a deleted application takes it along
(``core.people.retract.DELETED_WITH_APPLICATION``).

Lives beside ``core.models`` (which imports it, so Django registers the model under the
``core`` app label); FKs are declared as strings so this module never imports it back.
"""

from django.conf import settings
from django.db import models


class RegistrationCase(models.Model):
    """How far one accepted volunteer's RoboCup registration is. Local volunteers register
    outside Cvent, so theirs only goes from not started to registered."""

    class State(models.TextChoices):
        REQUESTED = "requested", "Not started"
        SENT = "sent", "In Cvent"
        REGISTERED = "registered", "Registered"
        PROBLEM = "problem", "Problem"
        NOT_NEEDED = "not_needed", "Not needed"

    person = models.OneToOneField(
        "core.Person", on_delete=models.CASCADE, related_name="registration"
    )
    state = models.CharField(max_length=10, choices=State.choices, default=State.REQUESTED)
    sent_at = models.DateTimeField(null=True, blank=True)
    sent_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    registered_at = models.DateTimeField(null=True, blank=True)
    registered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    problem = models.CharField(max_length=300, blank=True, default="", db_default="")
    due_on = models.DateField(
        null=True, blank=True, help_text="More time than the tournament's deadline."
    )
    reminded_at = models.DateTimeField(null=True, blank=True)
    letter_passed_on = models.BooleanField(
        default=False,
        db_default=False,
        help_text="A Cvent file recorded as sent said that they asked for a visa letter.",
    )
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return f"{self.person}: Cvent registration {self.get_state_display().lower()}"
