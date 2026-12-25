from django import forms

from core.concurrency import ModelForm, TokenFormMixin
from core.models import Team
from core.web.widgets import PickOne, team_league_group
from soccer.models import Match, Module
from soccer.models.module import normalize_mac


class _NumericStepperWidget(forms.NumberInput):
    """Number input carrying the class/inputmode hooks the +/- stepper JS enhances."""

    def build_attrs(self, base_attrs, extra_attrs=None):
        attrs = super().build_attrs(base_attrs, extra_attrs)
        attrs.setdefault("inputmode", "numeric")
        attrs.setdefault("min", "0")
        attrs["class"] = f"{attrs.get('class', '')} match-stepper-input".strip()
        return attrs


class MatchTeamsForm(forms.Form):
    """The Teams card's picks (blank: a side still waiting); ``soccer.services.match_teams``
    decides whether the match may take them."""

    home_team = forms.ModelChoiceField(
        queryset=Team.objects.none(),
        required=False,
        widget=PickOne("Home team"),
    )
    away_team = forms.ModelChoiceField(
        queryset=Team.objects.none(),
        required=False,
        widget=PickOne("Away team"),
    )
    version = forms.IntegerField(min_value=0)

    def __init__(self, *args, match, **kwargs):
        super().__init__(*args, **kwargs)
        teams = Team.objects.filter(league_id=match.stage.league_id)
        self.fields["home_team"].queryset = teams
        self.fields["away_team"].queryset = teams


class MatchResultForm(TokenFormMixin, forms.ModelForm):
    """Validation only: the view writes ``cleaned_data`` via a version-checked ``update()``.

    The shared edit token is the match version (``version``): a stale page is refused in
    ``clean`` and again by the conditional update, which holds no row lock. ``_post_clean`` is
    skipped so the instance stays unmutated; model invariants run against the full CAS payload
    (``match_writes.commit_result``) instead.
    """

    token_field = "version"

    forfeit_side = forms.ChoiceField(
        choices=[
            ("home", "Home forfeits (home 0 : away gets points_win)"),
            ("away", "Away forfeits (home gets points_win : away 0)"),
        ],
        required=False,
        widget=forms.RadioSelect,
    )
    # Only for a result awarded by hand; empty means "from the score".
    home_points = forms.IntegerField(
        required=False, min_value=0, widget=_NumericStepperWidget(), label="Home points"
    )
    away_points = forms.IntegerField(
        required=False, min_value=0, widget=_NumericStepperWidget(), label="Away points"
    )
    # The teams the comment is about: the committee starts a note from it only for these.
    comment_teams = forms.TypedMultipleChoiceField(
        coerce=int,
        required=False,
        widget=forms.CheckboxSelectMultiple(attrs={"class": "form-check-input"}),
        label="The comment is about",
    )

    class Meta:
        model = Match
        fields = ["home_goals", "away_goals", "status", "comment"]
        widgets = {
            "home_goals": _NumericStepperWidget(),
            "away_goals": _NumericStepperWidget(),
            "comment": forms.Textarea(attrs={"rows": 3, "maxlength": 2000}),
            "status": PickOne("Status"),
        }

    def __init__(self, *args, strict_choices=True, **kwargs):
        super().__init__(*args, **kwargs)
        instance = self.instance
        # A keep_mine retry leaves the state machine to shadow validation.
        allowed = (
            Match.allowed_next_statuses(instance.status) if strict_choices else set(Match.Status)
        )
        allowed -= {Match.Status.WITHDRAWN_FORFEIT}
        self.fields["status"].choices = [(s.value, s.label) for s in Match.Status if s in allowed]
        self.fields["home_goals"].required = False
        self.fields["away_goals"].required = False
        sides = (
            (instance.home_team, instance.comment_about_home),
            (instance.away_team, instance.comment_about_away),
        )
        self.fields["comment_teams"].choices = [(t.pk, t.name) for t, _ in sides if t]
        self.fields["comment_teams"].initial = [t.pk for t, marked in sides if t and marked]
        self._seed_awarded_points(instance)

    def _seed_awarded_points(self, instance):
        """Show points that were awarded by hand, so a later edit does not reset them."""
        if (
            instance.status != Match.Status.COMPLETED
            or instance.home_goals is None
            or instance.away_goals is None
            or instance.home_points is None
            or instance.away_points is None
        ):
            return
        auto = Match.auto_points_for(
            instance.home_goals, instance.away_goals, instance.stage.league.scoring()
        )
        if (instance.home_points, instance.away_points) != auto:
            self.fields["home_points"].initial = instance.home_points
            self.fields["away_points"].initial = instance.away_points

    def _post_clean(self):
        pass

    def save(self, commit=True):
        raise NotImplementedError("MatchResultForm is written by a compare-and-swap update().")

    def clean(self):
        cleaned = super().clean()
        status = cleaned.get("status")
        if status in (Match.Status.COMPLETED, Match.Status.FORFEITED):
            for field in ("home_goals", "away_goals"):
                if cleaned.get(field) is None:
                    self.add_error(field, "Required for this status.")
            if not (self.instance.home_team_id and self.instance.away_team_id):
                self.add_error("status", "Set both teams first.")
        if (cleaned.get("home_points") is None) != (cleaned.get("away_points") is None):
            self.add_error("home_points", "Enter both points, or leave both empty.")
        if status != Match.Status.COMPLETED:
            cleaned["home_points"] = cleaned["away_points"] = None
        if status == Match.Status.FORFEITED and not cleaned.get("forfeit_side"):
            self.add_error("forfeit_side", "Choose which team forfeited.")
        if status in (Match.Status.SCHEDULED, Match.Status.CANCELLED):
            cleaned["home_goals"] = None
            cleaned["away_goals"] = None
        if cleaned.get("comment") is not None:
            cleaned["comment"] = cleaned["comment"].strip()
        return cleaned


class ModuleForm(ModelForm):
    DUPLICATE_MAC_ERROR = "This MAC is already registered for this tournament."

    class Meta:
        model = Module
        fields = ["mac_address", "team", "label"]
        widgets = {
            "team": PickOne("Team", group_by=team_league_group),
        }

    def __init__(self, *args, tournament=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.tournament = tournament or (
            self.instance.tournament if self.instance.tournament_id else None
        )
        # Hook for static/js/mac_scanner.js; inert on pages that do not load it.
        self.fields["mac_address"].widget.attrs["data-mac-scan"] = True
        team = self.fields["team"]
        team.required = False
        team.empty_label = "No team"
        team.label = "Team"
        self.fields["label"].label = "Label or robot number"
        self.fields["mac_address"].label = "MAC address"
        teams = Team.objects.select_related("league").order_by("league__name", "name")
        team.queryset = (
            teams.filter(league__tournament=self.tournament) if self.tournament else teams.none()
        )

    def clean_mac_address(self):
        # The Upper("mac_address") functional unique constraint is invisible to
        # ModelForm.validate_unique, so check duplicates here.
        mac = normalize_mac(self.cleaned_data["mac_address"])
        if self.tournament is not None:
            duplicates = Module.objects.filter(tournament=self.tournament, mac_address=mac)
            if self.instance.pk:
                duplicates = duplicates.exclude(pk=self.instance.pk)
            if duplicates.exists():
                raise forms.ValidationError(self.DUPLICATE_MAC_ERROR)
        return mac
