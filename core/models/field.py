"""Fields (tables), their types and the rule that a field's leagues share its tournament."""

from django.core.exceptions import ValidationError
from django.core.validators import RegexValidator
from django.db import models
from django.db.models.signals import m2m_changed
from django.dispatch import receiver

from core.models.league import League
from core.models.tournament import Tournament

#: The types a tournament starts with (``FieldType`` rows, LF-01) and the built-in catch-all.
#: ``League.table_type`` and ``Field.table_type`` hold a type's ``code``: the seeded 1v1 and 2v2,
#: a type the organizers added, or ``"other"`` (no row; "Other" is always there).
TABLE_TYPE_CHOICES = [("1v1", "1v1"), ("2v2", "2v2"), ("other", "Other")]
OTHER_TABLE_TYPE = "other"


class FieldType(models.Model):
    """A kind of field a tournament plays on (LF-01): seeded 1v1 and 2v2, editable under Fields.

    Fields and leagues point to a type by its ``code`` (stable when the type is renamed). The
    standard league list in ``core.league_catalog`` stays in the code and names types by code
    (TP-10); a league has at most one type and a field has one type (TP-11)."""

    tournament = models.ForeignKey(Tournament, on_delete=models.CASCADE, related_name="field_types")
    code = models.SlugField(max_length=20)
    name = models.CharField(max_length=60)
    order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["order", "id"]
        constraints = [
            models.UniqueConstraint(fields=["tournament", "code"], name="core_fieldtype_tourn_code")
        ]

    def __str__(self):
        return self.name


def _names_outside(rows, tournament_id) -> str:
    """Sorted, comma-joined names of queryset ``rows`` outside ``tournament_id``."""
    outside = rows.exclude(tournament_id=tournament_id).order_by("name")
    return ", ".join(outside.values_list("name", flat=True))


def _leagues_error(leagues, tournament_id, verb) -> str:
    """Error text for ``leagues`` outside the field's tournament ("" when all fit)."""
    names = _names_outside(leagues, tournament_id)
    return names and (
        f"All {verb} leagues must belong to the field's tournament. Wrong tournament: {names}."
    )


class Field(models.Model):
    """A pitch. Empty ``leagues`` means the field may host any league."""

    tournament = models.ForeignKey(Tournament, on_delete=models.CASCADE, related_name="fields")
    name = models.CharField(
        max_length=120,
        validators=[RegexValidator(r"\d", "Field name must contain a number.")],
        help_text="Must contain a number, e.g. 'Field 1'.",
    )
    short_name = models.CharField(
        max_length=20,
        validators=[RegexValidator(r"\d", "Field short name must contain a number.")],
        help_text="Must contain a number, e.g. 'F1'.",
    )
    table_type = models.CharField(
        max_length=20,
        default=OTHER_TABLE_TYPE,
        help_text="The code of one of the tournament's field types; Other for anything else.",
    )

    leagues = models.ManyToManyField(
        League,
        blank=True,
        related_name="fields",
        help_text="Leagues this field may host. Empty means any league.",
    )
    feature_table = models.BooleanField(
        "Feature field",
        default=False,
        help_text=(
            "The feature field: when a Swiss round is paired, its top pairing is "
            "scheduled here (if it has a slot), before the other pairings."
        ),
    )
    is_test = models.BooleanField(
        "Test field",
        default=False,
        help_text=(
            "A field for testing robots, not for matches. Automatic scheduling never uses it; an organizer "
            "can still put a match on it by hand, after a warning."
        ),
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["tournament", "name", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["tournament", "name"], name="core_field_tournament_name_uniq"
            )
        ]

    def __str__(self):
        return self.name

    def get_table_type_display(self) -> str:
        """The name of the field's type (a renamed or added type shows its own name). The map is
        read once per field instance; lists call ``core.fields.types.attach_labels`` first."""
        from core.fields.types import label_for

        return label_for(self)

    @classmethod
    def usable_by(cls, league) -> models.QuerySet[Field]:
        """Fields of ``league``'s tournament it may use: listing it, or listing no league.

        The one rule for the league's Fields page, the scheduler and auto-place.
        A field matches at most one ``leagues`` join row, so rows never repeat.
        """
        return cls.objects.filter(
            models.Q(leagues=league) | models.Q(leagues__isnull=True),
            tournament_id=league.tournament_id,
        )

    def clean(self):
        # Catches links written past the m2m_changed guard (raw SQL, old data).
        super().clean()
        if self.tournament_id is None or self.pk is None:
            return
        error = _leagues_error(self.leagues.all(), self.tournament_id, "linked")
        if error:
            raise ValidationError({"leagues": error})


@receiver(m2m_changed, sender=Field.leagues.through)
def _validate_field_leagues_invariant(sender, instance, action, pk_set, reverse, **kwargs):
    if action != "pre_add" or not pk_set:
        return
    if reverse:
        candidates = Field.objects.filter(pk__in=pk_set)
    elif instance.tournament_id is None:
        return
    else:
        candidates = League.objects.filter(pk__in=pk_set)
    names = _names_outside(candidates, instance.tournament_id)
    if names:
        raise ValueError(f"Cannot link Field to leagues from a different tournament: {names}")
