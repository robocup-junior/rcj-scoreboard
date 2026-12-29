"""The texts of the volunteer form that organizers changed (glossary "Volunteer application")."""

from django.db import models
from django.utils.translation import gettext_lazy as _

FORM_TEXT_MAX = 4000


class FormText(models.Model):
    """One text of a tournament's volunteer form in the organizers' own words. The form shows its
    built-in wording for every text without a row here. ``core.forms.form_texts`` knows the keys."""

    tournament = models.ForeignKey(
        "core.Tournament", on_delete=models.CASCADE, related_name="form_texts"
    )
    key = models.CharField(max_length=60)
    text = models.TextField(_("Text"), max_length=FORM_TEXT_MAX)
    translations = models.JSONField(default=dict, blank=True, editable=False)

    class Meta:
        ordering = ["key"]
        constraints = [
            models.UniqueConstraint(
                fields=["tournament", "key"], name="core_formtext_tournament_key_uniq"
            )
        ]

    def __str__(self):
        return self.key
