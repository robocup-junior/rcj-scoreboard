"""Qualifications (#683): what a tournament asks of the people it gives roles to.

Each tournament keeps its own list. A qualification is a yes/no ("First aid"), a number
("Age") or a list of ordered levels ("English": None, Basic, ... Native). A person holds a
value (:class:`PersonQualification`); a role asks for a minimum (:class:`RoleRequirement`).
Falling short only warns (``core.people.role_rules``): people gain a qualification later
and the committee or organizer decides, so nothing blocks an assignment.

Age and English are built in: every tournament has them, and they read the person's own
``age`` and ``english_proficiency`` (``person_field``), which the forms and the CSV import
already fill. A built-in cannot be renamed or deleted.

Lives beside ``core.models`` (which imports it) like ``core.people.models``.
"""

from django.core.exceptions import ValidationError
from django.db import models
from django.utils.translation import gettext_lazy as _
from django.utils.translation import pgettext_lazy

from core.people.models import EnglishLevel

#: Values a person's yes/no qualification holds; an unticked box stores no row.
YES = "yes"

#: The largest number a number qualification holds or asks for: values and minimums are stored as
#: text of at most 60 characters, and no count of seasons or hours comes near it.
MAX_NUMBER = 1_000_000


class Qualification(models.Model):
    class Kind(models.TextChoices):
        YES_NO = "yes_no", _("Yes or no")
        NUMBER = "number", _("Number")
        LEVELS = "levels", _("Levels")

    class PersonField(models.TextChoices):
        AGE = "age", pgettext_lazy("a person's age", "Age")
        ENGLISH = "english_proficiency", pgettext_lazy("the language", "English")

    tournament = models.ForeignKey(
        "core.Tournament", on_delete=models.CASCADE, related_name="qualifications"
    )
    name = models.CharField(max_length=60)
    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.YES_NO)
    levels = models.JSONField(
        default=list,
        blank=True,
        help_text="For levels only: the level names, lowest first.",  # not translated
    )
    person_field = models.CharField(
        max_length=24,
        choices=PersonField.choices,
        blank=True,
        default="",
        help_text="Built in: the value is the person's own field of that name.",  # not translated
    )
    position = models.PositiveIntegerField(default=0, help_text=_("Display order (low first)."))
    #: The texts in the tournament's other languages (core.i18n.content).
    translations = models.JSONField(default=dict, db_default={}, blank=True)

    class Meta:
        ordering = ["position", "name", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["tournament", "name"],
                name="core_qualification_name_uniq",
                violation_error_message=_("There is already a qualification with that name."),
            ),
            models.UniqueConstraint(
                fields=["tournament", "person_field"],
                condition=~models.Q(person_field=""),
                name="core_qualification_person_field_uniq",
            ),
        ]

    def __str__(self) -> str:
        return self.name

    @property
    def builtin(self) -> bool:
        return bool(self.person_field)

    def clean(self):
        # Not tied to the levels field: the Qualifications form edits them as rows.
        if self.kind == self.Kind.LEVELS and not self.levels:
            raise ValidationError(_("Give at least one level."))
        if self.kind != self.Kind.LEVELS and self.levels:
            raise ValidationError(_("Only a qualification with levels has levels."))


class PersonQualification(models.Model):
    """One person's value of a custom qualification (built-ins read the person's fields)."""

    person = models.ForeignKey(
        "core.Person", on_delete=models.CASCADE, related_name="qualification_values"
    )
    qualification = models.ForeignKey(
        Qualification, on_delete=models.CASCADE, related_name="person_values"
    )
    #: ``"yes"``, the number as text, or the level's name.
    value = models.CharField(max_length=60)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["person", "qualification"], name="core_personqualification_uniq"
            )
        ]

    def __str__(self) -> str:
        return f"{self.person} · {self.qualification}"


class RoleRequirement(models.Model):
    """The minimum a role asks for: nothing for a yes/no, a number, or the lowest level."""

    role = models.ForeignKey("core.Role", on_delete=models.CASCADE, related_name="requirements")
    qualification = models.ForeignKey(
        Qualification, on_delete=models.CASCADE, related_name="requirements"
    )
    minimum = models.CharField(max_length=60, blank=True, default="")

    class Meta:
        ordering = ["qualification__position", "qualification__name", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["role", "qualification"], name="core_rolerequirement_uniq"
            )
        ]

    def __str__(self) -> str:
        return f"{self.role} · {self.qualification}"

    @property
    def label(self) -> str:
        """``"First aid"``, ``"Age 16+"``, ``"English Fluent+"``."""
        if not self.minimum:
            return self.qualification.name
        return f"{self.qualification.name} {self.minimum}+"


#: The built-in qualifications every tournament has, in order.
BUILTINS = (
    {
        "person_field": Qualification.PersonField.AGE,
        "name": "Age",  # not translated
        "kind": Qualification.Kind.NUMBER,
        "levels": [],
        "position": 0,
    },
    {
        "person_field": Qualification.PersonField.ENGLISH,
        "name": "English",  # not translated
        "kind": Qualification.Kind.LEVELS,
        "levels": [level.stored_name for level in EnglishLevel],
        "position": 1,
    },
)
