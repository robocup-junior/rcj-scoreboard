"""Saved displays: the Displays page for organizers, the screen a TV opens and what a visitor's
Show opens.

A TV shows the pages of its displays (its TV group's, when it follows a group) one after
another. The page shown follows the clock, not the TV: every TV of a group shows the same
display at the same moment, and a TV reloads when its page ends.
"""

from datetime import timedelta
from urllib.parse import urlencode

from django.contrib import messages
from django.db.models import Max, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone, translation
from django.utils.functional import cached_property
from django.views import View
from django.views.generic import CreateView, TemplateView, UpdateView

from core.calendar.ready_displays import (
    NEXT_MATCHES,
    ROOM_DOORS,
    display_path,
    public_displays,
    ready_displays,
)
from core.calendar.screen import league_turns, paginate
from core.calendar.screen_setting import ALL_SHAPES, Setting, Shape
from core.forms.screens import ScreenConfigForm, ScreenForm, ScreenGroupForm
from core.i18n import choice
from core.mixins import CapabilityRequiredMixin, TournamentLockedPostMixin
from core.models import (
    Field,
    HiddenReadyDisplay,
    Screen,
    ScreenConfig,
    ScreenGroup,
    tournament_tz,
)
from core.numbering import natural_name_key
from core.roles import Cap
from core.scopes import ScreenScope, leagues_for
from core.views.venue_screen import ScreenVisibleMixin, screen_context
from core.web.crud import ConfirmDeleteView, FormPageMixin, UniqueRaceMixin
from soccer.services import overlay_key

# How often a screen with nothing to show looks again.
EMPTY_REFRESH_SECONDS = 60
# How often a TV's loads are written down (``core.calendar.screen_todo`` reads them).
SEEN_EVERY = timedelta(seconds=30)


def clock_page(page_list, now) -> tuple[int, int]:
    """The index of the page ``now`` falls on, and the seconds left on it.

    The pages run back to back from local midnight, each for its setting's seconds, so every
    screen showing ``page_list`` shows the same page at the same moment.
    """
    cycle = sum(page.setting.seconds for page in page_list)
    position = (now.hour * 3600 + now.minute * 60 + now.second) % cycle
    for index, page in enumerate(page_list):
        if position < page.setting.seconds:
            return index, page.setting.seconds - position
        position -= page.setting.seconds
    raise AssertionError("position is below the cycle")


class SavedScreenView(ScreenVisibleMixin, TemplateView):
    """``/t/<slug>/screen/<code>/``."""

    template_name = "calendar/screen.html"

    def get(self, request, *args, **kwargs):
        tournament = self.tournament
        screen = get_object_or_404(Screen, tournament=tournament, code=self.kwargs["code"])
        now = timezone.localtime(timezone.now(), tournament_tz(tournament))
        # Only a page that reloads itself is a TV: not a link someone tries once (no ``tv`` yet),
        # nor the Displays page's Open (``tv=0``). Anyone with the link can keep a dark TV off the
        # to-dos that way; nothing else depends on this time.
        query = request.GET.copy()
        query.setdefault("tv", "1")
        next_url = f"{request.path}?{query.urlencode()}"
        if request.GET.get("tv") == "1" and not tournament.is_archived:
            Screen.objects.filter(pk=screen.pk).filter(
                Q(last_seen_at__isnull=True) | Q(last_seen_at__lt=now - SEEN_EVERY)
            ).update(last_seen_at=now)
        shape = screen.shape()
        # A grouped screen keeps each configuration on for as many pages as the group's
        # largest page count for it, so a shape that needs fewer pages cannot run ahead.
        shapes = {shape}
        if screen.group_id:
            shapes.update(other.shape() for other in screen.group.screens.all())
        page_list = []
        for config in screen.shown_configs().prefetch_related("leagues"):
            setting = Setting.from_config(config)
            # A configuration whose leagues were all deleted shows nothing, never every league.
            if not setting.leagues:
                continue
            # The texts are made here, in this display's language: the TVs of a group share them.
            with translation.override(setting.language or translation.get_language()):
                turns = league_turns(tournament, setting, now)
                by_shape = {each: paginate(setting, turns, each) for each in shapes}
            own = by_shape[shape]
            slots = max(map(len, by_shape.values()))
            page_list.extend(own[slot % len(own)] for slot in range(slots))
        if not page_list:
            return render(
                request,
                "screens/empty.html",
                {
                    "tournament": tournament,
                    "screen": screen,
                    "refresh_seconds": EMPTY_REFRESH_SECONDS,
                    "next_url": next_url,
                },
            )
        index, seconds_left = clock_page(page_list, now)
        choice.fix(request, page_list[index].setting.language)
        context = screen_context(
            request,
            tournament,
            shape,
            page_list,
            index,
            refresh_seconds=seconds_left,
            next_url=next_url,
        )
        # The page counter is a link for people: the address without the TV's mark.
        if query["tv"] == "1":
            del query["tv"]
        context["turn_url"] = f"{request.path}?{query.urlencode()}"
        return self.render_to_response(self.get_context_data(screen=screen, **context))


def _shape_key(shape: Shape) -> str:
    return f"{shape.size}:{shape.orientation}"


class _ScopedMixin(CapabilityRequiredMixin):
    """Hosts manage every display; a committee those of its own leagues (``ScreenScope``)."""

    required_caps = Cap.SCREENS_MANAGE

    @cached_property
    def scope(self) -> ScreenScope:
        return ScreenScope(
            self.tournament, leagues_for(self.request.user, self.tournament, Cap.SCREENS_MANAGE)
        )


class ScreensView(_ScopedMixin, TemplateView):
    """The Displays page: the displays, TVs, TV groups and ready-made displays the caller may
    manage."""

    template_name = "screens/list.html"

    def get_context_data(self, **kwargs):
        scope = self.scope
        tournament = self.tournament
        preview = "" if tournament.is_public else "&preview=1"
        configs = list(scope.configs.prefetch_related("leagues"))
        languages = dict(choice.options())
        for config in configs:
            config.language_name = languages.get(config.language, "")
            config.open_url = display_path(tournament.slug, config) + preview
        screens = list(
            scope.screens.select_related("group").prefetch_related("configs", "group__configs")
        )
        for screen in screens:
            screen.path = self.url("tournament:saved_screen", code=screen.code)
            screen.link = self.request.build_absolute_uri(screen.path)
            # ``tv=0``: an organizer who looks is not taken for the TV.
            screen.open_url = f"{screen.path}?tv=0{preview}"
        managed = {lg.pk for lg in scope.leagues}
        language = choice.supported(self.request.GET.get("lang"))
        ready = ready_displays(tournament, language)
        for row in ready:
            row.link = self.request.build_absolute_uri(row.path)
            # Next matches has no preview; a room door is a venue screen.
            row.open_url = row.path + (
                "&preview=1" if row.group == ROOM_DOORS and not tournament.is_public else ""
            )
            row.can_tick = row.league_pks <= managed
        overlays = sorted(tournament.fields.filter(group=Field.Group.SOCCER), key=natural_name_key)
        key = overlay_key.key_for(tournament)
        for field in overlays:
            field.overlay_path = self.url("soccer:field_overlay", pk=field.pk)
            field.overlay_link = overlay_key.link_to(self, "soccer:field_overlay", key, pk=field.pk)
        return super().get_context_data(
            configs=configs,
            screens=screens,
            groups=scope.groups.prefetch_related("screens", "configs"),
            overlays=overlays,
            overlay_guide=overlay_key.link_to(self, "soccer:overlays", key),
            ready=ready,
            ready_groups=[
                (
                    [r for r in ready if r.group == NEXT_MATCHES],
                    NEXT_MATCHES,
                    "a list of the next matches, by field",
                    "",
                ),
                (
                    [r for r in ready if r.group == ROOM_DOORS],
                    ROOM_DOORS,
                    "the current and next interviews of a room",
                    "A room door shows on the public tournament page only once its room has a public interview.",
                ),
            ],
            ready_languages=[("", "The browser's"), *choice.options()] if languages else [],
            ready_language=language,
            open_groups=self.request.GET.get("open") == "groups",
            public_count=len(public_displays(tournament, ready)),
            ready_tickable=any(r.can_tick for r in ready),
            ready_locked=any(not r.can_tick for r in ready),
            can_edit=not tournament.is_archived,
            **kwargs,
        )


# Where a change lands on the Displays page: the card of its row; a TV group opens the fold.
_LANDING = {
    ScreenConfig: "#step-displays",
    Screen: "#step-tvs",
    ScreenGroup: "?open=groups#tv-groups",
}


class _RowScope(_ScopedMixin):
    """A view of one row of the Displays page: the caller's rows of its model, and back to the
    row's card after a change."""

    noun = ""

    def get_queryset(self):
        return self.scope.rows(self.model)

    def get_success_url(self):
        return self.url("tournament:screens") + _LANDING[self.model]


class _RowMixin(TournamentLockedPostMixin, _RowScope, FormPageMixin, UniqueRaceMixin):
    """One of the Displays page's rows: a TV, a TV group or a display."""

    integrity_error_field = "name"
    integrity_error_message = "This name is already taken. Try a different one."

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "tournament": self.tournament, "scope": self.scope}


class _CreateMixin(_RowMixin):
    def get_form_title(self):
        return f"Create {self.noun}"

    @property
    def submit_label(self):
        return f"Create {self.noun}"

    def form_valid(self, form):
        response = super().form_valid(form)
        if response.status_code == 302:
            messages.success(self.request, f"Created the {self.noun} {self.object.name}.")
        return response


class _UpdateMixin(_RowMixin):
    def get_form_title(self):
        return f"Edit {self.noun}: {self.object.name}"

    def form_valid(self, form):
        response = super().form_valid(form)
        if response.status_code == 302:
            messages.success(self.request, f"Saved the {self.noun} {self.object.name}.")
        return response


class _DeleteView(_RowScope, ConfirmDeleteView):
    def get_confirm_heading(self):
        return f"Delete the {self.noun} {self.object.name}?"

    def form_valid(self, form):
        name = self.object.name
        response = super().form_valid(form)
        messages.success(self.request, f"Deleted the {self.noun} {name}.")
        return response


class _ConfigPreviewMixin:
    """The display form beside a live preview: a frame of the ad hoc screen link with the
    form's values, at a shape's real size, scaled into the page
    (``static/js/screen_preview.js``)."""

    template_name = "screens/config_form.html"

    def preview_choices(self) -> tuple[list[tuple[str, str]], str]:
        """``(value, label)`` for the six shapes, then for the TVs showing this display
        (``size:orient:code``, so each is its own choice); and the one picked first (the first
        such TV, else 42-60" widescreen)."""
        choices = [(_shape_key(s), s.label) for s in ALL_SHAPES]
        picked = _shape_key(Shape())
        config = self.object
        if config is not None and config.pk:
            screens = (
                Screen.objects.filter(
                    Q(group__isnull=True, configs=config) | Q(group__configs=config)
                )
                .distinct()
                .order_by("name", "pk")
            )
            for i, screen in enumerate(screens):
                shape = screen.shape()
                value = f"{_shape_key(shape)}:{screen.code}"
                if i == 0:
                    picked = value
                choices.append((value, f"{screen.name} ({shape.label})"))
        return choices, picked

    def get_context_data(self, **kwargs):
        choices, picked = self.preview_choices()
        shape = Shape(*picked.split(":")[:2])
        query = {}
        if self.object is not None and self.object.pk:
            query = Setting.from_config(self.object).query()
        query |= {**shape.query(), "preview": "1"}
        return super().get_context_data(
            preview_base=self.url("tournament:venue_screen"),
            preview_src=f"{self.url('tournament:venue_screen')}?{urlencode(query)}",
            preview_shapes=choices,
            preview_picked=picked,
            preview_shape=shape,
            **kwargs,
        )


class ScreenConfigCreateView(_ConfigPreviewMixin, _CreateMixin, CreateView):
    model = ScreenConfig
    form_class = ScreenConfigForm
    noun = "display"

    def form_valid(self, form):
        last = self.tournament.screen_configs.aggregate(last=Max("order"))["last"]
        form.instance.order = (last or 0) + 1
        return super().form_valid(form)


class ScreenConfigUpdateView(_ConfigPreviewMixin, _UpdateMixin, UpdateView):
    model = ScreenConfig
    form_class = ScreenConfigForm
    noun = "display"


class ScreenConfigDeleteView(_DeleteView):
    model = ScreenConfig
    noun = "display"

    def get_confirm_warning(self):
        return "TVs and TV groups showing it stop showing it."


class ScreenGroupCreateView(_CreateMixin, CreateView):
    template_name = "screens/group_form.html"
    model = ScreenGroup
    form_class = ScreenGroupForm
    noun = "TV group"


class ScreenGroupUpdateView(_UpdateMixin, UpdateView):
    template_name = "screens/group_form.html"
    model = ScreenGroup
    form_class = ScreenGroupForm
    noun = "TV group"


class ScreenGroupDeleteView(_DeleteView):
    model = ScreenGroup
    noun = "TV group"

    def get_confirm_warning(self):
        return "Its TVs leave the group and show their own displays again."


class ScreenCreateView(_CreateMixin, CreateView):
    model = Screen
    form_class = ScreenForm
    template_name = "screens/tv_form.html"
    noun = "TV"


class ScreenUpdateView(_UpdateMixin, UpdateView):
    model = Screen
    form_class = ScreenForm
    template_name = "screens/tv_form.html"
    noun = "TV"


class ScreenDeleteView(_DeleteView):
    model = Screen
    noun = "TV"

    def get_confirm_warning(self):
        return "Its link stops working; a TV showing it gets a page that is not found."


class ReadyDisplayPublicView(TournamentLockedPostMixin, _ScopedMixin, View):
    """Step 3's Save: the Public ticks of the ready-made displays (Next matches, room doors).
    A row is posted as ``shown`` and, when ticked, as ``public``. Only a row that was shown and
    whose leagues the caller all sets up changes; any other key is left as it is."""

    http_method_names = ["post"]

    def locked_post(self, request, *args, **kwargs):
        shown = set(request.POST.getlist("shown"))
        public = set(request.POST.getlist("public"))
        managed = {lg.pk for lg in self.scope.leagues}
        for row in ready_displays(self.tournament):
            if row.key not in shown or not row.league_pks <= managed:
                continue
            if row.key in public:
                HiddenReadyDisplay.objects.filter(tournament=self.tournament, key=row.key).delete()
            else:
                HiddenReadyDisplay.objects.get_or_create(tournament=self.tournament, key=row.key)
        messages.success(request, "Saved the ready-made displays.")
        return redirect(self.url("tournament:screens") + "#step-ready")


class ShowDisplayView(ScreenVisibleMixin, View):
    """What a visitor's Show opens, in the same tab: the picked public display. Nothing picked
    (or a display no longer public) goes back to the tournament page."""

    http_method_names = ["get"]

    def get(self, request, *args, **kwargs):
        picked = request.GET.get("display", "")
        for display in public_displays(self.tournament):
            if display.key == picked:
                return redirect(display.path)
        return redirect(self.url("tournament:dashboard"))
