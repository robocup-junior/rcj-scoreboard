"""Organizations (schools) and the RCJ region of a team or referee (#382).

A team or referee can belong to several organizations, stored as a list of names on the
row; the region is one code from ``core.regions``. Conflicts of interest are derived from
these values when read, so nothing here is a rule: it only cleans, compares and shows.
"""

import unicodedata

from django import forms
from django.core.exceptions import ValidationError

from core.regions import REGIONS, region_choices

MAX_ORGANIZATIONS = 10
ORGANIZATION_MAX_LENGTH = 120
ORGANIZATIONS_HELP = (
    "Schools or clubs, separated by semicolons. Matching ignores case and extra spaces."
)


def name_key(value: str) -> str:
    """Case-, whitespace- and Unicode-form-insensitive match key. Accents are kept (Wéber is
    not Weber), but a decomposed "ü" (u + U+0308, as some macOS exports write it) is "ü"."""
    return " ".join(unicodedata.normalize("NFC", value).split()).casefold()


def clean_organization(value: str) -> str:
    """One name as stored: NFC, single spaces, no edge whitespace."""
    return " ".join(unicodedata.normalize("NFC", value).split())


def normalize_organizations(values) -> list[str]:
    """Cleaned names without blanks or repeats (by match key), in the order given."""
    seen: set[str] = set()
    names: list[str] = []
    for value in values or ():
        name = clean_organization(str(value))
        key = name_key(name)
        if key and key not in seen:
            seen.add(key)
            names.append(name)
    return names


def split_organizations(text: str) -> list[str]:
    """``;`` or line separated names, cleaned."""
    return normalize_organizations(text.replace("\n", ";").replace("\r", ";").split(";"))


def organization_keys(values) -> frozenset[str]:
    """Match keys of a stored list; blank names never match."""
    return frozenset(key for key in map(name_key, values or ()) if key)


def validate_organizations(value) -> None:
    """Model validator: a list of at most ``MAX_ORGANIZATIONS`` non-blank short names."""
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValidationError("Enter a list of organization names.")
    if len(value) > MAX_ORGANIZATIONS:
        raise ValidationError(f"At most {MAX_ORGANIZATIONS} organizations.")
    for item in value:
        if not item.strip():
            raise ValidationError("Organization names cannot be blank.")
        if len(item) > ORGANIZATION_MAX_LENGTH:
            raise ValidationError(
                f"{item[:30]!r}... is too long (max {ORGANIZATION_MAX_LENGTH} characters)."
            )


class OrganizationsField(forms.Field):
    """One text box holding several names separated by ``;``; cleans to a list."""

    widget = forms.TextInput

    def __init__(self, **kwargs):
        kwargs.setdefault("required", False)
        kwargs.setdefault("label", "Organizations / schools")
        kwargs.setdefault("help_text", ORGANIZATIONS_HELP)
        super().__init__(**kwargs)

    def prepare_value(self, value):
        if isinstance(value, (list, tuple)):
            return "; ".join(value)
        return value

    def to_python(self, value):
        if value in (None, ""):
            return []
        if isinstance(value, (list, tuple)):
            return normalize_organizations(value)
        return split_organizations(str(value))

    def validate(self, value):
        super().validate(value)
        validate_organizations(value)


def region_name(slug: str) -> str:
    return REGIONS[slug].name if slug in REGIONS else ""


def parse_region(text: str) -> str:
    """The region slug for a code (``new-zealand``) or a name (``New Zealand``), ignoring
    case, spacing and ``-`` / ``_``; ``ValueError`` for anything else. Blank is ``""``."""
    key = _region_key(text)
    if not key:
        return ""
    for region in REGIONS.values():
        if key in (_region_key(region.slug), _region_key(region.name)):
            return region.slug
    raise ValueError(text)


def _region_key(text: str) -> str:
    return name_key(text).replace("-", " ").replace("_", " ")


__all__ = [
    "MAX_ORGANIZATIONS",
    "OrganizationsField",
    "clean_organization",
    "name_key",
    "normalize_organizations",
    "organization_keys",
    "parse_region",
    "region_choices",
    "region_name",
    "split_organizations",
    "validate_organizations",
]
