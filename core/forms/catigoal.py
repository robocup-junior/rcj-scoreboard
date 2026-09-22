from django import forms
from django_countries import countries

from core.forms import TIMEZONE_CHOICES
from core.models import Region
from core.scopes import can_create_tournament_in_region


class CatigoalImportForm(forms.Form):
    """Region-level form to import a CatiGoal tournament. The region picker
    is scoped to the regions the user administers (mirrors
    TournamentCreateForm); clean_region re-verifies the choice."""

    slug = forms.CharField(
        label="CatiGoal tournament code",
        help_text="The code in the CatiGoal URL, e.g. RCJI25.",
    )
    region = forms.ModelChoiceField(queryset=Region.objects.none())
    default_country = forms.ChoiceField(
        required=False,
        choices=[("", "— none (leave blank, flag for manual fix) —"), *countries],
        help_text="Applied to teams whose country can't be parsed from CatiGoal.",
    )
    timezone = forms.ChoiceField(
        required=False,
        choices=[("", "— use CatiGoal's published timezone —"), *TIMEZONE_CHOICES],
        help_text="Override the tournament timezone (required if CatiGoal omits it).",
    )
    points_win = forms.IntegerField(initial=3, min_value=0)
    points_draw = forms.IntegerField(initial=1, min_value=0)
    points_loss = forms.IntegerField(initial=0, min_value=0)
    is_public = forms.BooleanField(
        required=False,
        initial=False,
        label="Make tournament public",
        help_text="Public: anyone can view this tournament's schedule, standings "
        "and results without logging in. Private (default): visible only to you "
        "and people you add as members. You can change this later in tournament "
        "settings.",
    )
    import_scores = forms.BooleanField(
        required=False,
        initial=False,
        label="Import scores from CatiGoal",
        help_text="Bring in already-played results as completed matches (points "
        "recomputed from the scheme above). Off = import as empty fixtures to "
        "score here.",
    )
    replace_imported = forms.BooleanField(
        required=False,
        initial=False,
        label="Allow merging into a tournament that has non-CatiGoal matches",
    )

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._user = user
        if user is None or not user.is_authenticated:
            self.fields["region"].queryset = Region.objects.none()
        elif user.is_superuser:
            self.fields["region"].queryset = Region.objects.all().order_by("name")
        else:
            self.fields["region"].queryset = (
                Region.objects.filter(admins__user=user).order_by("name").distinct()
            )

    def clean_region(self):
        region = self.cleaned_data["region"]
        if not can_create_tournament_in_region(self._user, region):
            raise forms.ValidationError("You are not a region admin of the selected region.")
        return region
