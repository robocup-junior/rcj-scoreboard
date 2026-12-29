"""The field that asks which RoboCup tournaments somebody has been to.

Every tournament is a ``<select>`` of the same name whose options carry role, year and name, so
the answer is an ordinary multi-value list: a draft or an unconfirmed application stores and
restores it as it was posted, whatever happens to the site's list in between.
"""

from itertools import groupby

from django import forms
from django.core.exceptions import ValidationError
from django.utils import timezone
from django.utils.translation import gettext, gettext_lazy

from core.people.past_tournaments import (
    FIRST_YEAR,
    NAME_LENGTH,
    PastRole,
    label,
    newest_first,
    offered,
    same_key,
)

MAX_ENTRIES = 200


def _role_labels() -> list[tuple[str, str]]:
    return [
        (PastRole.PARTICIPANT.value, gettext("Participant")),
        (PastRole.VOLUNTEER.value, gettext("Volunteer")),
        (PastRole.ORGANIZER.value, gettext("Organizer / committee")),
    ]


def _key(entry) -> tuple[int, str]:
    return same_key(entry["name"], entry["year"])


def _parse(value: str) -> dict | None:
    """``"role|year|name"`` as an entry; None for anything the page does not send."""
    role, _, rest = value.partition("|")
    year, _, name = rest.partition("|")
    name = " ".join(name.split())
    if role not in PastRole.values or not (year.isascii() and year.isdigit() and len(year) == 4):
        return None
    if not name or len(name) > NAME_LENGTH:
        return None
    return {"name": name, "year": int(year), "role": role}


class PastTournamentsWidget(forms.Widget):
    template_name = "widgets/past_tournaments.html"
    use_fieldset = True

    def value_from_datadict(self, data, files, name):
        """The chosen entries, and the row for a tournament that is not on the list as typed."""
        chosen = data.getlist(name) if hasattr(data, "getlist") else data.get(name) or []
        return {
            "entries": [entry for entry in map(_parse, chosen) if entry],
            "own": {
                part: (data.get(f"{name}_{part}") or "").strip()
                for part in ("name", "year", "role")
            },
        }

    def value_omitted_from_data(self, data, files, name):
        return name not in data and f"{name}_name" not in data

    def id_for_label(self, id_):
        return ""

    def get_context(self, name, value, attrs):
        context = super().get_context(name, None, attrs)
        posted = isinstance(value, dict)
        entries = value["entries"] if posted else value or []
        roles = _role_labels()
        rows = {same_key(title, year): (title, year, "") for title, year in offered()}
        for entry in entries:
            title = rows.get(_key(entry), (entry["name"],))[0]
            rows[_key(entry)] = (title, entry["year"], entry["role"])
        ordered = sorted(rows.values(), key=lambda row: (-row[1], row[0].casefold()))
        context["widget"].update(
            years=[
                {
                    "year": year,
                    "rows": [
                        {"name": title, "label": label(title, year), "role": role}
                        for title, _, role in group
                    ],
                }
                for year, group in groupby(ordered, key=lambda row: row[1])
            ],
            roles=roles,
            own=value["own"] if posted else {},
            first_year=FIRST_YEAR,
            this_year=timezone.localdate().year,
            name_length=NAME_LENGTH,
        )
        return context


class PastTournamentsField(forms.Field):
    widget = PastTournamentsWidget

    def __init__(self, **kwargs):
        kwargs.setdefault("required", False)
        kwargs.setdefault("label", gettext_lazy("RoboCup tournaments you have been to"))
        kwargs.setdefault(
            "help_text",
            gettext_lazy("Choose what you were at each one. Leave the others on “Off”."),
        )
        super().__init__(**kwargs)

    def clean(self, value):
        value = value or {"entries": [], "own": {}}
        entries = {_key(entry): entry for entry in value["entries"]}
        own = self._own(value["own"])
        if own:
            entries[_key(own)] = own
        if len(entries) > MAX_ENTRIES:
            raise ValidationError(
                gettext("You can list %(max)s tournaments at most.") % {"max": MAX_ENTRIES}
            )
        return newest_first(entries.values())

    def _own(self, own) -> dict | None:
        name = " ".join(own.get("name", "").split())
        year = own.get("year", "")
        if not name and not year:
            return None
        if not name:
            raise ValidationError(gettext("Enter the name of the tournament you want to add."))
        if len(name) > NAME_LENGTH:
            raise ValidationError(
                gettext("The name of a tournament can have %(max)s characters at most.")
                % {"max": NAME_LENGTH}
            )
        this_year = timezone.localdate().year
        if not (year.isascii() and year.isdigit() and FIRST_YEAR <= int(year) <= this_year):
            raise ValidationError(
                gettext("Enter the year of the tournament, from %(first)s to %(last)s.")
                % {"first": FIRST_YEAR, "last": this_year}
            )
        role = own.get("role") or PastRole.PARTICIPANT.value
        if role not in PastRole.values:
            raise ValidationError(
                gettext("Choose what you were at the tournament you want to add.")
            )
        return {"name": name, "year": int(year), "role": role}

    def has_changed(self, initial, data):
        try:
            if isinstance(initial, dict):  # a saved draft keeps the answer as it was posted
                initial = self.clean(initial)
            return self.clean(data) != newest_first(initial or [])
        except ValidationError:
            return True
