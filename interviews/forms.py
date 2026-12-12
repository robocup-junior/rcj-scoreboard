"""The forms of the organizer pages: the General tab of the interview and template editors, and
the manual assignment of interviewers."""

from django import forms

from core.models import League, Team, User
from core.web.widgets import PickList
from documents.models import ScoringGraph
from inspection.nav import HUB_SPORTS
from interviews.models import SETTING_FIELDS, Interview, InterviewTemplate

LABELS = {
    "name": "Name",
    "description": "Description",
    "interviewers_per_team": "Interviewers per team",
    "duration_minutes": "Length (minutes)",
    "teams_per_interview": "Teams per interview",
    "mix_leagues": "Mix leagues",
    "buffer_before_minutes": "Buffer before a match or run (minutes)",
    "buffer_after_minutes": "Buffer after the interview (minutes)",
    "counts_toward_ranking": "Counts toward the ranking",
}
HELP = {
    "description": "What interviewers read above the rubric.",
    "interviewers_per_team": "How many interviewers score each team (1 to 10). Assign fills "
    "each team up to this number.",
    "teams_per_interview": "1 to 4. With 2 or more, the teams talk to each other; each team "
    "is still scored on its own.",
    "mix_leagues": "One interview may hold teams of several leagues of the same sport.",
    "buffer_before_minutes": "Free time the team keeps before a match or run. The Schedule tab "
    "keeps it clear.",
    "buffer_after_minutes": "Free time after the interview before the team's next match or "
    "run. The Schedule tab keeps it clear.",
}


class _SettingsForm(forms.ModelForm):
    """Name, description and the settings: the General tab of an editor."""

    def ordered_fields(self):
        return [self[name] for name in self.Meta.fields]

    def clean_name(self):
        name = " ".join(self.cleaned_data["name"].split())
        if not name:
            raise forms.ValidationError("Give it a name.")
        return name


def name_taken(league, name, *, exclude_pk=None) -> bool:
    """Whether ``league`` already has an interview called ``name`` (any case)."""
    return (
        Interview.objects.filter(league=league, name__iexact=name).exclude(pk=exclude_pk).exists()
    )


class InterviewForm(_SettingsForm):
    class Meta:
        model = Interview
        fields = ("name", "description", *SETTING_FIELDS, "scoring_graph")
        labels = LABELS
        help_texts = HELP
        widgets = {"description": forms.Textarea(attrs={"rows": 4})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        graph = self.fields["scoring_graph"]
        graph.queryset = ScoringGraph.objects.filter(
            tournament=self.instance.league.tournament,
            kind=ScoringGraph.Kind.INTERVIEW,
            archived=False,
        )
        graph.label = "Scoring graph"
        graph.widget.attrs["class"] = "form-select"
        graph.empty_label = "Bundled (trimmed average)"
        graph.help_text = "How the interviewers' scores give the interview's points."

    def clean_name(self):
        name = super().clean_name()
        league = self.instance.league
        if name_taken(league, name, exclude_pk=self.instance.pk):
            raise forms.ValidationError(f"{league.abbrev} already has an interview called {name}.")
        return name


class TemplateForm(_SettingsForm):
    """A template's General tab. ``audiences``: the "For" choices the caller may file under."""

    class Meta:
        model = InterviewTemplate
        fields = ("name", "audience", "description", *SETTING_FIELDS)
        labels = LABELS
        help_texts = {
            **HELP,
            "audience": "Offered when adding an interview to a league of this sport.",
        }
        widgets = {
            "description": forms.Textarea(attrs={"rows": 4}),
            "audience": PickList(single=True, label="For"),
        }

    def __init__(self, *args, audiences, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["audience"].choices = audiences


def audience_choices(sports) -> list[tuple[str, str]]:
    """ "Everyone" and the interview sports; only ``sports`` when given (a committee files under
    its own sports; everyone's templates are the hosts', as for document templates)."""
    everyone = [("", "Everyone")] if sports is None else []
    return everyone + [
        (sport.value, sport.label) for sport in HUB_SPORTS if sports is None or sport in sports
    ]


class AssignForm(forms.Form):
    """Assign ticked interviewers to ticked teams of one interview's league."""

    # One group around every row: its heading tick is "Select all" (ticks the rows a search shows).
    interviewer = forms.ModelMultipleChoiceField(
        queryset=User.objects.none(),
        widget=PickList(
            rows=6,
            noun="interviewers selected",
            popover="Interviewers",
            empty="none",
            submit=False,
            group_by=lambda _user: "Select all interviewers",
        ),
        label="Interviewers",
    )
    team = forms.ModelMultipleChoiceField(
        queryset=Team.objects.none(),
        widget=PickList(
            rows=6,
            noun="teams selected",
            popover="Teams",
            empty="none",
            submit=False,
            group_by=lambda _team: "Select all teams",
        ),
        label="Teams",
    )

    def __init__(self, *args, league: League, interviewers, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["interviewer"].queryset = User.objects.filter(
            pk__in=[user.pk for user in interviewers]
        ).order_by("first_name", "last_name", "email")
        self.fields["interviewer"].label_from_instance = lambda u: u.get_full_name() or u.email
        self.fields["team"].queryset = league.teams.order_by("name")
