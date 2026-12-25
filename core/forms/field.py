from django import forms

from core.concurrency import ModelForm, field_tokens
from core.fields import types as field_types
from core.models import Field, tournament_tz
from core.web.widgets import PickList
from rescue.models import RescueRun
from soccer.models import Match

# Blocking matches or runs named in the refusal before "and N more".
BLOCKING_SHOWN = 10


class FieldForm(ModelForm):
    """The edit card of the Fields & rooms page (``core.views.locations``), for one location.

    ``writable_leagues`` are the leagues of the location's group the caller may pick; ``None``
    is all of them. No league ticked means any league (``Field.usable_by``), which only a caller
    of every league may choose. Taking a league away from a field that still has that league's
    unplayed matches or runs is refused: those would sit on a field their own league can no
    longer pick or see.
    """

    class Meta:
        model = Field
        fields = ["name", "short_name", "table_type", "feature_table", "is_test", "leagues"]
        widgets = {"leagues": PickList}

    @classmethod
    def token_values(cls, obj):
        return {
            **{name: getattr(obj, name) for name in cls.Meta.fields if name != "leagues"},
            "leagues": sorted(league.pk for league in obj.leagues.all()),
        }

    @classmethod
    def location_token(cls, obj):
        # The shared location card switches rows in JS, without constructing a
        # whole FieldForm (and loading its choices) for each row in the calendar.
        return "|".join(field_tokens(obj, cls.token_values(obj)).values())

    def __init__(self, data, *, instance, writable_leagues):
        super().__init__(data, instance=instance)
        group = instance.group
        if group in Field.TYPED_GROUPS:
            types = field_types.choices(instance.tournament, group)
            names = ", ".join(name for _code, name in types)
            # An old code with no row stays a choice, so an edit never drops it silently.
            if instance.table_type not in dict(types):
                types = [*types, (instance.table_type, instance.table_type)]
            self.fields["table_type"] = forms.ChoiceField(
                choices=types,
                required=False,
                error_messages={
                    "invalid_choice": f"Choose one of the {group} field types: {names}."
                },
            )
        else:
            del self.fields["table_type"]
        self.group_leagues = [
            lg
            for lg in instance.tournament.leagues.order_by("order", "name")
            if Field.group_for(lg) == group
        ]
        # A league the caller may not write is not offered (a tampered POST is an invalid choice).
        offered = self.group_leagues if writable_leagues is None else writable_leagues
        self.all_offered = len(offered) == len(self.group_leagues)
        self.fields["leagues"].queryset = instance.tournament.leagues.filter(
            pk__in=[lg.pk for lg in offered]
        ).order_by("order", "name")

    def clean_name(self):
        """Names differ by more than case (a room "Stage" and a "stage" would be one place)."""
        name = self.cleaned_data["name"]
        same = Field.objects.filter(tournament=self.instance.tournament_id, name__iexact=name)
        if same.exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError(f"{name!r} is already in use; pick another name.")
        return name

    def clean_table_type(self):
        """A POST without a type keeps the stored one."""
        return self.cleaned_data["table_type"] or self.instance.table_type

    def clean(self):
        cleaned = super().clean()
        if "leagues" not in cleaned:
            return cleaned
        if not cleaned["leagues"] and not self.all_offered:
            self.add_error(
                "leagues", "A field for any league needs the fields role in every league."
            )
            return cleaned
        before = list(self.instance.leagues.all()) or self.group_leagues
        after = list(cleaned["leagues"]) or self.group_leagues
        removed = [lg for lg in before if lg not in after]
        if removed and (refusal := self._pending_matches(removed) or self._pending_runs(removed)):
            self.add_error("leagues", refusal)
        return cleaned

    def _pending_matches(self, removed) -> str:
        """Why the ``removed`` leagues must stay: their unplayed matches here, or ""."""
        matches = (
            Match.objects.filter(
                field=self.instance,
                stage__league__in=removed,
                status=Match.Status.SCHEDULED,
                is_bye=False,
            )
            .select_related("stage__league")
            .order_by("scheduled_start", "code")
        )
        rows = [
            (m.stage.league, f"{m.code} ({self._when(m.scheduled_start, 'no kickoff yet')})")
            for m in matches
        ]
        return _refusal(rows, "match", "matches", "schedule")

    def _pending_runs(self, removed) -> str:
        """The same for unplayed Rescue runs: the run mover refuses a run on a field its league
        may not use."""
        runs = (
            RescueRun.objects.filter(
                field=self.instance,
                stage__league__in=removed,
                status__in=RescueRun.UNPLAYED_STATUSES,
            )
            .select_related("stage__league", "team")
            .order_by("start_time", "pk")
        )
        rows = [
            (
                run.stage.league,
                f"run {run.reference} ({run.team.name if run.team_id else 'no team'}, "
                f"{self._when(run.start_time, 'no time yet')})",
            )
            for run in runs
        ]
        return _refusal(rows, "run", "runs", "calendar")

    def _when(self, start, none: str) -> str:
        if start is None:
            return none
        return f"{start.astimezone(tournament_tz(self.instance.tournament)):%a %-d %b %H:%M %Z}"


def _refusal(rows, one: str, many: str, page: str) -> str:
    """The error for ``rows`` (league, label) of matches or runs that a removed league still has
    on the field; "" without any."""
    if not rows:
        return ""
    labels = [label for _league, label in rows[:BLOCKING_SHOWN]]
    if len(rows) > len(labels):
        labels.append(f"and {len(rows) - len(labels)} more")
    abbrevs = sorted({league.abbrev for league, _label in rows})
    leagues = ", ".join(abbrevs)
    return (
        f"{leagues} still {'has' if len(abbrevs) == 1 else 'have'} {len(rows)} unplayed "
        f"{one if len(rows) == 1 else many} on this field: {', '.join(labels)}. "
        f"Move {'it' if len(rows) == 1 else 'them'} to another field in the {page} first, "
        f"or keep {leagues} ticked."
    )
