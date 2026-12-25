import re

from django.core.exceptions import ValidationError
from django.core.validators import RegexValidator
from django.db import models
from django.db.models.functions import Upper

from core.models import Team, Tournament
from core.models.guards import foreign_errors

_MAC_SEPARATOR_RE = re.compile(r"[:\-.\s]")
MAC_PATTERN = r"^([0-9A-F]{2}:){5}[0-9A-F]{2}$"


def normalize_mac(raw: str) -> str:
    """``AA:BB:..`` for 12 hex digits with common separators; else stripped/upper for the validator.

    Hex is never harvested out of surrounding junk.
    """
    stripped = raw.strip().upper()
    candidate = _MAC_SEPARATOR_RE.sub("", stripped)
    if re.fullmatch(r"[0-9A-F]{12}", candidate):
        return ":".join(candidate[i : i + 2] for i in range(0, 12, 2))
    return stripped


class Module(models.Model):
    """A hardware module identified by MAC, tournament-scoped, held by at most one robot."""

    tournament = models.ForeignKey(
        Tournament, on_delete=models.CASCADE, related_name="inspection_modules"
    )
    mac_address = models.CharField(
        max_length=17,
        validators=[
            RegexValidator(MAC_PATTERN, "Enter a valid MAC address (e.g. A1:B2:C3:D4:E5:F6).")
        ],
    )
    label = models.CharField("Label / robot number", max_length=100, blank=True)
    robot = models.ForeignKey(
        "inspection.Robot", on_delete=models.SET_NULL, null=True, blank=True, related_name="modules"
    )
    team = models.ForeignKey(
        Team, on_delete=models.SET_NULL, null=True, blank=True, related_name="modules"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["tournament", "mac_address"]
        constraints = [
            models.UniqueConstraint(
                "tournament", Upper("mac_address"), name="soccer_module_tournament_mac_ci_uniq"
            )
        ]

    def __str__(self):
        return f"{self.mac_address} ({self.label})" if self.label else self.mac_address

    def save(self, *args, **kwargs):
        if self.mac_address:
            self.mac_address = normalize_mac(self.mac_address)
        # save() skips validation; fail loudly on programmatic writes too.
        self._meta.get_field("mac_address").run_validators(self.mac_address)
        self.clean()
        super().save(*args, **kwargs)

    def clean(self):
        if errors := foreign_errors(
            self,
            robot="Robot belongs to a different tournament than this module.",
            team="Team belongs to a different tournament than this module.",
        ):
            raise ValidationError(errors)
