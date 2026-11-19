from django import forms

from core import field_types
from core.forms.team import PinnedParentUniqueMixin
from core.models import Field, League, tournament_tz
from core.widgets import PickGroup, PickList, league_label
from soccer.models import Match

ANY_LEAGUE = "any"
LISTED_LEAGUES = "listed"

# Blocking matches named in the refusal before "and N more".
BLOCKING_MATCHES_SHOWN = 10


class FieldLeaguePicker(PickList):
    """League pick list for the field form, grouped by discipline.

    ``first_group`` (the opening league's discipline) is listed first. Every league stays a valid
    choice. The checkboxes of the chosen table type are ticked by ``static/js/field_leagues.js``
    (create only), which reads ``data-table-type`` from each box.
    """

    def create_option(self, name, value, label, selected, index, subindex=None, attrs=None):
        option = super().create_option(name, value, label, selected, index, subindex, attrs)
        table_type = getattr(getattr(value, "instance", None), "table_type", "")
        option["attrs"]["data-table-type"] = table_type
        return option


def _discipline_group(league) -> PickGroup:
    return PickGroup(League.Type(league.league_type).label)


class FieldForm(PinnedParentUniqueMixin, forms.ModelForm):
    """Name, short name, table type and the leagues that play on the field.

    ``scope`` picks "any league" (stored as an empty ``leagues`` set, see
    ``Field.usable_by``) or the ticked ``leagues``. On create from a league's
    page that league is pre-ticked. Taking a league away from a field that
    still has that league's unplayed matches on it is refused: those matches
    would sit on a field their own league can no longer pick or see.

    ``tournament`` is the field's tournament; ``league`` is the page it was opened from, if
    any (the tournament-level Fields page has none). On create the form pre-ticks that league
    and every league whose ``table_type`` equals the field's; an edit never changes the ticks
    it shows.
    """

    pinned_field = "tournament"

    scope = forms.ChoiceField(
        label="Leagues that play here",
        choices=[
            (ANY_LEAGUE, "Any league, including leagues added later"),
            (LISTED_LEAGUES, "Only the leagues ticked below"),
        ],
        widget=forms.RadioSelect,
    )
    leagues = forms.ModelMultipleChoiceField(
        label="Leagues",
        queryset=League.objects.none(),
        widget=FieldLeaguePicker(group_by=_discipline_group, noun="leagues selected"),
        required=False,
    )

    class Meta:
        model = Field
        fields = ["name", "short_name", "table_type", "feature_table", "is_test"]
        widgets = {"table_type": forms.RadioSelect}
        labels = {
            "table_type": "Field type",
            "feature_table": "Feature field",
            "is_test": "Test field",
        }
        help_texts = {
            "feature_table": (
                "The feature field: when a Swiss round is paired, its top match is "
                "scheduled here (if it has a slot), before the other matches."
            ),
            "is_test": (
                "A field for testing robots, not for matches. Automatic scheduling never uses it; an "
                "organizer can still put a match on it by hand, after a warning."
            ),
        }
        labels = {
            "table_type": "Field type",
            "feature_table": "Feature field",
            "is_test": "Test field",
        }
        help_texts = {
            "feature_table": (
                "The feature field: when a Swiss round is paired, its top match is "
                "scheduled here (if it has a slot), before the other matches."
            ),
            "is_test": (
                "A field for testing robots, not for matches. Automatic scheduling never uses it; an "
                "organizer can still put a match on it by hand, after a warning."
            ),
        }
        labels = {
            "table_type": "Field type",
            "feature_table": "Feature field",
            "is_test": "Test field",
        }
        help_texts = {
            "feature_table": (
                "The feature field: when a Swiss round is paired, its top match is "
                "scheduled here (if it has a slot), before the other matches."
            ),
            "is_test": (
                "A field for testing robots, not for matches. Automatic scheduling never uses it; an "
                "organizer can still put a match on it by hand, after a warning."
            ),
        }
        labels = {
            "table_type": "Field type",
            "feature_table": "Feature field",
            "is_test": "Test field",
        }
        help_texts = {
            "feature_table": (
                "The feature field: when a Swiss round is paired, its top match is "
                "scheduled here (if it has a slot), before the other matches."
            ),
            "is_test": (
                "A field for testing robots, not for matches. Automatic scheduling never uses it; an "
                "organizer can still put a match on it by hand, after a warning."
            ),
        }
        labels = {
            "table_type": "Field type",
            "feature_table": "Feature field",
            "is_test": "Test field",
        }
        help_texts = {
            "feature_table": (
                "The feature field: when a Swiss round is paired, its top match is "
                "scheduled here (if it has a slot), before the other matches."
            ),
            "is_test": (
                "A field for testing robots, not for matches. Automatic scheduling never uses it; an "
                "organizer can still put a match on it by hand, after a warning."
            ),
        }
        labels = {
            "table_type": "Field type",
            "feature_table": "Feature field",
            "is_test": "Test field",
        }
        help_texts = {
            "feature_table": (
                "The feature field: when a Swiss round is paired, its top match is "
                "scheduled here (if it has a slot), before the other matches."
            ),
            "is_test": (
                "A field for testing robots, not for matches. Automatic scheduling never uses it; an "
                "organizer can still put a match on it by hand, after a warning."
            ),
        }
        labels = {
            "table_type": "Field type",
            "feature_table": "Feature field",
            "is_test": "Test field",
        }
        help_texts = {
            "feature_table": (
                "The feature field: when a Swiss round is paired, its top match is "
                "scheduled here (if it has a slot), before the other matches."
            ),
            "is_test": (
                "A field for testing robots, not for matches. Automatic scheduling never uses it; an "
                "organizer can still put a match on it by hand, after a warning."
            ),
        }
        labels = {
            "table_type": "Field type",
            "feature_table": "Feature field",
            "is_test": "Test field",
        }
        help_texts = {
            "feature_table": (
                "The feature field: when a Swiss round is paired, its top match is "
                "scheduled here (if it has a slot), before the other matches."
            ),
            "is_test": (
                "A field for testing robots, not for matches. Automatic scheduling never uses it; an "
                "organizer can still put a match on it by hand, after a warning."
            ),
        }
        labels = {
            "table_type": "Field type",
            "feature_table": "Feature field",
            "is_test": "Test field",
        }
        help_texts = {
            "feature_table": (
                "The feature field: when a Swiss round is paired, its top match is "
                "scheduled here (if it has a slot), before the other matches."
            ),
            "is_test": (
                "A field for testing robots, not for matches. Automatic scheduling never uses it; an "
                "organizer can still put a match on it by hand, after a warning."
            ),
        }

    def __init__(self, *args, tournament=None, league=None, writable_leagues=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.writable_leagues = writable_leagues
        if tournament is None:
            tournament = league.tournament
        self.tournament = tournament
        # A new location joins the group of the league whose Fields page it is made on (the
        # tournament page makes soccer fields); only leagues playing in that group are offered.
        if self.instance.pk is None:
            self.instance.group = Field.group_for(league) if league else Field.Group.SOCCER
        group = self.instance.group
        # The choices are the tournament's field types of the group (LF-01), then Other for
        # soccer. A POST without a type keeps the stored one. Rooms and other locations have
        # no type.
        if group in Field.TYPED_GROUPS:
            types = field_types.choices(tournament, group)
            table_type = self.fields["table_type"] = forms.ChoiceField(
                label=self.fields["table_type"].label,
                initial=self.fields["table_type"].initial,
                choices=types,
                required=False,
                widget=forms.RadioSelect,
                error_messages={
                    "invalid_choice": (
                        f"Choose one of the {group} field types: "
                        f"{', '.join(name for _code, name in types)}."
                    )
                },
            )
            # Only a soccer league names a field type, so only soccer types tick leagues.
            table_type.help_text = (
                "Choosing a type on a new field ticks the leagues set to that type. "
                "Types are edited under Field types."
                if group == Field.Group.SOCCER
                else "Types are edited under Field types."
            )
            # An old code with no row stays a choice, so an edit never drops it silently.
            if self.instance.pk and self.instance.table_type not in dict(types):
                table_type.choices = [
                    *types,
                    (self.instance.table_type, self.instance.table_type),
                ]
        else:
            del self.fields["table_type"]
        leagues = [
            lg
            for lg in League.objects.filter(tournament_id=tournament.pk).order_by("order", "name")
            if Field.group_for(lg) == group
        ]
        if group == Field.Group.SOCCER:
            self.fields["name"].help_text = "Must contain a number, e.g. 'Field 1'."
            self.fields["short_name"].help_text = "Must contain a number, e.g. 'F1'."
        if self.instance.pk is None:
            self.instance.tournament = tournament
            # A new field starts as its opening league's type (a rescue league's discipline).
            if (
                league is not None
                and group in Field.TYPED_GROUPS
                and "table_type" not in self.initial
            ):
                code = field_types.default_for(league)
                if code not in dict(types) and group == Field.Group.RESCUE and types:
                    code = types[0][0]  # the discipline's type was deleted: the first one
                if code in dict(types):
                    self.instance.table_type = code
                    self.initial["table_type"] = code
            current = self.initial_league_pks(leagues, league)
        else:
            current = list(self.instance.leagues.values_list("pk", flat=True))
        # A caller who controls only some leagues can neither add a field to the others nor
        # take it out of them: they are not offered (and a tampered POST gets "invalid choice").
        offered = (
            leagues
            if writable_leagues is None
            else [lg for lg in writable_leagues if Field.group_for(lg) == group]
        )
        if writable_leagues is not None:
            self.writable_leagues = offered
        self.all_league_pks = {lg.pk for lg in leagues}
        self.fields["leagues"].queryset = League.objects.filter(
            pk__in=[lg.pk for lg in offered]
        ).order_by("order", "name")
        self.fields["leagues"].label_from_instance = league_label
        # Without an opening league, the sport of the first league the caller may use goes
        # first (the tournament's first league when there is none).
        sport_leagues = list(offered) or leagues
        sport = (
            league.league_type
            if league
            else sport_leagues[0].league_type
            if sport_leagues
            else League.Type.SOCCER
        )
        self.fields["leagues"].widget.first_group = League.Type(sport).label
        self.fields["scope"].initial = LISTED_LEAGUES if current else ANY_LEAGUE
        self.fields["leagues"].initial = current
        if self.instance.pk is not None and league is not None:
            if league.pk in current:
                self.fields["leagues"].help_text = (
                    f"Unticking {league.abbrev} takes this field off {league.abbrev}'s Fields "
                    "page; it stays listed for the leagues still ticked."
                )
            elif not current:
                self.fields["leagues"].help_text = (
                    f"Choosing Only the leagues ticked below without {league.abbrev} takes "
                    f"this field off {league.abbrev}'s Fields page."
                )

    def clean_table_type(self):
        return self.cleaned_data["table_type"] or self.instance.table_type

    def initial_league_pks(self, leagues, league) -> list[int]:
        """The leagues ticked on a new field: the opening league and the ones of its type."""
        table_type = self.instance.table_type
        # "Other" is the non-matching catch-all: it ticks no league.
        ticked = (
            set()
            if table_type == "other"
            else {lg.pk for lg in leagues if lg.table_type and lg.table_type == table_type}
        )
        if league is not None:
            ticked.add(league.pk)
        return [lg.pk for lg in leagues if lg.pk in ticked]

    def clean(self):
        cleaned = super().clean()
        scope = cleaned.get("scope")
        leagues = cleaned.get("leagues")
        if scope is None or leagues is None:
            return cleaned
        # Under Any league, ticked boxes are ignored (``chosen_leagues`` stores an empty set).
        restricted = (
            self.writable_leagues is not None
            and {lg.pk for lg in self.writable_leagues} != self.all_league_pks
        )
        if scope == ANY_LEAGUE and restricted:
            self.add_error("scope", "A field for any league needs the fields role in every league.")
            return cleaned
        if scope == LISTED_LEAGUES and not leagues:
            self.add_error("leagues", "Tick at least one league, or choose Any league.")
        elif self.instance.pk is not None:
            self._refuse_removal_with_pending_matches()
        return cleaned

    def chosen_leagues(self) -> list[League]:
        """The leagues to store: empty for Any league."""
        if self.cleaned_data["scope"] == ANY_LEAGUE:
            return []
        return list(self.cleaned_data["leagues"])

    def removed_leagues(self) -> list[League]:
        """Leagues that could use the field before and can't after this edit."""
        # No league means any league of the tournament, not only the ones the caller may pick.
        tournament_leagues = list(League.objects.filter(pk__in=self.all_league_pks))
        before = list(self.instance.leagues.all()) or tournament_leagues
        after = self.chosen_leagues() or tournament_leagues
        return [lg for lg in before if lg not in after]

    def blocking_matches(self):
        """Unplayed matches on this field whose league this edit removes."""
        removed = self.removed_leagues()
        if not removed:
            return Match.objects.none()
        return (
            Match.objects.filter(
                field=self.instance,
                stage__league__in=removed,
                status=Match.Status.SCHEDULED,
                is_bye=False,
            )
            .select_related("stage__league")
            .order_by("scheduled_start", "code")
        )

    def _refuse_removal_with_pending_matches(self):
        matches = list(self.blocking_matches())
        if not matches:
            return
        tz = tournament_tz(self.instance.tournament)
        labels = [_match_label(m, tz) for m in matches[:BLOCKING_MATCHES_SHOWN]]
        if len(matches) > len(labels):
            labels.append(f"and {len(matches) - len(labels)} more")
        abbrevs = sorted({m.stage.league.abbrev for m in matches})
        leagues = ", ".join(abbrevs)
        self.add_error(
            "leagues",
            f"{leagues} still {'has' if len(abbrevs) == 1 else 'have'} {len(matches)} "
            f"unplayed match{'' if len(matches) == 1 else 'es'} on this field: "
            f"{', '.join(labels)}. Move {'it' if len(matches) == 1 else 'them'} to another "
            f"field in the schedule first, or keep {leagues} ticked.",
        )

    def save(self, commit=True):
        field = super().save(commit=commit)
        if commit:
            field.leagues.set(self.chosen_leagues())
        else:
            self.save_m2m = lambda: field.leagues.set(self.chosen_leagues())
        return field


def _match_label(match, tz) -> str:
    if match.scheduled_start is None:
        return f"{match.code} (no kickoff yet)"
    return f"{match.code} ({match.scheduled_start.astimezone(tz):%a %d %b %H:%M})"
