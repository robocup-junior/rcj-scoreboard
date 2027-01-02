"""Organizations (schools) and the RCJ regions of a team or referee (#382).

A team or referee can belong to several organizations, stored as a list of names on the
row; the regions are codes from ``core.regions``, the first being the home region. Conflicts of interest are derived from
these values when read, so nothing here is a rule: it only cleans, compares and shows.
"""

import unicodedata

from django import forms
from django.core.exceptions import ValidationError
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from core.regions import REGIONS, region_choices
from core.web.widgets import PickList

MAX_ORGANIZATIONS = 10
ORGANIZATION_MAX_LENGTH = 120
ORGANIZATIONS_HELP = gettext_lazy(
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
        raise ValidationError(_("Enter a list of organization names."))
    if len(value) > MAX_ORGANIZATIONS:
        raise ValidationError(_("At most %(max)s organizations.") % {"max": MAX_ORGANIZATIONS})
    for item in value:
        if not item.strip():
            raise ValidationError(_("Organization names cannot be blank."))
        if len(item) > ORGANIZATION_MAX_LENGTH:
            raise ValidationError(
                _("%(name)s... is too long (max %(max)s characters).")
                % {"name": repr(item[:30]), "max": ORGANIZATION_MAX_LENGTH}
            )


class OrganizationsField(forms.Field):
    """One text box holding several names separated by ``;``; cleans to a list."""

    widget = forms.TextInput

    def __init__(self, **kwargs):
        kwargs.setdefault("required", False)
        kwargs.setdefault("label", gettext_lazy("Organizations / schools"))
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


MAX_REGIONS = 5


def region_name(slug: str) -> str:
    """As the reader sees it; imports and requests keep the English name."""
    if slug not in REGIONS:
        return ""
    name = REGIONS[slug].name
    return _(name)


def normalize_regions(values) -> list[str]:
    """Region codes without blanks or repeats, in the order given (the first is home)."""
    seen: set[str] = set()
    codes: list[str] = []
    for value in values or ():
        code = str(value).strip()
        if code and code not in seen:
            seen.add(code)
            codes.append(code)
    return codes


def validate_regions(value) -> None:
    """Model validator: a list of at most ``MAX_REGIONS`` distinct codes from ``core.regions``."""
    if not isinstance(value, list):
        raise ValidationError(_("Regions must be a list."))
    if len(value) > MAX_REGIONS:
        raise ValidationError(_("At most %(max)s regions.") % {"max": MAX_REGIONS})
    for code in value:
        if not isinstance(code, str) or code not in REGIONS:
            raise ValidationError(_("Not an RCJ region: %(code)s.") % {"code": repr(code)})
    if len(set(value)) != len(value):
        raise ValidationError(_("Each region can be listed once."))


def home_region(regions) -> str:
    """The first listed region (the one used for grouping and counting), or ``""``."""
    return regions[0] if regions else ""


def regions_overlap(a, b) -> bool:
    """Whether two region lists share any region (the basis of conflict checks)."""
    return bool(set(a or ()) & set(b or ()))


def regions_text(regions) -> str:
    """Region names, comma-joined with the home region first."""
    return ", ".join(region_name(code) or code for code in regions or ())


def parse_regions(text: str) -> list[str]:
    """``;`` separated region codes or names (the first is home) as codes; ``ValueError``
    naming the first unknown one. Blank parts and repeats are dropped."""
    parts = text.replace("\n", ";").split(";")
    return normalize_regions(parse_region(part) for part in parts if part.strip())


def add_regions_fields(form, instance_regions) -> None:
    """Add the "Home region" select and the "Other regions" multi-select to a model form.

    Together they stand for the one list field ``regions``; the form's ``clean`` calls
    :func:`clean_regions_fields` to combine them."""
    choices = [(slug, name) for slug, name in region_choices() if slug]
    form.fields["home_region"] = forms.ChoiceField(
        required=False,
        label=_("Home region"),
        choices=[("", _("No home region")), *choices],
        widget=PickList(single=True, rows=6, label=_("Home region")),
        initial=home_region(instance_regions),
        help_text=_("Used for grouping and counting. Staff only."),
    )
    form.fields["other_regions"] = forms.MultipleChoiceField(
        required=False,
        label=_("Other regions"),
        choices=choices,
        initial=list(instance_regions[1:]),
        widget=PickList(rows=6),
        help_text=_("Optional. Tick any number; at most %(max)s regions in all.")
        % {"max": MAX_REGIONS},
    )


def clean_regions_fields(form) -> list[str]:
    """The combined list (home first), with errors added to the right field."""
    data = form.cleaned_data
    home = data.get("home_region", "")
    others = list(data.get("other_regions") or [])
    # An invalid home region already has its own error; don't add a second one on top.
    if others and not home and "home_region" not in form.errors:
        form.add_error("home_region", _("Choose a home region first."))
    regions = normalize_regions([home, *others])
    try:
        validate_regions(regions)
    except ValidationError as exc:
        form.add_error("other_regions", exc)
    return regions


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
    "MAX_REGIONS",
    "OrganizationsField",  # not translated
    "add_regions_fields",
    "clean_organization",
    "clean_regions_fields",
    "home_region",
    "name_key",
    "normalize_organizations",
    "normalize_regions",
    "organization_keys",
    "parse_region",
    "parse_regions",
    "region_choices",
    "region_name",
    "regions_overlap",
    "regions_text",
    "split_organizations",
    "validate_organizations",
    "validate_regions",
]
