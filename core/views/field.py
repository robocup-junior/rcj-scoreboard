"""Field views. Reads are public-or-member; mutations are host-only.

A league's fields are the ones it may use (``Field.usable_by``, shared with the
scheduler): those listing it, plus the shared ones that list no league. The
tournament filter keeps a corrupt cross-tournament M2M row from leaking a
foreign field.

The tournament-level Fields page (``fields/``) lists every field of the tournament and runs
the same list, detail, create, edit and delete views through
``_TournamentFieldScope`` instead of ``_LeagueFieldScope``. Reading is open to everyone who
can see the tournament. A write, on either page, needs the fields capability for the whole
tournament (hosts and admins) or for every league the field serves. A role covers every
league of the caller's sport, so a committee of one sport cannot change another sport's
table, or move one into or out of a league it does not run.
"""

from functools import cached_property

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.shortcuts import get_object_or_404, redirect
from django.template.defaultfilters import pluralize
from django.urls import reverse
from django.views import View
from django.views.generic import ListView
from django.views.generic.edit import CreateView, UpdateView

from core import field_types
from core.archive_views import TournamentLockedPostMixin
from core.calendar_component import Slice, app_page_context
from core.crud import ConfirmDeleteView, FormPageMixin, UniqueRaceMixin
from core.field_routes import FIELD_ROUTES
from core.field_setup import (
    DEFAULT_PREFIX,
    MAX_BULK,
    NamesError,
    add_fields,
    existing_prefix,
    save_names,
)
from core.forms.field import FieldForm
from core.mixins import (
    CapabilityRequiredMixin,
    LeagueScopedMixin,
    PublicOrMemberMixin,
    TournamentScopedMixin,
)
from core.models import Field, League
from core.nav import NextUrlMixin, safe_next_url
from core.numbering import natural_name_key
from core.roles import Cap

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
        league the field serves (a field with no league serves every league of its group), i.e.
        in every league of the caller's sport at least.
        """
        if self.staff.everything:
            return True
        if Cap.TOURNAMENT_FIELDS_MANAGE not in self.staff.caps(getattr(self, "league", None)):
            return False
        serves = {lg.pk for lg in field.leagues.all()} or {
            lg.pk for lg in self._tournament_leagues if Field.group_for(lg) == field.group
        }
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
        return Field.objects.filter(tournament=self.tournament, group=Field.Group.SOCCER)


def _sorted_fields(queryset):
    """Annotated fields in number order ("Table 2" before "Table 10")."""
    fields = queryset.prefetch_related("leagues").order_by("id")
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


class _FieldListBase(_FieldListContent, NextUrlMixin, PublicOrMemberMixin):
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
        ctx["locations"] = shared_locations(self.tournament)
        if Cap.TOURNAMENT_FIELDS_MANAGE in self.staff.caps():
            ctx["editor"] = self.editor_context(ctx["fields"])
            ctx["hours_calendar"] = True
            # The one calendar component in Hours mode under the list (CAL-1 a): every table,
            # no Events lane, with its "Full calendar" switch.
            ctx.update(
                app_page_context(
                    self.tournament,
                    self.staff,
                    self.request.GET,
                    self.request.get_full_path(),
                    slice=Slice(events_lane=False, paint=True, toggle=True),
                )
            )
        return ctx

    def editor_context(self, fields) -> dict:
        """What ``field/_names_editor.html`` shows: one text input per field (rename, then Save)
        and the "Add fields" form (name start, how many, type, league chips)."""
        state = self.editor_state or {}
        typed = state.get("renames", {})
        leagues = (
            self._tournament_leagues if self.writable_leagues() is None else self.writable_leagues()
        )
        ticked = set(state.get("leagues", []))
        return {
            "rows": [
                {
                    "field": f,
                    "value": typed.get(f.pk, f.name),
                    "writable": f.writable,
                }
                for f in fields
            ],
            "error": state.get("error", ""),
            "add_error": state.get("add_error", ""),
            "prefix": state.get("prefix") or existing_prefix(self.tournament),
            "count": state.get("count", "2"),
            "table_type": state.get("table_type", "other"),
            "table_types": field_types.choices(self.tournament),
            "leagues": [
                {"league": lg, "ticked": str(lg.pk) in ticked, "type": lg.table_type}
                for lg in leagues
            ],
            "used_names": [f.name for f in fields],
            "max_bulk": MAX_BULK,
        }


class TournamentFieldListView(
    _TournamentListEditor, _FieldListBase, _TournamentFieldScope, ListView
):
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


class _FieldFormBehaviour(UniqueRaceMixin, FormPageMixin, NextUrlMixin):
    """The field form, whoever may open it (the gate is the subclass's)."""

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


class _FieldFormMixin(_FieldFormBehaviour, _FieldWriteGate):
    pass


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
    and the save on the same schedule, and re-checks the archive on the locked row.

    There is one page per field (DET-1): ``field_detail``. A GET of the old edit URL redirects
    there; a POST to it still saves, so a form that was open before the change loses nothing."""

    def get_object(self, queryset=None):
        return self.field

    def get(self, request, *args, **kwargs):
        return redirect(self.with_next(self.field_detail_url()))

    def get_form_title(self):
        return f"Edit field: {self.object.name}"

    def get_success_url(self):
        if self.left_league:
            return self.left_league_url()
        return self.with_next(self.field_detail_url())


class _FieldPageBase(TournamentLockedPostMixin, _FieldFormBehaviour, PublicOrMemberMixin):
    """The one page of a field (DET-1): the edit form for whoever may change the field, the same
    page read-only (every input disabled, no Save, no Delete) for everyone else who may see the
    tournament. POST needs the fields capability; the tournament lock keeps the save and the
    "no unplayed matches of a removed league" check on one schedule."""

    @cached_property
    def can_write(self) -> bool:
        league = getattr(self, "league", None)
        return Cap.TOURNAMENT_FIELDS_MANAGE in self.staff.caps(league) and self.may_write(
            self.field
        )

    def check_write_permission(self) -> None:
        if not self.can_write:
            raise PermissionDenied(
                "Only organizers and the people who manage fields can change this field."
            )

    def get_object(self, queryset=None):
        return self.field

    def get_form(self, form_class=None):
        form = super().get_form(form_class)
        if not self.can_write:
            for form_field in form.fields.values():
                form_field.disabled = True
        return form

    def get_form_title(self):
        return self.field.name

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["field"] = self.field
        ctx["read_only"] = not self.can_write
        ctx["can_write_field"] = self.can_write
        return ctx

    def get_success_url(self):
        if self.left_league:
            return self.left_league_url()
        return self.with_next(self.field_detail_url())

    def get_cancel_url(self):
        return safe_next_url(self.request) or self.field_list_url()


class FieldDetailView(_FieldPageBase, _LeagueFieldScope, UpdateView):
    def left_league_message(self, abbrevs):
        return (
            f"{self.object.name} no longer plays in {self.league.abbrev}, so it is not "
            f"listed here any more. Find it on {_fields_pages(abbrevs)}."
        )


class TournamentFieldDetailView(_FieldPageBase, _TournamentFieldScope, UpdateView):
    pass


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
    """``fields/names/``: the POSTs of the tournament Fields page (and of the setup wizard step
    "Fields and tables", which is the same page).

    Without ``add`` the page saves the renames in the name inputs, all or nothing; a name
    already in use is refused. ``add=fields`` is the "Add fields" form: it creates ``count``
    fields "<name start> N" of the chosen type for the ticked leagues at once, numbered on from
    the highest number in use, and the list shows them. Neither action touches the other's
    unsaved input.
    """

    http_method_names = ["get", "post", "head", "options"]

    def get(self, request, *args, **kwargs):
        return redirect(self.field_list_url())

    def post(self, request, *args, **kwargs):
        if request.POST.get("add") == "fields":
            return self._add_fields(request)
        post = request.POST
        writable = {f.pk for f in _sorted_fields(self.scope_fields()) if self.may_write(f)}
        renames = {
            int(key.removeprefix("existing_")): value
            for key, value in post.items()
            if key.startswith("existing_") and key.removeprefix("existing_").isdigit()
        }
        state = {"renames": renames}
        try:
            with transaction.atomic():
                renamed, _made = save_names(
                    self.tournament, renames=renames, new_names=[], allowed=writable
                )
        except NamesError as exc:
            state["error"] = str(exc)
            return self._show(state)
        except IntegrityError:
            state["error"] = "A name is already in use in this tournament. Try different names."
            return self._show(state)
        messages.success(
            request, f"Saved: renamed {len(renamed)}." if renamed else "Nothing changed."
        )
        return redirect(f"{self.field_list_url()}#fields-list")

    def _add_fields(self, request):
        post = request.POST
        state = {
            "prefix": post.get("prefix", "").strip(),
            "count": post.get("count", "").strip(),
            "table_type": post.get("table_type", "other"),
            "leagues": post.getlist("leagues"),
        }
        error = self._check_add(state)
        if not error:
            allowed = self.writable_leagues()
            # These are soccer fields: only soccer leagues can play on them.
            pool = [
                lg
                for lg in (self._tournament_leagues if allowed is None else allowed)
                if Field.group_for(lg) == Field.Group.SOCCER
            ]
            chosen = [lg for lg in pool if str(lg.pk) in set(state["leagues"])]
            if len(chosen) != len(set(state["leagues"])):
                error = "Pick only leagues you manage."
            elif allowed is not None and not chosen:
                error = "Pick a league you manage for the new fields."
        if error:
            state["add_error"] = error
            return self._show(state)
        try:
            with transaction.atomic():
                made = add_fields(
                    self.tournament,
                    prefix=state["prefix"] or DEFAULT_PREFIX,
                    count=int(state["count"]),
                    table_type=state["table_type"],
                    leagues=chosen,
                )
        except NamesError as exc:
            state["add_error"] = str(exc)
            return self._show(state)
        except IntegrityError:
            state["add_error"] = "A name is already in use in this tournament. Try again."
            return self._show(state)
        names = ", ".join(f.name for f in made[:8])
        if len(made) > 8:
            names += f" and {len(made) - 8} more"
        messages.success(request, f"Added {len(made)} field{pluralize(len(made))} ({names}).")
        # The anchor scrolls to the "Fields" heading, so the list of what now exists is in view.
        return redirect(f"{self.field_list_url()}#fields-list")

    def _check_add(self, state) -> str:
        try:
            count = int(state["count"])
        except ValueError:
            count = 0
        if not 1 <= count <= MAX_BULK:
            return f"How many: enter a number from 1 to {MAX_BULK}."
        if state["table_type"] not in {
            value for value, _label in field_types.choices(self.tournament)
        }:
            return "Choose a field type."
        return ""

    def _show(self, state):
        self.editor_state = state
        self.object_list = self.get_queryset()
        return self.render_to_response(self.get_context_data())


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
                f"This field has {windows} set hours window(s); "
                "they will be removed along with the field."
            )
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


def shared_locations(tournament) -> list[Field]:
    """Rooms and other locations of ``tournament`` (``Field.SHARED_GROUPS``), listed under the
    fields on the tournament Fields page."""
    return sorted(
        Field.objects.filter(tournament=tournament, group__in=Field.SHARED_GROUPS),
        key=lambda f: (f.group != Field.Group.ROOM, natural_name_key(f)),
    )


class TournamentLocationView(TournamentLockedPostMixin, CapabilityRequiredMixin, View):
    """``fields/locations/<pk>/``: rename (``action=rename``, ``name``) or delete
    (``action=delete``) a room or other location. A location still held by a calendar item,
    match or run is not deleted: the message says what uses it."""

    required_caps = Cap.TOURNAMENT_FIELDS_MANAGE
    http_method_names = ["post", "options"]

    def locked_post(self, request, *args, **kwargs):
        location = get_object_or_404(
            Field, pk=kwargs["pk"], tournament=self.tournament, group__in=Field.SHARED_GROUPS
        )
        if request.POST.get("action") == "delete":
            self._delete(request, location)
        else:
            self._rename(request, location)
        return redirect(f"{_fields_page(self.tournament)}#locations")

    def _rename(self, request, location):
        name = " ".join(request.POST.get("name", "").split())
        if not name:
            messages.error(request, "Enter a name for the location.")
            return
        if name == location.name:
            messages.success(request, "Nothing changed.")
            return
        taken = Field.objects.filter(tournament=self.tournament, name__iexact=name).exclude(
            pk=location.pk
        )
        if taken.exists() or len(name) > Field._meta.get_field("name").max_length:
            messages.error(request, f"{name!r} is already in use or too long; pick another name.")
            return
        old = location.name
        location.name = name
        location.save(update_fields=["name"])
        messages.success(request, f"Renamed {old} to {name}.")

    def _delete(self, request, location):
        uses = [
            (location.team_events.count(), "calendar item"),
            (location.matches.count(), "match"),
            (location.rescue_runs.count(), "run"),
        ]
        used = [
            f"{n} {word}{pluralize(n, 'es' if word == 'match' else 's')}" for n, word in uses if n
        ]
        if used:
            messages.error(
                request,
                f"{location.name} is not deleted: it is used by {', '.join(used)}. Move them "
                "to another location first.",
            )
            return
        name = location.name
        location.delete()
        messages.success(request, f"Deleted {name}.")


def _fields_page(tournament) -> str:
    return reverse("tournament:field_list_all", kwargs={"slug": tournament.slug})
