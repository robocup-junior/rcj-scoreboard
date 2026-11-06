"""Field + FieldAvailability views. Reads are public-or-member; mutations are host-only.

A league's fields are the ones it may use (``Field.usable_by``, shared with the
scheduler): those listing it, plus the shared ones that list no league. The
tournament filter keeps a corrupt cross-tournament M2M row from leaking a
foreign field.

The tournament-level Fields page (``fields/``) lists every field of the tournament and runs
the same list, detail, create, edit, delete and window views through
``_TournamentFieldScope`` instead of ``_LeagueFieldScope``. Reading is open to everyone who
can see the tournament. A write, on either page, needs the fields capability for the whole
tournament (hosts and admins) or for every league the field serves. A role covers every
league of the caller's sport, so a committee of one sport cannot change another sport's
table, or move one into or out of a league it does not run.
"""

import datetime
from functools import cached_property

from auditlog.models import LogEntry
from django.contrib import messages
from django.db import IntegrityError, transaction
from django.db.models import Count
from django.shortcuts import get_object_or_404, redirect
from django.template.defaultfilters import pluralize
from django.views.generic import ListView, TemplateView, View
from django.views.generic.edit import CreateView, UpdateView

from core.archive_views import TournamentLockedPostMixin
from core.audit import created_changes, log_bulk
from core.crud import ConfirmDeleteView, FormPageMixin, UniqueRaceMixin
from core.field_routes import FIELD_ROUTES
from core.field_setup import (
    DEFAULT_PREFIX,
    MAX_BULK,
    NamesError,
    existing_prefix,
    numbered_names,
    save_names,
)
from core.forms.field import FieldAvailabilityForm, FieldForm
from core.mixins import (
    CapabilityRequiredMixin,
    LeagueScopedMixin,
    PublicOrMemberMixin,
    TournamentScopedMixin,
)
from core.models import Field, League, Tournament
from core.nav import NextUrlMixin, safe_next_url
from core.numbering import natural_name_key
from core.roles import Cap
from core.widgets import league_label
from soccer.models import FieldAvailability

SHARED_FIELD_WARNING = "This field is shared by every league in this tournament."


def shared_field_warning(field, consequence: str) -> str:
    """The delete-page warning for a field several leagues use, "" for a single-league one."""
    abbrevs = [lg.abbrev for lg in field.leagues.all()]
    if not abbrevs:
        return f"{SHARED_FIELD_WARNING} {consequence}"
    if len(abbrevs) > 1:
        return f"This field is shared by {', '.join(abbrevs)}. {consequence}"
    return ""


def _fields_pages(abbrevs: str) -> str:
    return f"the Fields {'pages' if ',' in abbrevs else 'page'} of {abbrevs}"


class _FieldScope:
    """What the field views need from the page they run on (a league's, or the tournament's).

    ``field_urls`` names the routes of that page for ``{% field_url %}``.
    """

    all_fields = False

    def scope_fields(self):
        raise NotImplementedError

    @cached_property
    def field(self) -> Field:
        return get_object_or_404(self.scope_fields(), pk=self.kwargs["pk"])

    @property
    def form_league(self):
        """The league whose page the form was opened from, if any."""
        return None

    def field_list_url(self) -> str:
        return self.url(self.route("list"))

    def field_detail_url(self) -> str:
        return self.url(self.route("detail"), pk=self.field.pk)

    def route(self, kind: str) -> str:
        return FIELD_ROUTES[self.all_fields][kind]

    def scope_context(self) -> dict:
        return {**super().scope_context(), "fields_all": self.all_fields}

    @cached_property
    def _tournament_leagues(self) -> list[League]:
        return list(self.tournament.leagues.all())

    @cached_property
    def _controlled_league_ids(self) -> frozenset[int]:
        """Leagues in which the caller holds the fields capability (a role covers every
        league of the caller's sport)."""
        return frozenset(
            lg.pk
            for lg in self._tournament_leagues
            if Cap.TOURNAMENT_FIELDS_MANAGE in self.staff.caps(lg)
        )

    def may_write(self, field: Field) -> bool:
        """Whether the caller may change ``field``, from a league's page or the tournament's.

        Hosts and admins hold every capability tournament-wide. Anyone else needs it in every
        league the field serves (a field with no league serves all of them), i.e. in every
        league of the caller's sport at least.
        """
        if self.staff.everything:
            return True
        if Cap.TOURNAMENT_FIELDS_MANAGE not in self.staff.caps(getattr(self, "league", None)):
            return False
        serves = {lg.pk for lg in field.leagues.all()} or {lg.pk for lg in self._tournament_leagues}
        return serves <= self._controlled_league_ids

    def writable_leagues(self):
        """The leagues a form may put a field in, or ``None`` for no limit."""
        if self.staff.everything:
            return None
        return [lg for lg in self._tournament_leagues if lg.pk in self._controlled_league_ids]


class _LeagueFieldScope(_FieldScope, LeagueScopedMixin):
    def scope_fields(self):
        return Field.usable_by(self.league)

    @property
    def form_league(self):
        return self.league


class _TournamentFieldScope(_FieldScope, TournamentScopedMixin):
    all_fields = True

    def scope_fields(self):
        return Field.objects.filter(tournament=self.tournament)


def _sorted_fields(queryset):
    """Annotated fields in number order ("Table 2" before "Table 10")."""
    fields = (
        queryset.annotate(availability_count=Count("availability"))
        .prefetch_related("leagues")
        # Meta.ordering is dropped from GROUP BY queries; the Python sort below orders them.
        .order_by("id")
    )
    return sorted(fields, key=natural_name_key)


class _FieldListContent:
    """What a Fields list page shows, whoever may open it (the tournament page's names editor
    shows the same list again after a refused save)."""

    template_name = "field/list.html"
    context_object_name = "fields"

    def get_queryset(self):
        fields = _sorted_fields(self.scope_fields())
        for field in fields:
            field.writable = self.may_write(field)
        return fields

    def get_context_data(self, **kwargs):
        league = getattr(self, "league", None)
        window = (league or self.tournament).time_window()
        return super().get_context_data(time_window=window, **kwargs)


class _FieldListBase(_FieldListContent, NextUrlMixin, PublicOrMemberMixin):
    pass


#: Fill availability refuses longer tournaments: a mistyped end date (a year or
#: a century out) would otherwise insert a window for every day of it.
MAX_FILL_DAYS = 31


class _FillAvailability(_LeagueFieldScope, CapabilityRequiredMixin, View):
    """POST: give each of this league's fields the league's daily window on every
    tournament day it has no window yet. Repeating it adds nothing new.

    Only fields listing this league, and that the caller may change (``may_write``), get one.
    """

    required_caps = Cap.TOURNAMENT_FIELDS_MANAGE
    http_method_names = ["post"]

    def post(self, request, *args, **kwargs):
        list_url = self.url("tournament:field_list")
        window = self.league.time_window()
        if window is None:
            messages.error(request, "Set the daily hours on the tournament or this league first.")
            return redirect(list_url)
        # Read under the tournament row lock taken by TournamentLockedPostMixin, so the
        # dates also reflect an edit made since the page loaded.
        tournament = Tournament.objects.get(pk=self.tournament.pk)
        span = (tournament.end_date - tournament.start_date).days + 1
        if span > MAX_FILL_DAYS:
            messages.error(
                request,
                f"This tournament runs {span} days, and filling works for up to "
                f"{MAX_FILL_DAYS}. Check its dates, or add the windows by hand.",
            )
            return redirect(list_url)
        days = [tournament.start_date + datetime.timedelta(days=n) for n in range(span)]
        # Fields listing this league only: a shared field serves other leagues' hours too.
        own = self.league.fields.filter(tournament_id=self.tournament.pk)
        fields = [f for f in own.prefetch_related("leagues") if self.may_write(f)]
        taken = set(
            FieldAvailability.objects.filter(
                field__in=fields, date__range=(tournament.start_date, tournament.end_date)
            ).values_list("field_id", "date")
        )
        new = [
            FieldAvailability(
                field=field, date=day, starts_at=window.starts_at, ends_at=window.ends_at
            )
            for day in days
            for field in fields
            if (field.pk, day) not in taken
        ]
        FieldAvailability.objects.bulk_create(new)
        log_bulk(
            new,
            action=LogEntry.Action.CREATE,
            actor=request.user,
            changes_for=created_changes,
        )
        if not fields:
            messages.info(request, "This league has no fields you can change yet.")
            return redirect(list_url)
        skipped = len(days) * len(fields) - len(new)
        text = f"Added {len(new)} availability window{pluralize(len(new))} of {window}."
        if skipped:
            text += f" Skipped {skipped} field-day{pluralize(skipped)} that already had a window."
        messages.success(request, text)
        return redirect(list_url)


class FieldFillAvailabilityView(TournamentLockedPostMixin, _FillAvailability):
    pass


class FieldListView(_FieldListBase, _LeagueFieldScope, ListView):
    pass


class _TournamentListEditor(_FieldListContent):
    template_name = "field/list_all.html"

    #: The names editor's unsaved state, set by ``TournamentFieldNamesView`` when it shows the
    #: page again (the typed names, the draft rows, a refusal).
    editor_state: dict | None = None

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        if Cap.TOURNAMENT_FIELDS_MANAGE in self.staff.caps():
            ctx["editor"] = self.editor_context(ctx["fields"])
        return ctx

    def editor_context(self, fields) -> dict:
        """What ``field/_names_editor.html`` shows: one text input per field, the draft rows
        (new names, created on Save) and the "several at once" form."""
        state = self.editor_state or {}
        typed = state.get("renames", {})
        labels = {str(lg.pk): lg.abbrev for lg in self._tournament_leagues}
        offered = (
            self._tournament_leagues if self.writable_leagues() is None else self.writable_leagues()
        )
        league_pick = [(lg.pk, league_label(lg)) for lg in offered]
        return {
            "rows": [
                {
                    "field": f,
                    "value": typed.get(f.pk, f.name),
                    "writable": f.writable,
                }
                for f in fields
            ],
            "drafts": [
                {
                    **d,
                    "label": ", ".join(labels.get(v, "?") for v in d["league"].split(",") if v)
                    or "any league",
                }
                for d in state.get("drafts", [])
            ],
            "error": state.get("error", ""),
            "prefix": state.get("prefix") or existing_prefix(self.tournament),
            "count": state.get("count", ""),
            "leagues": (
                self._tournament_leagues
                if self.writable_leagues() is None
                else self.writable_leagues()
            ),
            "league": state.get("league", ""),
            "league_pick": league_pick,
            "league_selected": [v for v in state.get("league", "").split(",") if v],
            "max_bulk": MAX_BULK,
        }


class TournamentFieldListView(
    _TournamentListEditor, _FieldListBase, _TournamentFieldScope, ListView
):
    pass


class _FieldDetailBase(NextUrlMixin, PublicOrMemberMixin):
    template_name = "field/detail.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["field"] = self.field
        ctx["can_write_field"] = self.may_write(self.field)
        ctx["availability"] = self.field.availability.order_by("date", "starts_at")
        return ctx


class FieldDetailView(_FieldDetailBase, _LeagueFieldScope, TemplateView):
    pass


class TournamentFieldDetailView(_FieldDetailBase, _TournamentFieldScope, TemplateView):
    pass


class _FieldWriteGate(CapabilityRequiredMixin):
    """The fields capability, and on the tournament-level pages also for this field's leagues.

    A create has no field yet: its form limits the leagues to the ones the caller controls.
    """

    required_caps = Cap.TOURNAMENT_FIELDS_MANAGE

    def holds(self, cap) -> bool:
        if not super().holds(cap):
            return False
        return "pk" not in self.kwargs or self.may_write(self.field)


class _FieldFormMixin(UniqueRaceMixin, FormPageMixin, NextUrlMixin, _FieldWriteGate):
    form_class = FieldForm
    template_name = "field/form.html"
    integrity_error_message = (
        "A field with this name already exists in this tournament. Try a different name."
    )

    def get_form_kwargs(self):
        return {
            **super().get_form_kwargs(),
            "tournament": self.tournament,
            "league": self.form_league,
            "writable_leagues": self.writable_leagues(),
        }

    def get_cancel_url(self):
        return self.with_next(self.field_list_url())

    def form_valid(self, form):
        response = super().form_valid(form)
        # A lost name race re-renders the form with an error: nothing was saved.
        if not form.errors and self.left_league:
            abbrevs = ", ".join(lg.abbrev for lg in form.chosen_leagues())
            messages.info(self.request, self.left_league_message(abbrevs))
        return response

    @cached_property
    def left_league(self) -> bool:
        """Whether the saved field is no longer one of this page's (so not listed on it)."""
        return not self.scope_fields().filter(pk=self.object.pk).exists()

    def left_league_message(self, abbrevs: str) -> str:
        raise NotImplementedError

    def left_league_url(self) -> str:
        # The field's pages under this league would 404 now: go back, or to the list.
        return safe_next_url(self.request) or self.field_list_url()


class _FieldCreateBase(TournamentLockedPostMixin, _FieldFormMixin):
    submit_label = "Create"

    def get_success_url(self):
        if self.left_league:
            return self.left_league_url()
        # Mid round-trip, the new field still needs a window: go to its detail page.
        if self.get_next_url():
            return self.with_next(self.url(self.route("detail"), pk=self.object.pk))
        return self.field_list_url()


class _FieldUpdateBase(TournamentLockedPostMixin, _FieldFormMixin):
    """The tournament lock keeps the form's "no unplayed matches of a removed league" check
    and the save on the same schedule, and re-checks the archive on the locked row."""

    def get_object(self, queryset=None):
        return self.field

    def get_form_title(self):
        return f"Edit field: {self.object.name}"

    def get_success_url(self):
        if self.left_league:
            return self.left_league_url()
        return self.with_next(self.field_detail_url())


# Create, edit and delete re-check the archive on the locked tournament row (#213).
class FieldCreateView(_FieldCreateBase, _LeagueFieldScope, CreateView):
    def get_form_title(self):
        return f"New field in {self.league.abbrev}"

    def left_league_message(self, abbrevs):
        return (
            f"{self.object.name} was created for {abbrevs}, so it is not listed on "
            f"{self.league.abbrev}'s Fields page. Find it on {_fields_pages(abbrevs)}."
        )


class FieldUpdateView(_FieldUpdateBase, _LeagueFieldScope, UpdateView):
    def left_league_message(self, abbrevs):
        return (
            f"{self.object.name} no longer plays in {self.league.abbrev}, so it is not "
            f"listed here any more. Find it on {_fields_pages(abbrevs)}."
        )


class TournamentFieldCreateView(_FieldCreateBase, _TournamentFieldScope, CreateView):
    def get_form_title(self):
        return "New field"


class TournamentFieldUpdateView(_FieldUpdateBase, _TournamentFieldScope, UpdateView):
    pass


class TournamentFieldNamesView(
    TournamentLockedPostMixin,
    _FieldWriteGate,
    _TournamentListEditor,
    _TournamentFieldScope,
    ListView,
):
    """``fields/names/``: POST of the names editor on the tournament Fields page, the same
    form whether the host got there from the sidebar or from the setup wizard.

    The editor shows every field as a text input plus the draft rows. ``add=one`` adds an empty
    draft row, ``add=bulk`` adds ``bulk_count`` names numbered after ``bulk_prefix`` (and shows
    them for editing); neither saves. Without ``add`` the page is saved: renamed fields are
    renamed, draft rows are created, all or nothing, and a name already in use is refused.
    Saving again never duplicates: a draft row named like a saved field is refused.
    """

    http_method_names = ["get", "post", "head", "options"]

    def get(self, request, *args, **kwargs):
        return redirect(self.field_list_url())

    def post(self, request, *args, **kwargs):
        post = request.POST
        writable = {f.pk for f in _sorted_fields(self.scope_fields()) if self.may_write(f)}
        renames = {
            int(key.removeprefix("existing_")): value
            for key, value in post.items()
            if key.startswith("existing_") and key.removeprefix("existing_").isdigit()
        }
        names = post.getlist("new")
        # "For" is a pick list: several leagues are kept as one comma list ("3,5"); none = any.
        league = ",".join(x for x in post.getlist("league") if x)
        draft_leagues = (
            post.getlist("new_league") if "new_league" in post else [league] * len(names)
        )
        draft_leagues += [""] * (len(names) - len(draft_leagues))
        # Each draft row remembers the league it was added for, so changing the "For" choice
        # for the next batch never moves the rows already queued.
        drafts = [{"name": n, "league": lg} for n, lg in zip(names, draft_leagues, strict=False)]
        state = {
            "renames": renames,
            "drafts": drafts,
            "league": league,
            "prefix": post.get("bulk_prefix", "").strip(),
            "count": post.get("bulk_count", ""),
        }
        add = post.get("add")
        if add:
            state["error"] = self._add_drafts(add, state)
            return self._show(state)
        draft_choice = [self._chosen_leagues(d["league"]) for d in drafts]
        if any(chosen is None for chosen in draft_choice):
            state["error"] = "Pick a league you manage for the new fields."
            return self._show(state)
        try:
            with transaction.atomic():
                renamed, made = save_names(
                    self.tournament,
                    renames=renames,
                    new_names=names,
                    new_leagues=draft_choice,
                    allowed=writable,
                )
        except NamesError as exc:
            state["error"] = str(exc)
            return self._show(state)
        except IntegrityError:
            state["error"] = "A name is already in use in this tournament. Try different names."
            return self._show(state)
        parts = []
        if made:
            names = ", ".join(f.name for f in made[:8])
            if len(made) > 8:
                names += f" and {len(made) - 8} more"
            parts.append(f"created {len(made)} field{pluralize(len(made))} ({names})")
        if renamed:
            parts.append(f"renamed {len(renamed)}")
        messages.success(request, f"Saved: {', '.join(parts)}." if parts else "Nothing changed.")
        # The anchor scrolls to the "Fields" heading, so the list of what now exists is in view.
        return redirect(f"{self.field_list_url()}#fields-list")

    def _show(self, state):
        self.editor_state = state
        self.object_list = self.get_queryset()
        return self.render_to_response(self.get_context_data())

    def _chosen_leagues(self, value):
        """The league the new fields serve: none (any league), one the caller may use, or None
        when the caller has to pick one (a committee cannot create "any league" fields)."""
        allowed = self.writable_leagues()
        wanted = [v for v in value.split(",") if v]
        if not wanted:
            return [] if allowed is None else None
        pool = allowed or self._tournament_leagues
        chosen = [next((lg for lg in pool if str(lg.pk) == v), None) for v in wanted]
        return None if any(lg is None for lg in chosen) else chosen

    def _add_drafts(self, add, state) -> str:
        if add == "one":
            state["drafts"] = [*state["drafts"], {"name": "", "league": state["league"]}]
            return ""
        prefix = state["prefix"] or DEFAULT_PREFIX
        state["prefix"] = prefix
        try:
            count = int(state["count"])
        except ValueError:
            count = 0
        if not 1 <= count <= MAX_BULK:
            return f"How many: enter a number from 1 to {MAX_BULK}."
        names = numbered_names(
            self.tournament, prefix, count, pending=[d["name"] for d in state["drafts"]]
        )
        state["drafts"] = [
            *state["drafts"],
            *({"name": n, "league": state["league"]} for n in names),
        ]
        state["count"] = ""
        return ""


class _FieldDeleteBase(TournamentLockedPostMixin, _FieldWriteGate):
    def get_object(self, queryset=None):
        return self.field

    def get_success_url(self):
        return self.field_list_url()

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        field = self.object
        parts = []
        if warning := shared_field_warning(field, "Deleting it removes it for all of them."):
            parts.append(warning)
        windows = field.availability.count()
        if windows:
            parts.append(
                f"This field has {windows} availability window(s); "
                "they will be removed along with the field."
            )
        else:
            parts.append("This field has no availability windows.")
        matches = field.matches.count()
        if matches:
            parts.append(f"{matches} match(es) on this field will lose their field.")
        else:
            parts.append("No matches are scheduled on this field.")
        ctx.update(
            confirm_heading=f"Delete field: {self.object.name}",
            confirm_warning=" ".join(parts),
            submit_label="Delete field",
        )
        return ctx


class FieldDeleteView(_FieldDeleteBase, _LeagueFieldScope, ConfirmDeleteView):
    pass


class TournamentFieldDeleteView(_FieldDeleteBase, _TournamentFieldScope, ConfirmDeleteView):
    pass


# Window create, edit and delete re-check the archive on the locked tournament row (#213).
class _AvailabilityMixin(TournamentLockedPostMixin, _FieldWriteGate):
    pk_url_kwarg = "aid"
    context_object_name = "window"

    def get_queryset(self):
        return self.field.availability.all()

    def get_success_url(self):
        return self.field_detail_url()

    def get_context_data(self, **kwargs):
        return super().get_context_data(field=self.field, **kwargs)


class _AvailabilityFormMixin(FormPageMixin, _AvailabilityMixin):
    form_class = FieldAvailabilityForm

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "field": self.field}

    def get_cancel_url(self):
        return self.field_detail_url()

    def form_valid(self, form):
        response = super().form_valid(form)
        for warning in form.warnings:
            messages.warning(self.request, warning)
        return response


class _AvailabilityCreateBase(NextUrlMixin, _AvailabilityFormMixin):
    submit_label = "Create"

    def get_form_title(self):
        return f"New window for {self.field.name}"

    def get_cancel_url(self):
        return self.with_next(self.field_detail_url())

    def get_success_url(self):
        # Adding a window completes the round-trip: consume ``next``.
        return safe_next_url(self.request) or self.field_detail_url()


class _AvailabilityUpdateBase(_AvailabilityFormMixin):
    def get_form_title(self):
        return f"Edit window on {self.object.date}"


class _AvailabilityDeleteBase(_AvailabilityMixin):
    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        window = self.object
        warning = "The field will lose this window of availability."
        if shared := shared_field_warning(
            self.field, "Every league loses this window of availability."
        ):
            warning = shared
        ctx.update(
            confirm_heading=(
                f"Delete availability window on {window.date:%Y-%m-%d} "
                f"({window.starts_at:%H:%M}-{window.ends_at:%H:%M})"
            ),
            confirm_warning=warning,
            submit_label="Delete window",
        )
        return ctx


class AvailabilityCreateView(_AvailabilityCreateBase, _LeagueFieldScope, CreateView):
    pass


class AvailabilityUpdateView(_AvailabilityUpdateBase, _LeagueFieldScope, UpdateView):
    pass


class AvailabilityDeleteView(_AvailabilityDeleteBase, _LeagueFieldScope, ConfirmDeleteView):
    pass


class TournamentAvailabilityCreateView(_AvailabilityCreateBase, _TournamentFieldScope, CreateView):
    pass


class TournamentAvailabilityUpdateView(_AvailabilityUpdateBase, _TournamentFieldScope, UpdateView):
    pass


class TournamentAvailabilityDeleteView(
    _AvailabilityDeleteBase, _TournamentFieldScope, ConfirmDeleteView
):
    pass
