from django import forms

from core.concurrency import ModelForm, TokenFormMixin
from core.models import Team
from core.web.widgets import PickList, team_league_group
from soccer.models import Match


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
        widget=PickList(single=True, label="Home team"),
    )
    away_team = forms.ModelChoiceField(
        queryset=Team.objects.none(),
        required=False,
        widget=PickList(single=True, label="Away team"),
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
    (``shadow_validate_match_payload``) instead.
    """

    token_field = "version"

    forfeit_side = forms.ChoiceField(required=False, widget=forms.RadioSelect)
    # Only for a result awarded by hand; empty means "from the score" (#433).
    home_points = forms.IntegerField(
        required=False, min_value=0, widget=_NumericStepperWidget(), label="Home points"
    )
    away_points = forms.IntegerField(
        required=False, min_value=0, widget=_NumericStepperWidget(), label="Away points"
    )
    # The teams the comment is about: the committee starts a note from it only for these (#141).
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
            "status": PickList(single=True, label="Status"),
        }

    def __init__(self, *args, strict_choices=True, **kwargs):
        super().__init__(*args, **kwargs)
        instance = self.instance
        self.keep_mine = not strict_choices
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
        self._name_sides(instance)
        #: A score came with status Scheduled and nobody has said yet what to do with it.
        self.typed_score_unanswered = False
        #: The goals the form filled in for a forfeit saved with both goal boxes empty.
        self.forfeit_goals_filled = None
        #: A saved forfeit score was turned round for the other forfeiting team.
        self.forfeit_goals_swapped = False

    def _name_sides(self, instance):
        """Say which team each goal box and forfeit choice is about."""
        for side, label, name in (
            ("home", "Home", instance.home_label),
            ("away", "Away", instance.away_label),
        ):
            self.fields[f"{side}_goals"].widget.attrs["aria-label"] = f"{label} goals for {name}"
        win = instance.stage.league.scoring().points_win
        points = f"{win} point" if win == 1 else f"{win} points"
        home = instance.home_team.name if instance.home_team else "Home"
        away = instance.away_team.name if instance.away_team else "Away"
        self.fields["forfeit_side"].choices = [
            ("home", f"{home} forfeits: {away} gets {points}, {home} 0"),
            ("away", f"{away} forfeits: {home} gets {points}, {away} 0"),
        ]
        goals = instance.stage.league.scoring().forfeit_goals
        self.fields["forfeit_side"].help_text = (
            "This league has no forfeit score in its settings: type the goals."
            if goals is None
            else f"Leave both goal boxes empty to save the league's forfeit score: {goals}:0 "
            "for the team that did not forfeit."
        )

    def _fill_forfeit_goals(self, cleaned):
        """A forfeit gets the league's forfeit score (its goals for the team that did not
        forfeit, 0 for the other) when both goal boxes are empty, or when a saved forfeit holds
        that score and now the other team is the one that forfeited. A league without the
        setting fills nothing, and goals typed differently are kept."""
        side = cleaned.get("forfeit_side")
        goals = self.instance.stage.league.scoring().forfeit_goals
        if goals is None or not side or "home_goals" in self.errors or "away_goals" in self.errors:
            return
        score = (0, goals) if side == "home" else (goals, 0)
        typed = (cleaned.get("home_goals"), cleaned.get("away_goals"))
        stored = (self.instance.home_goals, self.instance.away_goals)
        if typed == (None, None):
            self.forfeit_goals_filled = goals
        elif (
            self.instance.status == Match.Status.FORFEITED
            and typed == score[::-1]
            and typed != score
            and self._is_saved_score_of_other_side(side, typed, stored, score)
        ):
            self.forfeit_goals_swapped = True
        else:
            return
        cleaned["home_goals"], cleaned["away_goals"] = score

    def _is_saved_score_of_other_side(self, side, typed, stored, score):
        """Whether ``typed`` is a saved forfeit score as the page showed it, not typed now.
        The points say which team the saved forfeit was: the goals may have been typed the
        wrong way round. On "Keep mine" someone else may have swapped the row meanwhile."""
        points = (self.instance.home_points, self.instance.away_points)
        if None in points or points[0] == points[1]:
            return False
        same_side = (points[0] < points[1]) == (side == "home")
        if same_side:
            return self.keep_mine and stored == score
        return stored == typed

    def _seed_awarded_points(self, instance):
        """Show points that were awarded by hand, so a later edit does not reset them (#433)."""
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
        # The two buttons of the typed-score question say which status they save: that
        # status counts, whatever the status field was changed to beside them.
        answered = {"complete": Match.Status.COMPLETED, "discard": Match.Status.SCHEDULED}.get(
            self.data.get("typed_score")
        )
        offered = dict(self.fields["status"].choices)
        if answered in offered:
            status = cleaned["status"] = answered
            # A form shown again (the goal-cap question, an error) shows what will be
            # saved, and its resend carries the answer in the status itself.
            self.data = self.data.copy()
            self.data[self.add_prefix("status")] = answered.value
        elif (
            status == Match.Status.SCHEDULED
            and (cleaned.get("home_goals"), cleaned.get("away_goals")) != (None, None)
            and Match.Status.COMPLETED in offered
        ):
            # A scheduled match keeps no score: never drop a typed one without asking.
            self.typed_score_unanswered = True
        if status == Match.Status.FORFEITED:
            self._fill_forfeit_goals(cleaned)
        if status in (Match.Status.COMPLETED, Match.Status.FORFEITED):
            for field in ("home_goals", "away_goals"):
                if cleaned.get(field) is None:
                    self.add_error(field, "Required for this status.")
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
        from soccer.models import Module

        model = Module
        fields = ["mac_address", "team", "label"]
        widgets = {
            "team": PickList(single=True, group_by=team_league_group, label="Team"),
        }

    def __init__(self, *args, tournament=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.tournament = tournament or (
            self.instance.tournament if self.instance.tournament_id else None
        )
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
        from soccer.models import Module
        from soccer.modules import normalize_mac

        mac = normalize_mac(self.cleaned_data["mac_address"])
        if self.tournament is not None:
            duplicates = Module.objects.filter(tournament=self.tournament, mac_address=mac)
            if self.instance.pk:
                duplicates = duplicates.exclude(pk=self.instance.pk)
            if duplicates.exists():
                raise forms.ValidationError(self.DUPLICATE_MAC_ERROR)
        return mac
