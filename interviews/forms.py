"""The forms of the organizer pages: the General tab of the interview and template editors, and
the manual assignment of interviewers."""

from django import forms
from django.utils.translation import gettext, pgettext_lazy
from django.utils.translation import gettext_lazy as _

from core.concurrency import ModelForm
from core.models import League, Team, User
from core.web.widgets import PickList
from inspection.nav import HUB_SPORTS
from interviews.models import SETTING_FIELDS, Interview, InterviewTemplate

LABELS = {
    "name": _("Name"),
    "description": _("Description"),
    "interviewers_per_team": _("Interviewers per team"),
    "duration_minutes": _("Length (minutes)"),
    "teams_per_interview": _("Teams per interview"),
    "mix_leagues": _("Mix leagues"),
    "buffer_before_minutes": _("Buffer before a match or run (minutes)"),
    "buffer_after_minutes": _("Buffer after the interview (minutes)"),
    "counts_toward_ranking": _("Counts toward the ranking"),
}
HELP = {
    "description": _("What interviewers read above the rubric."),
    "interviewers_per_team": _(
        "How many interviewers score each team (1 to 10). Assign fills each team up to this number."
    ),
    "teams_per_interview": _(
        "1 to 4. With 2 or more, the teams talk to each other; each team is still scored on its own."
    ),
    "mix_leagues": _("One interview may hold teams of several leagues of the same sport."),
    "buffer_before_minutes": _(
        "Free time the team keeps before a match or run. The Schedule tab keeps it clear."
    ),
    "buffer_after_minutes": _(
        "Free time after the interview before the team's next match or run. "
        "The Schedule tab keeps it clear."
    ),
}


class _SettingsForm(ModelForm):
    """Name, description and the settings: the General tab of an editor."""

    token_extra_fields = ("rubric",)

    def ordered_fields(self):
        return [self[name] for name in self.Meta.fields]

    def clean_name(self):
        name = " ".join(self.cleaned_data["name"].split())
        if not name:
            raise forms.ValidationError(_("Give it a name."))
        return name


def name_taken(league, name, *, exclude_pk=None) -> bool:
    """Whether ``league`` already has an interview called ``name`` (any case)."""
    return (
        Interview.objects.filter(league=league, name__iexact=name).exclude(pk=exclude_pk).exists()
    )


class InterviewForm(_SettingsForm):
    def token_values(self, obj):
        from documents.rubric import rubric_seed

        return {**super().token_values(obj), "rubric": rubric_seed(obj.review_blocks.all())}

    class Meta:
        model = Interview
        fields = ("name", "description", *SETTING_FIELDS)
        labels = LABELS
        help_texts = HELP
        widgets = {"description": forms.Textarea(attrs={"rows": 4})}

    def clean_name(self):
        name = super().clean_name()
        league = self.instance.league
        if name_taken(league, name, exclude_pk=self.instance.pk):
            raise forms.ValidationError(
                _("%(league)s already has an interview called %(name)s.")
                % {"league": league.abbrev, "name": name}
            )
        return name


class TemplateForm(_SettingsForm):
    """A template's General tab. ``audiences``: the "For" choices the caller may file under."""

    class Meta:
        model = InterviewTemplate
        fields = ("name", "audience", "description", *SETTING_FIELDS)
        labels = LABELS
        help_texts = {
            **HELP,
            "audience": _("Offered when adding an interview to a league of this sport."),
        }
        widgets = {
            "description": forms.Textarea(attrs={"rows": 4}),
            "audience": PickList(single=True, label=_("For")),
        }

    def __init__(self, *args, audiences, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["audience"].choices = audiences


def audience_choices(sports) -> list[tuple[str, str]]:
    """ "Everyone" and the interview sports; only ``sports`` when given (a committee files under
    its own sports; everyone's templates are the hosts', as for document templates)."""
    from core.web.sport_tabs import audience_choices as _audience_choices

    return _audience_choices(sports, allowed=HUB_SPORTS)


class AssignForm(forms.Form):
    """Assign ticked interviewers to ticked teams of one interview's league."""

    # One group around every row: its heading tick is "Select all" (ticks the rows a search shows).
    interviewer = forms.ModelMultipleChoiceField(
        queryset=User.objects.none(),
        widget=PickList(
            rows=6,
            noun=pgettext_lazy("after a number", "interviewers selected"),
            popover=_("Interviewers"),
            empty=pgettext_lazy("nothing picked in a list", "none"),
            submit=False,
            group_by=lambda user: gettext("Select all interviewers"),
        ),
        label=_("Interviewers"),
    )
    team = forms.ModelMultipleChoiceField(
        queryset=Team.objects.none(),
        widget=PickList(
            rows=6,
            noun=pgettext_lazy("after a number", "teams selected"),
            popover=_("Teams"),
            empty=pgettext_lazy("nothing picked in a list", "none"),
            submit=False,
            group_by=lambda team: gettext("Select all teams"),
        ),
        label=_("Teams"),
    )

    def __init__(self, *args, league: League, interviewers, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["interviewer"].queryset = User.objects.filter(
            pk__in=[user.pk for user in interviewers]
        ).order_by("first_name", "last_name", "email")
        self.fields["interviewer"].label_from_instance = lambda u: u.get_full_name() or u.email
        self.fields["team"].queryset = league.teams.order_by("name")
