"""Cvent system registration (Shape 7): where an accepted volunteer of an international
tournament stands with their RoboCup registration in Cvent.

A volunteer asks for it on the volunteer form (``Person.registration_support``), or the
international side (``core.people.registration.works_cases``) adds them. A row is only made once
someone works the case: a person who asked and has no row yet is still requested
(``core.people.registration``). The row is a tournament record: archiving keeps it, and a
retracted application takes it along
(``core.people.retract.DELETED_WITH_APPLICATION``).

Lives beside ``core.models`` (which imports it, so Django registers the model under the
``core`` app label); FKs are declared as strings so this module never imports it back.
"""

from django.conf import settings
from django.db import models
from django.utils.translation import override, pgettext_lazy


class RegistrationCase(models.Model):
    """One volunteer's Cvent registration: requested, sent in a file, registered."""

    class State(models.TextChoices):
        REQUESTED = "requested", pgettext_lazy("Cvent registration", "Requested")
        SENT = "sent", pgettext_lazy("Cvent registration", "Sent")
        REGISTERED = "registered", pgettext_lazy("Cvent registration", "Registered")

    person = models.OneToOneField(
        "core.Person", on_delete=models.CASCADE, related_name="registration"
    )
    state = models.CharField(max_length=10, choices=State.choices, default=State.REQUESTED)
    added_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        help_text="Who added the volunteer without them asking; "  # not translated
        "empty when they asked.",
    )
    sent_at = models.DateTimeField(null=True, blank=True)
    sent_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    registered_at = models.DateTimeField(null=True, blank=True)
    registered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    letter_passed_on = models.BooleanField(
        default=False,
        db_default=False,
        help_text="A Cvent file recorded as sent said that they asked for a visa letter.",
    )
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        with override("en"):  # the activity log stores it
            return f"{self.person}: Cvent registration {self.get_state_display().lower()}"  # not translated
