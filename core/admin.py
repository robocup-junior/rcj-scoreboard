from django import forms
from django.contrib import admin, messages
from django.contrib.auth import get_user_model
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import HttpResponseRedirect

from core.activity.audit import tournament_id_for
from core.archive import TournamentArchived, lock_tournament
from core.enquiries.retention import lock_replies_for_archive
from core.forms.league import (
    TiebreakOrderField,
    clean_league_type_scoring,
    rescue_subleague_field,
)
from core.forms.team import TeamContactForm, check_unique_contact_emails
from core.league_apps import sport_app
from core.models import (
    Field,
    League,
    OrganizerRequest,
    PrivacyNotice,
    RegionAdmin,
    SiteSettings,
    Stage,
    StageEntry,
    Team,
    TeamContact,
    Tournament,
    TournamentMembership,
    _leagues_error,
)
from core.notifications.archive import drop_queued_mail
from core.people.consent import NOTICE_MAX, NOTICE_TOO_LONG, clean_text, save_notice, site_notice
from core.people.rejection_notice import lock_rejection_notices_for_archive
from core.teams.contact_retention import NOTHING_DELETED, purge_kept_data
from core.web.widgets import PickList
from soccer.match_codes import MatchCodeTaken, renaming_matches

User = get_user_model()


class TournamentLockMixin:
    """Saves and deletes take the tournament row lock first, as every other writer of a
    tournament's rows does; an archived tournament may still be changed here. Django runs the
    change form and the delete page in one transaction."""

    def _lock(self, rows):
        for tournament_id in sorted({tournament_id_for(row) for row in rows}):
            lock_tournament(tournament_id, refuse_archived=False)

    def save_model(self, request, obj, form, change):
        stored = self.model._base_manager.filter(pk=obj.pk)  # maybe of another tournament
        self._lock([obj, *stored])
        super().save_model(request, obj, form, change)

    def delete_model(self, request, obj):
        self._lock([obj])
        super().delete_model(request, obj)

    @transaction.atomic
    def delete_queryset(self, request, queryset):
        self._lock(queryset)
        super().delete_queryset(request, queryset)


@admin.register(User)
class UserModelAdmin(BaseUserAdmin):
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


@admin.register(RegionAdmin)
class RegionAdminModelAdmin(admin.ModelAdmin):
    list_display = ("user", "region", "granted_at")
    list_filter = ("region",)
    list_select_related = ("user",)
    search_fields = ("user__email", "region")
    autocomplete_fields = ("user",)
    readonly_fields = ("granted_at",)


@admin.register(OrganizerRequest)
class OrganizerRequestModelAdmin(admin.ModelAdmin):
    list_display = ("name", "region", "requester", "status", "created_at")
    list_filter = ("status", "region")
    list_select_related = ("requester",)
    search_fields = ("name", "slug", "requester__email")
    autocomplete_fields = ("requester", "decided_by", "tournament")
    readonly_fields = ("created_at",)


@admin.register(SiteSettings)
class SiteSettingsModelAdmin(admin.ModelAdmin):
    """The one row of site settings: added once, never deleted (deleting it would reset
    every setting to its default)."""

    def has_add_permission(self, request):
        return super().has_add_permission(request) and not SiteSettings.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Tournament)
class TournamentModelAdmin(admin.ModelAdmin):
    list_display = ("name", "slug", "region", "start_date", "end_date", "is_public", "is_archived")
    list_filter = ("is_public", "is_archived", "region")
    search_fields = ("name", "slug")
    prepopulated_fields = {"slug": ("name",)}
    readonly_fields = ("archived_at", "created_at", "updated_at")
    fieldsets = (
        (None, {"fields": ("name", "slug", "region", "description")}),
        ("Schedule", {"fields": ("start_date", "end_date", "timezone")}),
        ("Visibility", {"fields": ("is_public", "is_archived", "archived_at")}),
        ("Advanced", {"fields": ("external_ref",), "classes": ("collapse",)}),
        ("Timestamps", {"fields": ("created_at", "updated_at")}),
    )

    def get_form(self, request, obj=None, **kwargs):
        if SiteSettings.deletes_data():
            archive_help = (
                "Archiving makes the tournament read-only and deletes for good: the Discord "
                "handles and phone numbers of team contacts who did not agree to keep them, the "
                'personal details of volunteers who did not tick "Retain my data" (their names '
                "and roles stay), their enquiries and the e-mails sent to them, the application "
                "drafts nobody sent, the proofs of travel and the e-mail addresses of visitors "
                "who follow teams. Unarchiving brings none of it back."
            )
        else:
            archive_help = (
                "Archiving makes the tournament read-only. Deleting personal data is switched "
                "off in the site settings, so archiving deletes nothing."
            )
        kwargs["help_texts"] = {"is_archived": archive_help}
        return super().get_form(request, obj, **kwargs)

    def save_model(self, request, obj, form, change):
        # Archiving from here drops the queued mail and deletes what the Archive page deletes
        # (#384, #692), under the same tournament lock; the admin changeform is one
        # transaction.
        if change and "is_archived" in form.changed_data and obj.is_archived:
            locked = lock_tournament(obj.pk, refuse_archived=False)
            if not locked.is_archived:
                lock_rejection_notices_for_archive(locked)
                lock_replies_for_archive(locked)
                drop_queued_mail(locked)
                purged = purge_kept_data(locked, request.user)
                obj.archived_without_deletion = purged is None
                if purged is None:
                    messages.info(request, NOTHING_DELETED)
                elif summary := purged.summary():
                    messages.warning(request, summary)
        super().save_model(request, obj, form, change)


@admin.register(TournamentMembership)
class TournamentMembershipModelAdmin(admin.ModelAdmin):
    list_display = ("user", "tournament", "role", "created_at")
    list_filter = ("role", "tournament")
    list_select_related = ("user", "tournament")
    search_fields = ("user__email", "tournament__name")
    autocomplete_fields = ("user", "tournament")
    readonly_fields = ("created_at",)


def _stays_in_tournament(what):
    """A league or stage keeps its tournament, which numbers and codes its matches and Rescue
    runs. The audit layer refuses the move on save with a server error; the form refuses it
    first, with this message. A read-only field would not do: the unique checks on
    (tournament, …) and (league, …) skip a field the form does not have."""
    return (
        f"A {what} stays in its tournament: its matches and Rescue runs are numbered and coded "
        "there, and would collide with the other tournament's."
    )


class _LeagueAdminForm(forms.ModelForm):
    rescue_subleague = rescue_subleague_field()
    tiebreak_order = TiebreakOrderField(
        required=False,
        help_text="In order; none chosen = points only.",
    )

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
            "goal_diff_cap",
            "tiebreak_order",
        )

    def clean_tournament(self):
        tournament = self.cleaned_data["tournament"]
        if self.instance.pk and tournament.pk != self.instance.tournament_id:
            raise forms.ValidationError(_stays_in_tournament("league"))
        return tournament

    def clean(self):
        cleaned = super().clean()
        return clean_league_type_scoring(
            cleaned,
            instance=self.instance,
            add_error=self.add_error,
        )


class _StageAdminForm(forms.ModelForm):
    def clean_league(self):
        league = self.cleaned_data["league"]
        if self.instance.pk and league.tournament_id != self.instance.league.tournament_id:
            raise forms.ValidationError(_stays_in_tournament("stage"))
        return league


@admin.register(League)
class LeagueModelAdmin(TournamentLockMixin, admin.ModelAdmin):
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
            {
                "fields": (
                    "points_win",
                    "points_draw",
                    "points_loss",
                    "bye_home_goals",
                    "goal_diff_cap",
                    "tiebreak_order",
                )
            },
        ),
        ("Timestamps", {"fields": ("created_at",)}),
    )

    def get_fieldsets(self, request, obj=None):
        # The subleague is chosen once, on create; type is immutable afterwards.
        if obj is not None:
            return self.fieldsets
        return (
            *self.fieldsets[:2],
            ("Rescue", {"fields": ("rescue_subleague",)}),
            *self.fieldsets[2:],
        )

    def get_readonly_fields(self, request, obj=None):
        if obj is not None:
            return (*self.readonly_fields, "league_type")
        return self.readonly_fields

    def changeform_view(self, request, object_id=None, form_url="", extra_context=None):
        try:
            return super().changeform_view(request, object_id, form_url, extra_context)
        except MatchCodeTaken as taken:  # the changeform's transaction undid the save
            self.message_user(request, str(taken), messages.ERROR)
            return HttpResponseRedirect(request.get_full_path())

    def save_model(self, request, obj, form, change):
        # A new code renames the league's matches, as on the league form (E-03); the
        # changeform's transaction holds the lock and undoes the save if the rename fails.
        with renaming_matches(obj):
            super().save_model(request, obj, form, change)
        if not change:
            sport_app(obj.league_type).provision(
                obj, entry=None, subleague=form.cleaned_data.get("rescue_subleague")
            )


@admin.register(Stage)
class StageModelAdmin(TournamentLockMixin, admin.ModelAdmin):
    list_display = ("name", "league", "order", "league_app", "stage_type", "status")
    list_filter = ("status", "league_app", "stage_type", "league__tournament")
    list_select_related = ("league__tournament",)
    search_fields = ("name", "league__name", "league__tournament__name")
    autocomplete_fields = ("league",)
    readonly_fields = ("created_at",)
    form = _StageAdminForm


MESSAGING_CONTACT_FIELDS = frozenset({"discord_handle", "phone", "consent", "keep_after_archive"})
PERSON_CONTACT_FIELDS = frozenset({"name", "email"})
ARCHIVED_MESSAGING_MESSAGE = (
    "This tournament is archived, so team contacts' Discord handles, phone numbers and consent "
    "cannot be added or changed. Nothing was saved."
)


class TeamContactInline(admin.TabularInline):
    model = TeamContact
    form = TeamContactForm
    extra = 1
    fields = (
        "email",
        "name",
        "kind",
        "discord_handle",
        "phone",
        "consent",
        "keep_after_archive",
        "consent_at",
        "consent_by",
        "consent_source",
    )
    readonly_fields = ("consent_at", "consent_by", "consent_source")

    def get_formset(self, request, obj=None, **kwargs):
        formset = super().get_formset(request, obj, **kwargs)

        class UserFormSet(formset):
            def get_form_kwargs(self, index):
                return {**super().get_form_kwargs(index), "user": request.user}

            def clean(self):
                super().clean()
                check_unique_contact_emails(self)
                if not self._writes_messaging() or not self.instance.league_id:
                    return
                # The admin changeform is one transaction, so the lock lasts until the save.
                # refuse_archived is left at its default: archived tournaments are refused here.
                try:
                    lock_tournament(self.instance.league.tournament_id)
                except TournamentArchived as exc:
                    raise ValidationError(ARCHIVED_MESSAGING_MESSAGE) from exc

            def _writes_messaging(self):
                # A new name or email on a saved row is a new person: the form resets their
                # consent and records a fresh one from the ticked box, so it counts too.
                return any(
                    not form.cleaned_data.get("DELETE")
                    and (
                        MESSAGING_CONTACT_FIELDS.intersection(form.changed_data)
                        or (
                            form.instance.pk
                            and PERSON_CONTACT_FIELDS.intersection(form.changed_data)
                        )
                    )
                    for form in self.forms
                )

        return UserFormSet


@admin.register(Team)
class TeamModelAdmin(TournamentLockMixin, admin.ModelAdmin):
    inlines = [TeamContactInline]
    list_display = ("name", "league", "seed", "start_number")
    list_filter = ("league__tournament", "league")
    list_select_related = ("league__tournament",)
    search_fields = ("name", "league__name", "league__tournament__name")
    autocomplete_fields = ("league",)
    readonly_fields = ("created_at", "mentor_name", "mentor_email", "members")
    fieldsets = (
        (None, {"fields": ("league", "name", "created_at")}),
        ("Seeding", {"fields": ("seed", "start_number")}),
        ("Affiliation (staff only)", {"fields": ("organizations", "regions")}),
        ("Mentor / members (member-only)", {"fields": ("mentor_name", "mentor_email", "members")}),
        ("Advanced", {"fields": ("external_ref",), "classes": ("collapse",)}),
    )


class PickListAdminMixin:
    """No add/change/delete links beside a PickList: RelatedObjectLookups.js only refreshes a
    <select>, so a popup-added row would not show up."""

    def formfield_for_dbfield(self, db_field, request, **kwargs):
        formfield = super().formfield_for_dbfield(db_field, request, **kwargs)
        if formfield and isinstance(getattr(formfield.widget, "widget", None), PickList):
            formfield.widget = formfield.widget.widget  # unwrap RelatedFieldWidgetWrapper
        return formfield


class _FieldAdminForm(forms.ModelForm):
    """The load-bearing leagues check; the picker narrowing below is UX only."""

    class Meta:
        model = Field
        fields = ["tournament", "name", "short_name", "leagues"]
        widgets = {
            "leagues": PickList(
                group_by=lambda league: league.tournament.name, search_label="Search leagues"
            )
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        leagues = self.fields["leagues"]
        leagues.queryset = leagues.queryset.select_related("tournament")
        if len({lg.tournament_id for lg in leagues.queryset}) < 2:
            leagues.widget.group_by = None  # one tournament: headings add nothing

    def clean(self):
        cleaned = super().clean()
        tournament = cleaned.get("tournament")
        leagues = cleaned.get("leagues")
        error = tournament and leagues and _leagues_error(leagues, tournament.pk, "selected")
        if error:
            raise forms.ValidationError({"leagues": error})
        return cleaned


@admin.register(Field)
class FieldModelAdmin(TournamentLockMixin, PickListAdminMixin, admin.ModelAdmin):
    form = _FieldAdminForm
    list_display = ("name", "short_name", "tournament")
    list_filter = ("tournament",)
    list_select_related = ("tournament",)
    search_fields = ("name", "short_name", "tournament__name")
    autocomplete_fields = ("tournament",)
    readonly_fields = ("created_at",)

    def formfield_for_manytomany(self, db_field, request, **kwargs):
        field_id = request.resolver_match.kwargs.get("object_id")
        if db_field.name == "leagues" and field_id:
            kwargs["queryset"] = League.objects.filter(tournament__fields=field_id)
        return super().formfield_for_manytomany(db_field, request, **kwargs)


@admin.register(StageEntry)
class StageEntryModelAdmin(TournamentLockMixin, admin.ModelAdmin):
    list_display = ("team", "stage", "group", "seed", "status", "frozen_at")
    list_filter = ("status", "stage__league__tournament", "stage__league")
    list_select_related = ("team", "stage__league")
    search_fields = ("team__name", "stage__name", "stage__league__name")
    autocomplete_fields = ("stage", "team")
    readonly_fields = ("entered_at",)


class _PrivacyNoticeAdminForm(forms.ModelForm):
    """Measures and compares the text as it is stored, like a tournament's Settings page: a
    line break counts once (the browser sends two), and the site's current text is refused."""

    body = forms.CharField(
        required=False,
        strip=False,
        widget=forms.Textarea(attrs={"maxlength": NOTICE_MAX}),
        help_text="Plain text. A blank text means no notice is shown, and none is confirmed.",
    )

    class Meta:
        model = PrivacyNotice
        fields = ("body",)

    def clean_body(self) -> str:
        body = clean_text(self.cleaned_data["body"])
        if len(body) > NOTICE_MAX:
            raise ValidationError(NOTICE_TOO_LONG)
        if body == site_notice().body:
            raise ValidationError("This is the site's notice already.")
        return body


@admin.register(PrivacyNotice)
class PrivacyNoticeModelAdmin(admin.ModelAdmin):
    """The site's privacy notice, shown by every tournament without its own text. "Add" saves a
    new text; a saved one is never changed or deleted here, because volunteers confirmed it.
    A tournament's own text is saved on its Volunteer applications settings."""

    form = _PrivacyNoticeAdminForm
    list_display = ("__str__", "created_by")
    fields = ("body",)

    def get_queryset(self, request):
        return super().get_queryset(request).filter(tournament=None)

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def get_changeform_initial_data(self, request):
        return {"body": site_notice().body}

    def save_model(self, request, obj, form, change):
        # Saved as the Settings page saves a tournament's text; ``obj`` becomes the row for the
        # admin's log and message. The form refused the current text, but another admin can
        # save the same words after that check: then their row is the site's notice already.
        obj.pk = (save_notice(None, obj.body, by=request.user) or site_notice()).pk
        obj.refresh_from_db()


class FrozenOneToOneMixin:
    """Read-only OneToOne target on change: moving it collides with or strands a config row."""

    frozen_field = ""

    def get_readonly_fields(self, request, obj=None):
        readonly = tuple(super().get_readonly_fields(request, obj))
        if obj is None or self.frozen_field in readonly:
            return readonly
        return (*readonly, self.frozen_field)
