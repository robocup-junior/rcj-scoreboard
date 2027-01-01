"""A region's bylaws: the settings the tool acts on, and the text generated from them."""

from django.conf import settings
from django.db import models

from regional.bylaws import clauses
from regional.models.region import Region
from regional.rules import federation

USER = settings.AUTH_USER_MODEL


class BylawsVersion(models.Model):
    """One version of a region's bylaws.

    A version starts as a draft, of which a region has at most one. It is proposed together with
    a motion (``Election.bylaws``) and comes into force only when the board passes it; nobody
    edits the bylaws in force. Until a region has adopted a version, the Federation's defaults
    apply (``regional.bylaws.template.DEFAULTS``).
    """

    class State(models.TextChoices):
        DRAFT = "draft", "Draft"
        PROPOSED = "proposed", "Proposed"
        ADOPTED = "adopted", "Adopted"
        REJECTED = "rejected", "Not adopted"

    region = models.ForeignKey(Region, on_delete=models.CASCADE, related_name="bylaws")
    number = models.PositiveIntegerField()
    settings = models.JSONField()
    #: Articles of the board's own, ``{"title", "text"}``, numbered on after the generated ones.
    items = models.JSONField(default=list, blank=True)
    #: The election rules by rule key; empty means the default rules.
    rules = models.JSONField(default=dict, blank=True)
    #: The generated text, from the settings and the items.
    text = models.TextField()
    #: The whole text as the board wrote it; blank while it is the generated one.
    custom_text = models.TextField("Text of the bylaws", blank=True, default="")
    #: The clauses required by the Federation that ``custom_text`` changes, and the keys of
    #: the Federation's requirements that ``rules`` do not meet (``regional.rules.federation``).
    changed_clauses = models.JSONField(default=list, blank=True)
    reason = models.TextField("Reason for the change", blank=True, default="", max_length=2000)
    feedback_sent_on = models.DateField(null=True, blank=True)
    state = models.CharField(max_length=10, choices=State.choices, default=State.PROPOSED)
    proposed_by = models.ForeignKey(USER, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    adopted_on = models.DateField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-number"]
        constraints = [
            models.UniqueConstraint(fields=["region", "number"], name="regional_bylaws_number"),
            models.UniqueConstraint(
                fields=["region"],
                condition=models.Q(state="draft"),
                name="regional_bylaws_one_draft",
            ),
        ]

    def __str__(self):
        return f"{self.region} bylaws, version {self.number}"

    @property
    def proposed_text(self) -> str:
        """The text the board votes on: its own where it wrote one, else the generated one."""
        return self.custom_text or self.text

    @property
    def changed(self) -> list[clauses.Clause]:
        """The required clauses that the hand-written text changes, in the order of the text."""
        return [clause for clause in clauses.REQUIRED if clause.key in self.changed_clauses]

    @property
    def changed_rules(self) -> list[federation.Requirement]:
        """The Federation's requirements that the election rules do not meet."""
        return [rule for rule in federation.REQUIRED if rule.key in self.changed_clauses]
