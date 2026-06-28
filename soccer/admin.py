from django.contrib import admin
from django.db import models

from soccer.models import (
    Inspection,
    InspectionMeasurement,
    LeagueInspectionProfile,
    Match,
    MatchReferee,
    Module,
    Referee,
    RefereeAvailability,
    RefereeLeagueEligibility,
    RefereeTeamConflict,
    Robot,
    RobotPhoto,
    ScheduleTemplate,
    SoccerStageConfig,
    VenueAvailability,
)


class MatchRefereeInline(admin.TabularInline):
    """Inline on :class:`MatchAdmin` for ergonomic host assignment of
    referees while editing a match. ``MatchReferee.clean()`` runs on
    save, so the inline enforces the same seven validation branches
    as the standalone changelist."""

    model = MatchReferee
    extra = 0
    autocomplete_fields = ("referee",)
    fields = ("referee", "role", "assigned_at")
    readonly_fields = ("assigned_at",)


@admin.register(SoccerStageConfig)
class SoccerStageConfigAdmin(admin.ModelAdmin):
    list_display = (
        "stage",
        "rr_legs",
        "swiss_rounds",
        "se_bracket_size",
        "num_qualifiers",
        "seed_source_stage",
    )
    list_filter = ("stage__league__tournament",)
    # list_display renders both `stage` and `seed_source_stage`, each of
    # whose __str__ reads `league.name` — without these the changelist
    # is an N+1 trap on larger tournaments.
    list_select_related = (
        "stage",
        "stage__league",
        "stage__league__tournament",
        "seed_source_stage",
        "seed_source_stage__league",
    )
    search_fields = ("stage__name", "stage__league__name")
    autocomplete_fields = ("stage", "seed_source_stage")
    readonly_fields = ("auto_seeded_at",)

    def get_readonly_fields(self, request, obj=None):
        """Freeze ``stage`` on the change form.

        ``stage`` is the OneToOne target. Mutating it after creation
        either collides with an existing config (IntegrityError) or
        strands the old stage's config. The OneToOne validator catches
        the collision case, but freezing the field removes the foot-gun
        from the admin entirely.
        """
        base = list(super().get_readonly_fields(request, obj))
        if obj is not None and "stage" not in base:
            base.append("stage")
        return tuple(base)


@admin.register(VenueAvailability)
class VenueAvailabilityAdmin(admin.ModelAdmin):
    list_display = ("venue", "date", "starts_at", "ends_at")
    list_filter = ("venue__tournament", "venue")
    list_select_related = ("venue", "venue__tournament")
    search_fields = ("venue__name", "venue__short_name")
    autocomplete_fields = ("venue",)
    readonly_fields = ("created_at",)


@admin.register(Match)
class MatchAdmin(admin.ModelAdmin):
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
        "venue",
        "version",
    )
    list_filter = ("status", "is_bye", "stage__league__tournament", "venue")
    # Every list_display column that dereferences an FK needs a select_related
    # hop here; otherwise the changelist is an N+1 trap on larger stages.
    list_select_related = (
        "stage",
        "stage__league",
        "stage__league__tournament",
        "home_team",
        "away_team",
        "venue",
    )
    search_fields = ("code", "home_team__name", "away_team__name")
    autocomplete_fields = ("stage", "home_team", "away_team", "venue", "reported_by")
    # `home_confirmed`/`away_confirmed` are display-only here: they are a
    # referee-app signal set exclusively by the result API, never hand-set.
    # Leaving them editable would render checkboxes inviting staff to toggle
    # "team agreed" for a result the teams never saw. Readonly keeps them
    # inspectable without making admin a write path that can flip them True
    # (clearing on result *amend* is left to the audited host flows, matching
    # how admin already bypasses the version-CAS, audit snapshot, and points).
    readonly_fields = (
        "code",
        "version",
        "created_at",
        "updated_at",
        "home_confirmed",
        "away_confirmed",
    )
    inlines = (MatchRefereeInline,)


@admin.register(Referee)
class RefereeAdmin(admin.ModelAdmin):
    list_display = (
        "last_name",
        "first_name",
        "tournament",
        "position",
        "active",
    )
    list_filter = ("tournament", "active")
    list_select_related = ("tournament",)
    # `notes` intentionally excluded from search_fields — it is host-only
    # and must not be indexed into the admin search surface that editors
    # can observe via URL guessing or shared screens.
    search_fields = ("last_name", "first_name")
    autocomplete_fields = ("tournament",)
    readonly_fields = ("created_at",)
    ordering = (
        models.F("position").asc(nulls_last=True),
        "last_name",
        "first_name",
        "id",
    )

    def _user_can_see_notes(self, request, obj):
        """Host-only visibility gate for ``notes`` (spec §14 + design Q2).

        - Superusers always see the field.
        - On the change form (obj is set), require a host membership in
          THAT referee's tournament.
        - On the add form (obj is None), accept any host membership —
          we have no specific tournament to gate against yet.
        """
        user = request.user
        if user.is_superuser:
            return True
        # Local import: avoid a core→soccer import cycle at module load.
        from core.models import TournamentMembership

        qs = TournamentMembership.objects.filter(user=user, role=TournamentMembership.Role.HOST)
        if obj is not None:
            # Use `obj.tournament_id` (not `obj.tournament`) so we don't
            # trigger a RelatedObjectDoesNotExist when the FK is unbound —
            # treat "no resolved tournament" as "not authorised" rather
            # than exploding out of the gate.
            if obj.tournament_id is None:
                return False
            qs = qs.filter(tournament_id=obj.tournament_id)
        return qs.exists()

    def get_fields(self, request, obj=None):
        fields = list(super().get_fields(request, obj))
        if not self._user_can_see_notes(request, obj):
            fields = [f for f in fields if f != "notes"]
        return fields

    def save_model(self, request, obj, form, change):
        """Defense in depth against the add-form tournament-gate gap.

        ``_user_can_see_notes`` on the add form (``obj is None``)
        accepts any host membership, because we don't yet know which
        tournament the referee will belong to. A host of tournament A
        could therefore select tournament B from the autocomplete and
        submit a ``notes`` value for a referee in a tournament they do
        not host. On add (``change is False``) we re-check the host
        gate with the now-resolved ``obj.tournament`` and blank
        ``notes`` before the row is persisted.

        We intentionally do NOT apply this on change (``change is
        True``): ``get_fields`` has already stripped ``notes`` from the
        form, so Django's ModelForm leaves ``obj.notes`` bound to the
        DB-loaded value. Blanking it here would silently destroy
        existing host-authored notes whenever a non-host editor
        touched any OTHER field on the change form.
        """
        if not change and not self._user_can_see_notes(request, obj):
            obj.notes = ""
        super().save_model(request, obj, form, change)


@admin.register(RefereeAvailability)
class RefereeAvailabilityAdmin(admin.ModelAdmin):
    list_display = ("referee", "starts_at", "ends_at")
    list_filter = ("referee__tournament",)
    list_select_related = ("referee", "referee__tournament")
    search_fields = ("referee__last_name", "referee__first_name")
    autocomplete_fields = ("referee",)
    readonly_fields = ("created_at",)


@admin.register(RefereeLeagueEligibility)
class RefereeLeagueEligibilityAdmin(admin.ModelAdmin):
    list_display = ("referee", "league")
    list_filter = ("league__tournament", "league")
    list_select_related = ("referee", "league", "league__tournament")
    search_fields = ("referee__last_name", "referee__first_name", "league__name")
    autocomplete_fields = ("referee", "league")
    readonly_fields = ("created_at",)


@admin.register(RefereeTeamConflict)
class RefereeTeamConflictAdmin(admin.ModelAdmin):
    # `reason` is free text that can carry relationship/PII details
    # ("cousin of player X", etc.). Keep it out of list_display,
    # list_filter, and search_fields; hide it from non-host change
    # forms via `get_fields`; and blank it on add if the submitter is
    # not a host of the resolved tournament — same defense-in-depth
    # posture as `RefereeAdmin.notes`.
    list_display = ("referee", "team")
    list_filter = ("team__league__tournament",)
    list_select_related = ("referee", "team", "team__league", "team__league__tournament")
    search_fields = ("referee__last_name", "referee__first_name", "team__name")
    autocomplete_fields = ("referee", "team")
    readonly_fields = ("created_at",)

    def _resolved_tournament_id(self, obj):
        """Walk `obj -> team -> league -> tournament_id`, returning
        None if any hop is unbound. Used to gate `reason` visibility on
        the owning tournament."""
        if obj is None or obj.team_id is None:
            return None
        try:
            return obj.team.league.tournament_id
        except RefereeTeamConflict.team.RelatedObjectDoesNotExist, AttributeError:
            return None

    def _user_can_see_reason(self, request, obj):
        """Mirrors `RefereeAdmin._user_can_see_notes` for `reason`.
        Superuser always; hosts of the resolved tournament on change
        form; any host on add form (with save_model re-check)."""
        user = request.user
        if user.is_superuser:
            return True
        from core.models import TournamentMembership

        qs = TournamentMembership.objects.filter(user=user, role=TournamentMembership.Role.HOST)
        if obj is not None:
            resolved = self._resolved_tournament_id(obj)
            if resolved is None:
                return False
            qs = qs.filter(tournament_id=resolved)
        return qs.exists()

    def get_fields(self, request, obj=None):
        fields = list(super().get_fields(request, obj))
        if not self._user_can_see_reason(request, obj):
            fields = [f for f in fields if f != "reason"]
        return fields

    def save_model(self, request, obj, form, change):
        """On add: blank `reason` if the submitter is not a host of the
        conflict's resolved tournament. Skip on change — see the
        analogous reasoning in `RefereeAdmin.save_model`: `get_fields`
        keeps `reason` out of the form for non-hosts, so `obj.reason`
        is already the DB-loaded value that must pass through."""
        if not change and not self._user_can_see_reason(request, obj):
            obj.reason = ""
        super().save_model(request, obj, form, change)


@admin.register(MatchReferee)
class MatchRefereeAdmin(admin.ModelAdmin):
    list_display = ("match", "referee", "role", "assigned_at")
    list_filter = ("role", "match__stage__league__tournament", "match__stage")
    list_select_related = (
        "match",
        "match__stage",
        "match__stage__league",
        "match__stage__league__tournament",
        "referee",
    )
    search_fields = (
        "match__code",
        "referee__last_name",
        "referee__first_name",
    )
    autocomplete_fields = ("match", "referee")
    readonly_fields = ("assigned_at",)


@admin.register(ScheduleTemplate)
class ScheduleTemplateAdmin(admin.ModelAdmin):
    list_display = (
        "tournament",
        "default_match_duration",
        "break_between_matches",
        "autoplace_enabled",
    )
    list_filter = ("autoplace_enabled",)
    list_select_related = ("tournament",)
    search_fields = ("tournament__name",)
    autocomplete_fields = ("tournament",)

    def get_readonly_fields(self, request, obj=None):
        """Freeze ``tournament`` once set.

        The row is owned by the ``post_save`` signal on Tournament;
        mutating the FK from the admin either collides with an existing
        template (IntegrityError on the OneToOne) or strands the old
        tournament without one. Mirrors ``SoccerStageConfigAdmin``'s
        freeze on ``stage``.
        """
        base = list(super().get_readonly_fields(request, obj))
        if obj is not None and "tournament" not in base:
            base.append("tournament")
        return tuple(base)


@admin.register(LeagueInspectionProfile)
class LeagueInspectionProfileAdmin(admin.ModelAdmin):
    list_display = ("league", "category", "robots_per_team", "created_at")
    list_filter = ("category", "league__tournament")
    list_select_related = ("league", "league__tournament")

    def get_readonly_fields(self, request, obj=None):
        """Freeze ``league`` on the change form.

        ``league`` is the OneToOne target. Moving the profile to another
        league either collides with that league's existing profile
        (IntegrityError) or strands the old league's robots, inspections,
        photos, and module assignments under a league the feature now
        treats as non-inspectable. Mirrors ``SoccerStageConfigAdmin``'s
        freeze on ``stage`` and ``ScheduleTemplateAdmin``'s on
        ``tournament``.
        """
        base = list(super().get_readonly_fields(request, obj))
        if obj is not None and "league" not in base:
            base.append("league")
        return tuple(base)


@admin.register(Robot)
class RobotAdmin(admin.ModelAdmin):
    """Recovery path for robot rows: the feature UI auto-creates robots
    from the league profile and deliberately never deletes them, so a
    stray or surplus row can only be removed here."""

    list_display = ("team", "number", "name", "created_at")
    list_filter = ("team__league__tournament",)
    list_select_related = ("team",)
    search_fields = ("team__name", "name")


@admin.register(Module)
class ModuleAdmin(admin.ModelAdmin):
    list_display = ("mac_address", "module_type", "label", "tournament", "robot")
    list_filter = ("tournament", "module_type")
    list_select_related = ("tournament", "robot", "robot__team")
    search_fields = ("mac_address", "label")


@admin.register(Inspection)
class InspectionAdmin(admin.ModelAdmin):
    list_display = ("robot", "inspection_date", "result", "inspected_by")
    list_filter = ("result", "robot__team__league__tournament")
    # `robot.__str__` reads team.name — without this the changelist is
    # an N+1 trap, same as the configs above.
    list_select_related = ("robot", "robot__team", "inspected_by")
    date_hierarchy = "inspection_date"


@admin.register(InspectionMeasurement)
class InspectionMeasurementAdmin(admin.ModelAdmin):
    list_display = ("inspection", "criterion_key", "value_number", "value_bool", "passed")
    list_filter = ("passed", "criterion_key")
    list_select_related = ("inspection", "inspection__robot", "inspection__robot__team")


@admin.register(RobotPhoto)
class RobotPhotoAdmin(admin.ModelAdmin):
    list_display = ("robot", "caption", "inspection", "uploaded_by", "created_at")
    list_select_related = ("robot", "robot__team", "inspection", "uploaded_by")
