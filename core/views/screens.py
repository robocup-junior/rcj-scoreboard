"""Saved venue screens: the Screens page for organizers and the screen a TV opens.

A screen shows the pages of its configurations (its group's, when it is in a group) one after
another. The page shown follows the clock, not the TV: every screen of a group shows the same
configuration at the same moment, and a TV reloads when its page ends.
"""

from urllib.parse import urlencode

from django.contrib import messages
from django.db.models import Max, Q
from django.shortcuts import get_object_or_404, render
from django.utils import timezone
from django.utils.functional import cached_property
from django.views.generic import CreateView, TemplateView, UpdateView

from core.archive_views import TournamentLockedPostMixin
from core.calendar.screen import pages
from core.calendar.screen_setting import ALL_SHAPES, Setting, Shape
from core.forms.screens import ScreenConfigForm, ScreenForm, ScreenGroupForm
from core.mixins import CapabilityRequiredMixin
from core.models import Field, League, Screen, ScreenConfig, ScreenGroup, tournament_tz
from core.numbering import natural_name_key
from core.roles import Cap
from core.scopes import leagues_for
from core.views.venue_screen import ScreenVisibleMixin, screen_context
from core.web.crud import ConfirmDeleteView, FormPageMixin, UniqueRaceMixin

# How often a screen with nothing to show looks again.
EMPTY_REFRESH_SECONDS = 60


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
            own = pages(tournament, setting, shape, now)
            others = (len(pages(tournament, setting, other, now)) for other in shapes - {shape})
            slots = max(len(own), max(others, default=0))
            page_list.extend(own[slot % len(own)] for slot in range(slots))
        if not page_list:
            return render(
                request,
                "screens/empty.html",
                {
                    "tournament": tournament,
                    "screen": screen,
                    "refresh_seconds": EMPTY_REFRESH_SECONDS,
                },
            )
        index, seconds_left = clock_page(page_list, now)
        context = screen_context(
            request,
            tournament,
            shape,
            page_list,
            index,
            refresh_seconds=seconds_left,
            next_url=request.get_full_path(),
        )
        return self.render_to_response(self.get_context_data(screen=screen, **context))


def _shape_key(shape: Shape) -> str:
    return f"{shape.size}:{shape.orientation}"


class ScreenScope:
    """The rows a caller may manage: the configurations whose leagues are all leagues the
    caller sets up screens for (hosts: every league), then the screen groups and screens that
    show only those. A form saved by the caller can then never drop a row hidden from them."""

    def __init__(self, tournament, leagues):
        self.leagues = leagues
        foreign = tournament.screen_configs.filter(
            leagues__in=League.objects.filter(tournament=tournament).exclude(pk__in=leagues)
        )
        self.configs = tournament.screen_configs.exclude(pk__in=foreign)
        self.groups = tournament.screen_groups.exclude(configs__in=foreign)
        self.screens = tournament.screens.exclude(configs__in=foreign).exclude(
            group__in=tournament.screen_groups.exclude(pk__in=self.groups)
        )

    def rows(self, model):
        return {ScreenConfig: self.configs, ScreenGroup: self.groups, Screen: self.screens}[model]


class _ScopedMixin(CapabilityRequiredMixin):
    """Hosts manage every screen; a committee those of its own leagues (``ScreenScope``)."""

    required_caps = Cap.SCREENS_MANAGE

    @cached_property
    def scope(self) -> ScreenScope:
        return ScreenScope(
            self.tournament, leagues_for(self.request.user, self.tournament, Cap.SCREENS_MANAGE)
        )


class ScreensView(_ScopedMixin, TemplateView):
    """The screens, screen groups and configurations the caller may manage."""

    template_name = "screens/list.html"

    def get_context_data(self, **kwargs):
        scope = self.scope
        screens = list(
            scope.screens.select_related("group").prefetch_related("configs", "group__configs")
        )
        for screen in screens:
            screen.link = self.request.build_absolute_uri(
                self.url("tournament:saved_screen", code=screen.code)
            )
        rooms = sorted(self.tournament.fields.filter(group=Field.Group.ROOM), key=natural_name_key)
        for room in rooms:
            room.link = self.request.build_absolute_uri(
                self.url("tournament:venue_screen") + "?" + urlencode({"room": room.pk})
            )
        return super().get_context_data(
            screens=screens,
            rooms=rooms,
            groups=scope.groups.prefetch_related("screens", "configs"),
            configs=scope.configs.prefetch_related("leagues"),
            can_edit=not self.tournament.is_archived,
            **kwargs,
        )


class _RowMixin(TournamentLockedPostMixin, _ScopedMixin, FormPageMixin, UniqueRaceMixin):
    """One of the Screens page's rows: a screen, a screen group or a configuration."""

    noun = ""
    integrity_error_field = "name"
    integrity_error_message = "This name is already taken. Try a different one."

    def get_queryset(self):
        return self.scope.rows(self.model)

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "tournament": self.tournament, "scope": self.scope}

    def get_success_url(self):
        return self.url("tournament:screens")


class _CreateMixin(_RowMixin):
    def get_form_title(self):
        return f"Add {self.noun}"

    @property
    def submit_label(self):
        return f"Add {self.noun}"

    def form_valid(self, form):
        response = super().form_valid(form)
        if response.status_code == 302:
            messages.success(self.request, f"Added the {self.noun} {self.object.name}.")
        return response


class _UpdateMixin(_RowMixin):
    def get_form_title(self):
        return f"Edit {self.noun} {self.object.name}"

    def form_valid(self, form):
        response = super().form_valid(form)
        if response.status_code == 302:
            messages.success(self.request, f"Saved the {self.noun} {self.object.name}.")
        return response


class _DeleteView(_ScopedMixin, ConfirmDeleteView):
    noun = ""

    def get_queryset(self):
        return self.scope.rows(self.model)

    def get_success_url(self):
        return self.url("tournament:screens")

    def get_confirm_heading(self):
        return f"Delete the {self.noun} {self.object.name}?"

    def form_valid(self, form):
        name = self.object.name
        response = super().form_valid(form)
        messages.success(self.request, f"Deleted the {self.noun} {name}.")
        return response


class _ConfigPreviewMixin:
    """The configuration form beside a live preview: a frame of the ad hoc screen link with
    the form's values, at a shape's real size, scaled into the page
    (``static/js/screen_preview.js``)."""

    template_name = "screens/config_form.html"

    def preview_choices(self) -> tuple[list[tuple[str, str]], str]:
        """``(value, label)`` for the six shapes, then for the screens showing this
        configuration (``size:orient:code``, so each is its own choice); and the one picked
        first (the first such screen, else 42-60" widescreen)."""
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
    noun = "configuration"

    def form_valid(self, form):
        last = self.tournament.screen_configs.aggregate(last=Max("order"))["last"]
        form.instance.order = (last or 0) + 1
        return super().form_valid(form)


class ScreenConfigUpdateView(_ConfigPreviewMixin, _UpdateMixin, UpdateView):
    model = ScreenConfig
    form_class = ScreenConfigForm
    noun = "configuration"


class ScreenConfigDeleteView(_DeleteView):
    model = ScreenConfig
    noun = "configuration"

    def get_confirm_warning(self):
        return "Screens and groups showing it stop showing it."


class ScreenGroupCreateView(_CreateMixin, CreateView):
    model = ScreenGroup
    form_class = ScreenGroupForm
    noun = "screen group"


class ScreenGroupUpdateView(_UpdateMixin, UpdateView):
    model = ScreenGroup
    form_class = ScreenGroupForm
    noun = "screen group"


class ScreenGroupDeleteView(_DeleteView):
    model = ScreenGroup
    noun = "screen group"

    def get_confirm_warning(self):
        return "Its screens leave the group and show their own configurations again."


class ScreenCreateView(_CreateMixin, CreateView):
    model = Screen
    form_class = ScreenForm
    noun = "screen"


class ScreenUpdateView(_UpdateMixin, UpdateView):
    model = Screen
    form_class = ScreenForm
    noun = "screen"


class ScreenDeleteView(_DeleteView):
    model = Screen
    noun = "screen"

    def get_confirm_warning(self):
        return "Its link stops working; a TV showing it gets a page that is not found."
