"""Which RoboCup tournaments a volunteer has been to.

``PastTournament`` is the site's list, kept by site admins. An answer is a list of
``{"name", "year", "role"}`` entries in a JSON column (``Person.past_tournaments``,
``VolunteerProfile.past_tournaments``): an entry carries its own name and year, so a volunteer
can add a tournament that is not on the list, and an answer outlives a change to the list.
"""

from django.core.validators import MinValueValidator
from django.db import models
from django.db.models.functions import Lower
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

#: The year of the first RoboCup.
FIRST_YEAR = 1997
NAME_LENGTH = 120


class PastTournament(models.Model):
    """One RoboCup tournament volunteers can say they have been to."""

    name = models.CharField(max_length=NAME_LENGTH)
    year = models.PositiveSmallIntegerField(validators=[MinValueValidator(FIRST_YEAR)])

    class Meta:
        app_label = "core"
        ordering = ["-year", "name"]
        constraints = [
            models.UniqueConstraint(
                Lower("name"),
                "year",
                name="core_past_tournament_uniq",
                violation_error_message=_("This tournament is already on the list."),
            )
        ]

    def __str__(self) -> str:
        return label(self.name, self.year)


class PastRole(models.TextChoices):
    """What somebody was at a past tournament."""

    PARTICIPANT = "participant", _("Participant")
    VOLUNTEER = "volunteer", _("Volunteer")
    ORGANIZER = "organizer", _("Organizer / committee")


#: The roles that count as experience of working at a tournament.
WORKED = frozenset({PastRole.VOLUNTEER, PastRole.ORGANIZER})


def same_key(name: str, year: int) -> tuple[int, str]:
    """What makes two entries the same tournament: names that differ only in case are one."""
    return year, name.lower()


def label(name: str, year: int) -> str:
    """The name with its year, which most names already carry."""
    return name if str(year) in name else f"{name} ({year})"


def newest_first(entries) -> list[dict]:
    return sorted(entries, key=lambda entry: (-entry["year"], entry["name"].casefold()))


def worked_at(entries) -> int:
    """How many tournaments they helped at, taking part not counted."""
    return sum(entry["role"] in WORKED for entry in entries)


def lines(entries) -> list[str]:
    """The answer in words, newest first, for the people who read an application."""
    return [
        f"{label(entry['name'], entry['year'])}: {PastRole(entry['role']).label}"
        for entry in newest_first(entries)
    ]


def offered() -> list[tuple[str, int]]:
    """``(name, year)`` of the site's list, without the years still to come."""
    return list(
        PastTournament.objects.filter(year__lte=timezone.localdate().year).values_list(
            "name", "year"
        )
    )
