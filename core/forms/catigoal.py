from django import forms
from django.utils.translation import gettext_lazy as _
from django_countries import countries

from core.forms import TIMEZONE_CHOICES, RegionPickerMixin, TimezoneField
from core.web.widgets import PickList


def _country_choices():
    """Read per request: the country names come in the reader's language."""
    return [("", _("— none (leave blank, flag for manual fix) —")), *countries]


class CatigoalImportForm(RegionPickerMixin, forms.Form):
    """Region picker limited to regions the user administers; clean_region re-verifies."""

    slug = forms.CharField(
        label=_("CatiGoal tournament code"),
        help_text=_("The code in the CatiGoal URL, e.g. RCJI25."),
    )
    region = forms.ChoiceField(label=_("Region"), widget=PickList(single=True, label=_("Region")))
    default_country = forms.ChoiceField(
        required=False,
        label=_("Default country"),
        choices=_country_choices,
        help_text=_("Applied to teams whose country can't be parsed from CatiGoal."),
        widget=PickList(single=True, rows=8, label=_("Default country")),
    )
    timezone = TimezoneField(
        required=False,
        label=_("Timezone"),
        choices=[("", _("— use CatiGoal's published timezone —")), *TIMEZONE_CHOICES],
        help_text=_("Override the tournament timezone (required if CatiGoal omits it)."),
    )
    points_win = forms.IntegerField(label=_("Points win"), initial=3, min_value=0)
    points_draw = forms.IntegerField(label=_("Points draw"), initial=1, min_value=0)
    points_loss = forms.IntegerField(label=_("Points loss"), initial=0, min_value=0)
    is_public = forms.BooleanField(
        required=False,
        label=_("Make tournament public"),
        help_text=_(
            "Public: anyone can view this tournament's schedule, standings "
            "and results without signing in. Private (default): visible only to you "
            "and people you add as members. You can change this later in tournament "
            "settings."
        ),
    )
    import_scores = forms.BooleanField(
        required=False,
        label=_("Import scores from CatiGoal"),
        help_text=_(
            "Bring in already-played results as completed matches (points "
            "recomputed from the scheme above). Off = import as empty fixtures to "
            "score here."
        ),
    )
    replace_imported = forms.BooleanField(
        required=False,
        label=_("Allow merging into a tournament that has non-CatiGoal matches"),
    )
