from django import forms
from django.contrib import admin
from django.db import models, transaction
from django.http import QueryDict

from core.admin import FrozenOneToOneMixin, PickListAdminMixin
from core.archive import lock_tournament
from core.models import Stage, TournamentMembership
from core.web.widgets import PickList, league_group
from soccer.models import (
    AwardScore,
    FieldAvailability,
    LeagueScheduleOverrides,
    Match,
    MatchReferee,
    Module,
    Referee,
    RefereeLeagueEligibility,
    RefereeTeamConflict,
    ScheduleTemplate,
    SoccerStageConfig,
)
from soccer.referees.assignments import scheduled_assignments_against


class HostOnlyFieldMixin:
    """Show `host_only_field` only to superusers and hosts of the row's tournament.

    The add form has no tournament yet, so any host membership shows the field and
    `save_model` re-checks the resolved tournament. On change the field is absent
    from the form, so the stored value survives untouched.
    """

    host_only_field = ""

    def tournament_id_of(self, obj):
        return obj.tournament_id

    def _user_can_see(self, request, obj):
        user = request.user
        if user.is_superuser:
            return True
        qs = TournamentMembership.objects.filter(user=user, role=TournamentMembership.Role.HOST)
        if obj is not None:
            tournament_id = self.tournament_id_of(obj)
            if tournament_id is None:
                return False
            qs = qs.filter(tournament_id=tournament_id)
        return qs.exists()

    def get_fields(self, request, obj=None):
        fields = list(super().get_fields(request, obj))
        if self._user_can_see(request, obj):
            return fields
        return [f for f in fields if f != self.host_only_field]

    def save_model(self, request, obj, form, change):
        if not change and not self._user_can_see(request, obj):
            setattr(obj, self.host_only_field, "")
        super().save_model(request, obj, form, change)


UNDERSTOOD = "understood"


class UncheckedEditForm(forms.ModelForm):
    understood = forms.BooleanField(label="I understand this skips the app's checks")


class UncheckedEditMixin:
    """Red banner and a required tick on the add, change and delete pages (AD-01): these
    writes skip the app's services (tournament lock, clash checks, Publish). No bulk delete."""

    form = UncheckedEditForm
    change_form_template = "admin/soccer/unchecked_change_form.html"
    delete_confirmation_template = "admin/soccer/unchecked_delete_confirmation.html"

    def get_fields(self, request, obj=None):
        # The tick stays on the form; the template shows it next to Save, not in a fieldset.
        return [name for name in super().get_fields(request, obj) if name != UNDERSTOOD]

    def get_actions(self, request):
        actions = super().get_actions(request)
        actions.pop("delete_selected", None)
        return actions

    def delete_view(self, request, object_id, extra_context=None):
        if request.method == "POST" and not request.POST.get(UNDERSTOOD):
            # Empty POST data makes Django render the confirmation page again, not delete.
            request.POST = QueryDict()
            extra_context = {**(extra_context or {}), "understood_missing": True}
        return super().delete_view(request, object_id, extra_context)


class MatchRefereeInline(admin.TabularInline):
    model = MatchReferee
    extra = 0
    autocomplete_fields = ("referee",)
    fields = ("referee", "role", "assigned_at")
    readonly_fields = ("assigned_at",)


@admin.register(SoccerStageConfig)
class SoccerStageConfigAdmin(FrozenOneToOneMixin, admin.ModelAdmin):
    frozen_field = "stage"
    list_display = (
        "stage",
        "rr_legs",
        "swiss_rounds",
        "auto_pair_next_round",
        "se_bracket_size",
        "knockout_format",
        "third_place_match",
        "takes_from_place",
        "takes_to_place",
        "referees_per_match",
        "referees_per_match_max",
        "seed_source_stage",
    )
    list_filter = ("stage__league__tournament",)
    list_select_related = ("stage__league__tournament", "seed_source_stage__league")
    search_fields = ("stage__name", "stage__league__name")
    autocomplete_fields = ("stage", "seed_source_stage")
    readonly_fields = ("auto_seeded_at",)


@admin.register(FieldAvailability)
class FieldAvailabilityAdmin(admin.ModelAdmin):
    list_display = ("field", "date", "starts_at", "ends_at")
    list_filter = ("field__tournament", "field")
    list_select_related = ("field__tournament",)
    search_fields = ("field__name", "field__short_name")
    autocomplete_fields = ("field",)
    readonly_fields = ("created_at",)


class MatchAdminForm(UncheckedEditForm):
    """The code is read-only here and comes from the stage and the sequence, so a taken code is
    the sequence's error: the form has no code field, and naming one would make it raise."""

    def _update_errors(self, errors):
        error_dict = getattr(errors, "error_dict", None)
        if error_dict and "code" in error_dict:
            error_dict.setdefault("sequence", []).extend(error_dict.pop("code"))
        super()._update_errors(errors)


def _posted_stage_tournament(request):
    """The tournament of the stage a POST names, or ``None``. The id is read as the form's stage
    field reads it (``int``: spaces around it pass, "²" does not)."""
    if request.method != "POST":
        return None
    try:
        stage_pk = int(request.POST.get("stage", ""))
    except ValueError:
        return None
    return Stage.objects.filter(pk=stage_pk).values_list("league__tournament_id", flat=True).first()


@admin.register(Match)
class MatchAdmin(UncheckedEditMixin, admin.ModelAdmin):
    form = MatchAdminForm
    list_display = (
        "code",
        "stage",
        "sequence",
        "home_team",
        "away_team",
        "status",
        "home_goals",
        "away_goals",
        "scheduled_start",
        "field",
        "version",
    )
    list_filter = ("status", "is_bye", "stage__league__tournament", "field")
    list_select_related = ("stage__league__tournament", "home_team", "away_team", "field")
    search_fields = ("code", "home_team__name", "away_team__name")
    autocomplete_fields = ("stage", "home_team", "away_team", "field", "reported_by")
    # The confirmation flags are set only by the referee-app result API.
    readonly_fields = (
        "code",
        "version",
        "created_at",
        "updated_at",
        "home_confirmed",
        "away_confirmed",
    )
    inlines = (MatchRefereeInline,)

    def changeform_view(self, request, object_id=None, form_url="", extra_context=None):
        # The form derives the code's prefix from the league's abbrev before save_model runs.
        # renaming_matches takes this same tournament lock, so a rename cannot commit between
        # that read and the match's insert.
        view = super().changeform_view
        tournament_id = _posted_stage_tournament(request)
        if tournament_id is None:
            return view(request, object_id, form_url, extra_context)
        with transaction.atomic():
            lock_tournament(tournament_id, refuse_archived=False)
            return view(request, object_id, form_url, extra_context)


@admin.register(Referee)
class RefereeAdmin(admin.ModelAdmin):
    list_display = ("__str__", "tournament", "experience_level", "active")
    list_filter = ("tournament", "active")
    list_select_related = ("tournament", "person")
    search_fields = ("person__last_name", "person__first_name")  # never `notes`: host-only
    autocomplete_fields = ("tournament",)
    raw_id_fields = ("person",)
    readonly_fields = ("created_at",)
    ordering = (
        models.F("experience_level").desc(nulls_last=True),
        "person__last_name",
        "person__first_name",
        "id",
    )


@admin.register(RefereeLeagueEligibility)
class RefereeLeagueEligibilityAdmin(admin.ModelAdmin):
    list_display = ("referee", "league")
    list_filter = ("league__tournament", "league")
    list_select_related = ("referee", "league__tournament")
    search_fields = ("referee__person__last_name", "referee__person__first_name", "league__name")
    autocomplete_fields = ("referee", "league")
    readonly_fields = ("created_at",)


class RefereeTeamConflictAdminForm(forms.ModelForm):
    """Refuse a new conflict with a team of an upcoming match the referee is assigned to.

    The app and the CSV import unassign those matches after a confirmation; admin is a
    superuser break-glass, so it names the matches and leaves the unassigning to the app.
    """

    class Meta:
        model = RefereeTeamConflict
        fields = ("referee", "team", "reason")
        widgets = {
            "referee": PickList(
                single=True,
                group_by=lambda referee: referee.tournament.name,
                search_label="Search referees",
                label="Referee",
            ),
            "team": PickList(
                single=True,
                group_by=lambda team: (team.league.tournament.name, league_group(team.league)),
                search_label="Search teams",
                label="Team",
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Rows span every tournament; the group_by callables read these relations.
        referee, team = self.fields["referee"], self.fields["team"]
        referee.queryset = referee.queryset.select_related("person", "tournament")
        team.queryset = team.queryset.select_related("league__tournament")

    def clean(self):
        cleaned = super().clean()
        referee, team = cleaned.get("referee"), cleaned.get("team")
        if referee is None or team is None:
            return cleaned
        if self.instance.pk and (self.instance.referee_id, self.instance.team_id) == (
            referee.pk,
            team.pk,
        ):
            return cleaned  # an existing conflict (reason edit): nothing new
        matches = scheduled_assignments_against(referee, {team.pk})
        if matches:
            codes = ", ".join(match.code for match in matches)
            raise forms.ValidationError(
                f"{referee.person.full_name} is still assigned to {codes} with "
                f"{team.name}. Unassign those matches first (or add the conflict on the "
                "referee page, which offers to unassign them)."
            )
        return cleaned


@admin.register(RefereeTeamConflict)
class RefereeTeamConflictAdmin(PickListAdminMixin, HostOnlyFieldMixin, admin.ModelAdmin):
    form = RefereeTeamConflictAdminForm
    host_only_field = "reason"  # may carry relationship PII: never listed/searched
    list_display = ("referee", "team")
    list_filter = ("team__league__tournament",)
    list_select_related = ("referee", "team__league__tournament")
    search_fields = ("referee__person__last_name", "referee__person__first_name", "team__name")
    readonly_fields = ("created_at",)

    def tournament_id_of(self, obj):
        return None if obj.team_id is None else obj.team.league.tournament_id


@admin.register(MatchReferee)
class MatchRefereeAdmin(UncheckedEditMixin, admin.ModelAdmin):
    list_display = ("match", "referee", "role", "pinned", "assigned_at")
    list_filter = ("role", "match__stage__league__tournament", "match__stage")
    list_select_related = ("match__stage__league__tournament", "referee")
    search_fields = ("match__code", "referee__person__last_name", "referee__person__first_name")
    autocomplete_fields = ("match", "referee")
    readonly_fields = ("assigned_at",)


@admin.register(ScheduleTemplate)
class ScheduleTemplateAdmin(FrozenOneToOneMixin, admin.ModelAdmin):
    frozen_field = "tournament"
    list_display = (
        "tournament",
        "default_match_duration",
        "default_period_duration",
        "default_half_time_duration",
        "referees_per_match",
        "referees_per_match_max",
        "conflict_rule_recorded",
        "conflict_rule_organization",
        "conflict_rule_region",
        "autoplace_enabled",
    )
    list_filter = ("autoplace_enabled",)
    list_select_related = ("tournament",)
    search_fields = ("tournament__name",)
    autocomplete_fields = ("tournament",)


@admin.register(LeagueScheduleOverrides)
class LeagueScheduleOverridesAdmin(FrozenOneToOneMixin, admin.ModelAdmin):
    frozen_field = "league"
    list_display = ("league", "match_duration")
    list_select_related = ("league__tournament",)
    search_fields = ("league__name", "league__tournament__name")
    autocomplete_fields = ("league",)


@admin.register(Module)
class ModuleAdmin(admin.ModelAdmin):
    list_display = ("mac_address", "label", "tournament", "robot")
    list_filter = ("tournament",)
    list_select_related = ("tournament", "robot__team")
    search_fields = ("mac_address", "label")


@admin.register(AwardScore)
class AwardScoreAdmin(admin.ModelAdmin):
    """Hand-entered interview, sportsmanship and community scores (the award scores page is the
    normal way in; this is for site admins)."""

    list_display = ("team", "criterion", "points")
    list_filter = ("criterion", "team__league__tournament")
    list_select_related = ("team__league__tournament",)
    search_fields = ("team__name",)
    autocomplete_fields = ("team",)
