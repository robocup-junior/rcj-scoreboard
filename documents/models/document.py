"""Documents and document types, and the per-tournament and per-league settings."""

from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator
from django.db import models

from core.models import League
from documents.models.blocks import validate_blocks_shape


class DocumentQuerySet(models.QuerySet):
    def on(self):
        """The documents that are on: everything but requirement Off."""
        return self.exclude(requirement=Document.Requirement.OFF)


class Document(models.Model):
    """One document a league's teams hand in (a poster, a safety form, a document
    submission): its own requirement, deadline, hand-in mode, rubric and ranking weight. A
    league has as many as its host sets up, none by default. ``blocks`` is the question tree;
    see ``validate_blocks_shape`` for its required shape.

    A new document starts like a new template: it accepts late hand-ins (marked late) and does
    not count toward a ranking. It gives its rubric points; how they count is set on the
    sport's Ranking page."""

    class Requirement(models.TextChoices):
        REQUIRED = "required", "Required"
        OPTIONAL = "optional", "Optional"
        OFF = "off", "Off"

    class HandIn(models.TextChoices):
        FILE = "file", "File upload"
        LINK = "link", "Link"
        FORM = "form", "Online form"

    class LatePolicy(models.TextChoices):
        CLOSED = "closed", "Closed at the deadline"
        ACCEPT_LATE = "accept_late", "Accept late, marked late"

    tournament = models.ForeignKey(
        "core.Tournament", on_delete=models.CASCADE, related_name="documents"
    )
    #: The league whose teams hand the document in: a document has exactly one.
    league = models.ForeignKey("core.League", on_delete=models.CASCADE, related_name="documents")
    #: Percent of the league's document score this document gives when it counts toward the
    #: ranking; the counting documents of a league add up to 100 (``documents.scoring``).
    ranking_weight = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    #: What the host calls the item ("Poster", "Safety form"). Unique within a league.
    name = models.CharField(max_length=120, blank=True, default="")
    #: What the team reads on its form (sanitized rich text, ``core.richtext``).
    description = models.TextField(blank=True, default="")
    #: Cabinet files the description links to (rebuilt on every save of the item).
    linked_files = models.ManyToManyField(
        "documents.CabinetFile", blank=True, related_name="linked_by_items"
    )
    #: The type the row was made from (``DocumentType``), or null for an empty document. Only
    #: "Update from template" reads it; editing the type never touches the row.
    type = models.ForeignKey(
        "documents.DocumentType",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="documents",
    )
    #: off, optional or required; "off" takes the document out of every team's hand-ins.
    requirement = models.CharField(
        max_length=10, choices=Requirement.choices, default=Requirement.OPTIONAL
    )
    hand_in = models.CharField(max_length=8, choices=HandIn.choices, default=HandIn.FORM)
    file_formats = models.JSONField(default=list, blank=True)
    max_file_mb = models.PositiveIntegerField(null=True, blank=True)
    default_deadline = models.DateTimeField(null=True, blank=True)
    #: The zone the host read and typed ``default_deadline`` in: ``"aoe"`` (Anywhere on Earth,
    #: UTC-12), an IANA name such as ``"Europe/Berlin"``, or blank for the tournament's zone.
    #: Only changes how the deadline is shown and typed.
    deadline_zone = models.CharField(max_length=64, blank=True, default="")
    late_policy = models.CharField(
        max_length=12, choices=LatePolicy.choices, default=LatePolicy.ACCEPT_LATE
    )
    late_penalty_percent = models.PositiveSmallIntegerField(
        default=0, validators=[MaxValueValidator(100)]
    )
    counts_toward_ranking = models.BooleanField(default=False)
    #: Per-tournament scoring settings (the unscored flag, rubric level values). The maximum
    #: points are the rubric's sum, never stored.
    scoring = models.JSONField(default=dict, blank=True)
    order = models.PositiveIntegerField(default=0)
    max_length = models.PositiveIntegerField(null=True, blank=True)
    blocks = models.JSONField(default=list)

    objects = DocumentQuerySet.as_manager()

    class Meta:
        ordering = ["order", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["league", "name"], name="documents_document_league_name"
            ),
        ]

    def __str__(self):
        return f"{self.league} {(self.name or 'document').lower()} config"

    def save(self, *args, **kwargs):
        # Skips validation on Django's raw save() path; run the invariants
        # explicitly so malformed blocks cannot persist programmatically
        # (management commands, fixtures, Django admin), not only through
        # DocumentForm. Mirrors CabinetFile.save()/clean().
        self.clean()
        super().save(*args, **kwargs)

    def clean(self):
        if (
            self.league_id
            and self.tournament_id
            and self.league.tournament_id != self.tournament_id
        ):
            raise ValidationError(
                {"league": "League must belong to the same tournament as the config."}
            )
        errors = validate_blocks_shape(self.blocks)
        if errors:
            raise ValidationError({"blocks": errors})

    @property
    def is_on(self) -> bool:
        """Whether the document is on; the instance form of ``Document.objects.on()``."""
        return self.requirement != self.Requirement.OFF

    @property
    def is_unscored(self) -> bool:
        """An unscored submission: collected and reviewed, but it gives no number and
        does not feed the ranking. Stored in ``scoring`` next to the other scoring settings."""
        return bool((self.scoring or {}).get("unscored"))


class DocumentType(models.Model):
    """A reusable starting point for documents: the site library (``tournament`` null, edited by
    a superuser) and a tournament's own copies (edited by its hosts). A document made from a type
    copies its settings once; nothing is copied into a tournament by itself."""

    tournament = models.ForeignKey(
        "core.Tournament",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="document_types",
    )
    #: The site type a tournament copy was made from.
    source = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.SET_NULL, related_name="copies"
    )
    name = models.CharField(max_length=120)
    description = models.TextField(blank=True, default="")
    hand_in = models.CharField(
        max_length=8, choices=Document.HandIn.choices, default=Document.HandIn.FORM
    )
    formats = models.JSONField(default=list, blank=True)
    max_file_mb = models.PositiveIntegerField(null=True, blank=True)
    #: The longest text answer a team may give, in characters; blank for no limit.
    max_length = models.PositiveIntegerField(null=True, blank=True)
    blocks = models.JSONField(default=list)
    requirement = models.CharField(
        max_length=10, choices=Document.Requirement.choices, default=Document.Requirement.OPTIONAL
    )
    counts_toward_ranking = models.BooleanField(default=False)
    unscored = models.BooleanField(default=False)
    #: Who the template is for: blank for everyone (offered in every league), else a league
    #: type (``League.Type`` value), offered only in that sport's leagues.
    audience = models.CharField(
        max_length=16,
        blank=True,
        default="",
        choices=[("", "Everyone"), *League.Type.choices],
        verbose_name="For",
    )
    #: The review builder's payload (``sync_review_blocks``); empty for no rubric.
    rubric = models.JSONField(default=list, blank=True)
    #: The unscored flag and level values of ``absolute`` scoring; the maximum is the rubric sum.
    scoring = models.JSONField(default=dict, blank=True)
    late_policy = models.CharField(
        max_length=12, choices=Document.LatePolicy.choices, default=Document.LatePolicy.ACCEPT_LATE
    )
    late_penalty_percent = models.PositiveSmallIntegerField(
        default=0, validators=[MaxValueValidator(100)]
    )
    deadline_zone = models.CharField(max_length=64, blank=True, default="")
    year = models.PositiveSmallIntegerField(null=True, blank=True)

    class Meta:
        ordering = ["tournament_id", "name", "id"]

    def __str__(self):
        return self.name

    def clean(self):
        errors = validate_blocks_shape(self.blocks)
        if errors:
            raise ValidationError({"blocks": errors})


def items_for_team(team, on=False):
    """The documents of ``team``: its league's. ``on`` keeps only those that are on (not Off).
    This is the one resolver: the portal, the hand-in filter and the to-do read it."""
    documents = Document.objects.filter(league_id=team.league_id)
    return documents.on() if on else documents


class DocumentSettings(models.Model):
    """Per-tournament settings of the documents area: the reviewer conflict-of-interest rules
    that are switched off (``documents.conflicts.RULES`` keys; all are on by default)."""

    tournament = models.OneToOneField(
        "core.Tournament", on_delete=models.CASCADE, related_name="document_settings"
    )
    conflicts_off = models.JSONField(default=list, blank=True)

    def __str__(self):
        return f"Document settings of {self.tournament}"


class LeagueDocumentDefaults(models.Model):
    """What the Add document form suggests. Each saved document keeps its own deadline."""

    league = models.OneToOneField(
        "core.League", on_delete=models.CASCADE, related_name="document_defaults"
    )
    deadline = models.DateField(null=True, blank=True, help_text="23:59 Anywhere on Earth.")

    def __str__(self):
        return f"Document defaults of {self.league}"


class RankingSettings(models.Model):
    """One league's ranking settings, set on the sport's Ranking page: how its documents count
    (``documents_mode``, ``normalize_to_best``; the weight of each document is
    ``Document.ranking_weight``) and the parts of its Overall ranking (``overall``)."""

    class DocumentsMode(models.TextChoices):
        WEIGHTED = "weighted", "Weighted"
        SUM = "sum", "Sum of points"

    league = models.OneToOneField(
        "core.League", on_delete=models.CASCADE, related_name="ranking_settings"
    )
    documents_mode = models.CharField(
        max_length=10, choices=DocumentsMode.choices, default=DocumentsMode.WEIGHTED
    )
    #: Weighted mode: count each document against the league's best team, not its rubric maximum.
    normalize_to_best = models.BooleanField(default=False)
    #: The Overall parts as the sport defines them (Rescue: the percent of each run stage, key
    #: ``stage:<pk>``, and of ``documents``; Soccer: the maximum points of ``documents``,
    #: ``interview``, ``sportsmanship`` and ``community``). A missing key is the sport's default.
    overall = models.JSONField(default=dict, blank=True)

    def __str__(self):
        return f"Ranking settings of {self.league}"
