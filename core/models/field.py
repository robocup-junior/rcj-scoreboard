"""Fields (tables), their types and the rule that a field's leagues share its tournament."""

import re

from django.core.exceptions import ValidationError
from django.db import models
from django.db.models.signals import m2m_changed
from django.dispatch import receiver
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy as _

from core.models.league import League
from core.models.tournament import Tournament

#: ``League.table_type`` and ``Field.table_type`` hold a field type's ``code``: a seeded type
#: (``core.fields.types.SEED``), a type the organizers added, or ``"other"`` (soccer only; no
#: row, "Other" is always there). Rooms and other locations have no type (``""``).
OTHER_TABLE_TYPE = "other"


class FieldType(models.Model):
    """A kind of field a tournament plays on (LF-01): seeded Soccer 1v1, Soccer 2v2 (soccer
    fields) and Line, Maze (rescue fields), editable under Fields.

    Fields and leagues point to a type by its ``code`` (stable when the type is renamed). The
    standard league list in ``core.league_catalog`` stays in the code and names types by code
    (TP-10); a league has at most one type and a field has one type of its own group (TP-11)."""

    class Group(models.TextChoices):
        SOCCER = "soccer", "Soccer"  # not translated
        RESCUE = "rescue", "Rescue"  # not translated

    tournament = models.ForeignKey(Tournament, on_delete=models.CASCADE, related_name="field_types")
    group = models.CharField(max_length=10, choices=Group.choices, default=Group.SOCCER)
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
    if not names:
        return ""
    text = (
        gettext(
            "All linked leagues must belong to the field's tournament. Wrong tournament: %(names)s."
        )
        if verb == "linked"
        else gettext(
            "All selected leagues must belong to the field's tournament. "
            "Wrong tournament: %(names)s."
        )
    )
    return text % {"names": names}


class Field(models.Model):
    """A location: a soccer pitch, a rescue field, a room or another place.

    Empty ``leagues`` means the location may host any league of its group. Field types, the
    feature field and the digit naming rule only concern soccer fields.
    """

    class Group(models.TextChoices):
        SOCCER = "soccer", _("Soccer fields")
        RESCUE = "rescue", _("Rescue fields")
        ROOM = "room", _("Rooms")
        OTHER = "other", _("Other locations")

    tournament = models.ForeignKey(Tournament, on_delete=models.CASCADE, related_name="fields")
    group = models.CharField(max_length=10, choices=Group.choices, default=Group.SOCCER)
    name = models.CharField(max_length=120)
    short_name = models.CharField(max_length=20)
    table_type = models.CharField(
        max_length=20,
        blank=True,
        default=OTHER_TABLE_TYPE,
        verbose_name=_("field type"),
        help_text=(
            "The code of one of the tournament's field types of the field's group (Other for "
            "any other soccer field); empty for rooms and other locations."  # not translated
        ),
    )

    leagues = models.ManyToManyField(
        League,
        blank=True,
        related_name="fields",
        help_text="Leagues this field may host. Empty means any league.",  # not translated
    )
    feature_table = models.BooleanField(
        _("Feature field"),
        default=False,
        help_text=_(
            "The feature field: when a Swiss round is paired, its top pairing is "
            "scheduled here (if it has a slot), before the other pairings."
        ),
    )
    is_test = models.BooleanField(
        _("Test field"),
        default=False,
        help_text=_(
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

    def save(self, *args, **kwargs):
        # A field's type follows its group: none for shared spaces, Other for an untyped soccer
        # field, and for a rescue field one of the rescue types (the first one when it names
        # none or a soccer code).
        if self.group not in self.TYPED_GROUPS:
            self.table_type = ""
        elif self.group == self.Group.SOCCER:
            self.table_type = self.table_type or OTHER_TABLE_TYPE
        else:
            rescue = list(
                FieldType.objects.filter(
                    tournament_id=self.tournament_id, group=FieldType.Group.RESCUE
                ).values_list("code", flat=True)
            )
            if self.table_type not in rescue:
                self.table_type = rescue[0] if rescue else "line"
        super().save(*args, **kwargs)

    def get_table_type_display(self) -> str:
        """The name of the field's type (a renamed or added type shows its own name). The map is
        read once per field instance; lists call ``core.fields.types.attach_labels`` first."""
        from core.fields.types import label_for

        return label_for(self)

    #: The location group each league type plays in.
    LEAGUE_GROUPS = {
        League.Type.SOCCER: Group.SOCCER,
        League.Type.RESCUE: Group.RESCUE,
        League.Type.ONSTAGE: Group.OTHER,
    }
    #: Groups of shared venue spaces: a calendar item may use them whatever its league, so every
    #: caller sees them on the calendar.
    SHARED_GROUPS = frozenset({Group.ROOM, Group.OTHER})
    #: Groups whose locations carry a field type; rooms and other locations have none.
    TYPED_GROUPS = frozenset({Group.SOCCER, Group.RESCUE})

    @classmethod
    def group_for(cls, league) -> str:
        """The group of the locations ``league`` plays in."""
        return cls.LEAGUE_GROUPS[league.league_type]

    @property
    def rename_page(self) -> str:
        """Where a host renames this location (named by the importers' clash messages)."""
        return gettext("the Fields & rooms page")

    @classmethod
    def usable_by(cls, league) -> models.QuerySet[Field]:
        """Locations of ``league``'s own group it may use: listing it, or listing no league.

        The one rule for the league's Fields page, the scheduler and auto-place.
        A field matches at most one ``leagues`` join row, so rows never repeat.
        """
        return cls.objects.filter(
            models.Q(leagues=league) | models.Q(leagues__isnull=True),
            tournament_id=league.tournament_id,
            group=cls.group_for(league),
        )

    @classmethod
    def for_items(cls, tournament) -> models.QuerySet[Field]:
        """Every location of ``tournament`` a calendar item may use: by group (in ``Group``
        order), then by name."""
        rank = models.Case(
            *(models.When(group=g, then=i) for i, g in enumerate(cls.Group.values)),
            output_field=models.IntegerField(),
        )
        return cls.objects.filter(tournament=tournament).order_by(rank, "name", "pk")

    @classmethod
    def free_short_name(cls, tournament_id, name: str) -> str:
        """``name`` cut to the short-name length, numbered when another location already has it."""
        limit = cls._meta.get_field("short_name").max_length
        taken = set(
            cls.objects.filter(tournament_id=tournament_id).values_list("short_name", flat=True)
        )
        short, n = name[:limit], 1
        while short in taken:
            n += 1
            suffix = f" {n}"
            short = name[: limit - len(suffix)] + suffix
        return short

    def clean(self):
        super().clean()
        if self.group == self.Group.SOCCER:
            errors = {
                attr: text
                for attr, text in (
                    ("name", _("Field name must contain a number.")),
                    ("short_name", _("Field short name must contain a number.")),
                )
                if getattr(self, attr) and not re.search(r"\d", getattr(self, attr))
            }
            if errors:
                raise ValidationError(errors)
        # Catches links written past the m2m_changed guard (raw SQL, old data).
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
        raise ValueError(
            f"Cannot link Field to leagues from a different tournament: {names}"  # not translated
        )
