from django import forms
from django.contrib import admin
from django.contrib.auth import get_user_model
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from django.contrib.auth.forms import AdminUserCreationForm, UserChangeForm

from core.forms import clean_league_type_scoring
from core.models import (
    League,
    Region,
    RegionAdmin,
    Stage,
    StageEntry,
    Team,
    Tournament,
    TournamentMembership,
    Venue,
    _wrong_tournament,
)

User = get_user_model()


class EmailUserCreationForm(AdminUserCreationForm):
    """Add form that requires email (our USERNAME_FIELD) instead of username."""

    class Meta(AdminUserCreationForm.Meta):
        model = User
        fields = ("email",)


class EmailUserChangeForm(UserChangeForm):
    class Meta(UserChangeForm.Meta):
        model = User


@admin.register(User)
class UserModelAdmin(BaseUserAdmin):
    """User admin adapted for email-as-username model."""

    form = EmailUserChangeForm
    add_form = EmailUserCreationForm
    ordering = ("email",)
    list_display = ("email", "first_name", "last_name", "is_staff")
    search_fields = ("email", "first_name", "last_name")
    fieldsets = (
        (None, {"fields": ("email", "password")}),
        ("Personal info", {"fields": ("first_name", "last_name")}),
        (
            "Permissions",
            {"fields": ("is_active", "is_staff", "is_superuser", "groups", "user_permissions")},
        ),
        ("Important dates", {"fields": ("last_login", "date_joined")}),
        ("Advanced", {"fields": ("external_ref",), "classes": ("collapse",)}),
    )
    add_fieldsets = (
        (
            None,
            {
                "classes": ("wide",),
                "fields": ("email", "usable_password", "password1", "password2"),
            },
        ),
    )


@admin.register(Region)
class RegionModelAdmin(admin.ModelAdmin):
    list_display = ("name", "slug", "country_list", "created_at")
    search_fields = ("name", "slug")
    prepopulated_fields = {"slug": ("name",)}
    readonly_fields = ("created_at",)

    @admin.display(description="Countries")
    def country_list(self, obj):
        codes = obj.country_codes
        if not codes:
            return "\u2014"
        return ", ".join(str(c) for c in codes)


@admin.register(RegionAdmin)
class RegionAdminModelAdmin(admin.ModelAdmin):
    list_display = ("user", "region", "granted_at")
    list_filter = ("region",)
    list_select_related = ("user", "region")
    search_fields = ("user__email", "region__name")
    autocomplete_fields = ("user", "region")
    readonly_fields = ("granted_at",)


@admin.register(Tournament)
class TournamentModelAdmin(admin.ModelAdmin):
    list_display = ("name", "slug", "region", "start_date", "end_date", "is_public", "is_archived")
    list_filter = ("is_public", "is_archived", "region")
    list_select_related = ("region",)
    search_fields = ("name", "slug")
    prepopulated_fields = {"slug": ("name",)}
    autocomplete_fields = ("region",)
    readonly_fields = ("archived_at", "created_at", "updated_at")
    fieldsets = (
        (None, {"fields": ("name", "slug", "region", "description")}),
        ("Schedule", {"fields": ("start_date", "end_date", "timezone")}),
        (
            "Soccer fixtures",
            {"fields": ("has_third_place_match",)},
        ),
        ("Visibility", {"fields": ("is_public", "is_archived", "archived_at")}),
        ("Advanced", {"fields": ("external_ref",), "classes": ("collapse",)}),
        ("Timestamps", {"fields": ("created_at", "updated_at")}),
    )


@admin.register(TournamentMembership)
class TournamentMembershipModelAdmin(admin.ModelAdmin):
    list_display = ("user", "tournament", "role", "created_at")
    list_filter = ("role", "tournament")
    list_select_related = ("user", "tournament")
    search_fields = ("user__email", "tournament__name")
    autocomplete_fields = ("user", "tournament")
    readonly_fields = ("created_at",)


class _LeagueAdminForm(forms.ModelForm):
    class Meta:
        model = League
        fields = (
            "tournament",
            "name",
            "abbrev",
            "order",
            "league_type",
            "points_win",
            "points_draw",
            "points_loss",
            "bye_home_goals",
            "rescue_subleague",
        )

    def clean(self):
        cleaned = super().clean()
        return clean_league_type_scoring(
            cleaned,
            instance=self.instance,
            add_error=self.add_error,
        )


@admin.register(League)
class LeagueModelAdmin(admin.ModelAdmin):
    form = _LeagueAdminForm
    list_display = ("name", "abbrev", "league_type", "tournament", "order")
    list_filter = ("league_type", "tournament")
    list_select_related = ("tournament",)
    search_fields = ("name", "abbrev", "tournament__name")
    autocomplete_fields = ("tournament",)
    readonly_fields = ("created_at",)
    fieldsets = (
        (None, {"fields": ("name", "abbrev", "league_type", "tournament", "order")}),
        (
            "Soccer scoring",
            {"fields": ("points_win", "points_draw", "points_loss", "bye_home_goals")},
        ),
        ("Timestamps", {"fields": ("created_at",)}),
    )


@admin.register(Stage)
class StageModelAdmin(admin.ModelAdmin):
    list_display = ("name", "league", "order", "league_app", "stage_type", "status")
    list_filter = ("status", "league_app", "stage_type", "league__tournament")
    list_select_related = ("league", "league__tournament")
    search_fields = ("name", "league__name", "league__tournament__name")
    autocomplete_fields = ("league",)
    readonly_fields = ("created_at",)


@admin.register(Team)
class TeamModelAdmin(admin.ModelAdmin):
    list_display = ("name", "league", "country", "seed", "start_number")
    list_filter = ("league__tournament", "league", "country")
    list_select_related = ("league", "league__tournament")
    search_fields = ("name", "league__name", "league__tournament__name")
    autocomplete_fields = ("league",)
    readonly_fields = ("created_at",)
    fieldsets = (
        (None, {"fields": ("league", "name", "country", "created_at")}),
        ("Seeding", {"fields": ("seed", "start_number")}),
        (
            "Mentor / members (member-only)",
            {"fields": ("mentor_name", "mentor_email", "members")},
        ),
        ("Advanced", {"fields": ("external_ref",), "classes": ("collapse",)}),
    )


class _VenueAdminForm(forms.ModelForm):
    """Admin form that enforces Venue.leagues ⊆ tournament.leagues on
    both add and change. The queryset narrowing in
    ``VenueModelAdmin.formfield_for_manytomany`` is a UX improvement
    on the change form; this validation is the load-bearing invariant.
    """

    class Meta:
        model = Venue
        fields = ["tournament", "name", "short_name", "leagues"]

    def clean(self):
        cleaned = super().clean()
        tournament = cleaned.get("tournament")
        leagues = cleaned.get("leagues")
        if tournament and leagues:
            wrong = _wrong_tournament(leagues, tournament.pk)
            if wrong:
                names = ", ".join(lg.name for lg in wrong)
                raise forms.ValidationError(
                    {
                        "leagues": (
                            "All selected leagues must belong to the venue's "
                            f"tournament. Wrong tournament: {names}."
                        )
                    }
                )
        return cleaned


@admin.register(Venue)
class VenueModelAdmin(admin.ModelAdmin):
    form = _VenueAdminForm
    list_display = ("name", "short_name", "tournament")
    list_filter = ("tournament",)
    list_select_related = ("tournament",)
    search_fields = ("name", "short_name", "tournament__name")
    autocomplete_fields = ("tournament",)
    filter_horizontal = ("leagues",)
    readonly_fields = ("created_at",)

    def formfield_for_manytomany(self, db_field, request, **kwargs):
        """Scope the ``leagues`` picker to the same tournament as the
        venue being edited. Without this, the admin shows every league
        across every tournament and lets a host attach cross-tournament
        leagues — bad scheduling state that the parent spec defers to
        #13 but which is reachable today through the admin."""
        if db_field.name == "leagues":
            venue_id = request.resolver_match.kwargs.get("object_id")
            if venue_id:
                venue = Venue.objects.filter(pk=venue_id).first()
                if venue is not None:
                    kwargs["queryset"] = League.objects.filter(tournament_id=venue.tournament_id)
        return super().formfield_for_manytomany(db_field, request, **kwargs)


@admin.register(StageEntry)
class StageEntryModelAdmin(admin.ModelAdmin):
    list_display = ("team", "stage", "group", "seed", "status", "frozen_at")
    list_filter = (
        "status",
        "stage__league__tournament",
        "stage__league",
    )
    list_select_related = ("team", "stage", "stage__league")
    search_fields = (
        "team__name",
        "stage__name",
        "stage__league__name",
    )
    autocomplete_fields = ("stage", "team")
    readonly_fields = ("entered_at",)
