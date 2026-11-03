"""Event blocks: blocked periods, lunch windows and calendar notes (#388 B3).

A block with no league applies to every league and only hosts may change it; a block
scoped to a league may also be changed by whoever can edit that league's schedule (its
sport committee). Every write re-checks the archive on the locked tournament row.
"""

from functools import cached_property
from itertools import groupby

from django.shortcuts import get_object_or_404
from django.views.generic import TemplateView
from django.views.generic.edit import CreateView, UpdateView

from core.archive_views import TournamentLockedPostMixin
from core.crud import ConfirmDeleteView, FormPageMixin
from core.forms.event_block import EventBlockForm
from core.ical.apply import record_hand_deletion
from core.mixins import CapabilityRequiredMixin, role_denied_message
from core.nav import safe_next_url
from core.roles import Cap


class _BlockAccessMixin(CapabilityRequiredMixin):
    """Page gate: anyone who can see the schedule; writers need ``schedule.edit`` somewhere.
    ``can_edit`` is the per-block rule."""

    required_caps = {"GET": Cap.SCHEDULE_VIEW, "POST": Cap.SCHEDULE_EDIT}

    @cached_property
    def editable_leagues(self):
        return [
            league
            for league in self.tournament.leagues.all()
            if Cap.SCHEDULE_EDIT in self.staff.caps(league)
        ]

    @cached_property
    def is_host(self) -> bool:
        return Cap.TOURNAMENT_SETTINGS in self.staff.caps()

    def can_edit(self, block) -> bool:
        if block.league_id is None:
            return self.is_host
        return Cap.SCHEDULE_EDIT in self.staff.caps(block.league)


class EventBlockListView(_BlockAccessMixin, TemplateView):
    template_name = "event_block/list.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        blocks = list(self.tournament.event_blocks.select_related("league", "source"))
        for block in blocks:
            block.editable = self.can_edit(block)
        ctx["days"] = [(day, list(rows)) for day, rows in groupby(blocks, key=lambda b: b.date)]
        ctx["can_add"] = self.is_host or bool(self.editable_leagues)
        return ctx


class _BlockObjectMixin(TournamentLockedPostMixin, _BlockAccessMixin):
    """Edit and delete: the gate is the block's own scope. A league block asks for
    ``schedule.edit`` in that league; a block for every league asks for a host."""

    required_caps = Cap.SCHEDULE_EDIT

    @cached_property
    def block(self):
        return get_object_or_404(
            self.tournament.event_blocks.select_related("league"), pk=self.kwargs["pk"]
        )

    def capability_league(self):
        return self.block.league

    def has_required_role(self, user, tournament) -> bool:
        if self.block.league_id is None:
            return self.is_host
        return super().has_required_role(user, tournament)

    def permission_denied_message(self) -> str:
        if self.block.league_id is None:
            return role_denied_message("hosts", self.tournament)
        return super().permission_denied_message()

    def get_object(self, queryset=None):
        return self.block

    def get_success_url(self):
        # The calendar sends people here with ``next`` so they land back on it.
        return safe_next_url(self.request) or self.url("tournament:event_block_list")


class _BlockFormMixin(FormPageMixin):
    form_class = EventBlockForm
    template_name = "event_block/form.html"

    def get_form_kwargs(self):
        return {
            **super().get_form_kwargs(),
            "tournament": self.tournament,
            "leagues": self.editable_leagues,
            "can_global": self.is_host,
        }

    def get_cancel_url(self):
        return safe_next_url(self.request) or self.url("tournament:event_block_list")


class EventBlockCreateView(
    _BlockFormMixin, TournamentLockedPostMixin, _BlockAccessMixin, CreateView
):
    """Anyone who can edit some league's schedule; the form offers the leagues they can edit
    (and "every league" only to hosts)."""

    required_caps = Cap.SCHEDULE_EDIT
    submit_label = "Add block"

    def get_form_title(self):
        return "New event block"

    def get_initial(self):
        """The calendar pre-fills a block from the range picked on it (``date``, ``start``,
        ``end``, optionally ``kind`` and ``league``); the form validates every value."""
        get = self.request.GET
        initial = super().get_initial()
        for param, name in (
            ("date", "date"),
            ("start", "starts_at"),
            ("end", "ends_at"),
            ("kind", "kind"),
            ("league", "league"),
            ("name", "name"),
        ):
            if get.get(param):
                initial[name] = get[param]
        return initial

    def get_success_url(self):
        return safe_next_url(self.request) or self.url("tournament:event_block_list")


class EventBlockUpdateView(_BlockFormMixin, _BlockObjectMixin, UpdateView):
    def get_form_title(self):
        return f"Edit block: {self.object.name}"


class EventBlockDeleteView(_BlockObjectMixin, ConfirmDeleteView):
    submit_label = "Delete block"

    def get_confirm_heading(self):
        return f"Delete block: {self.object.name}"

    def get_confirm_warning(self):
        text = (
            "Matches already placed stay where they are; the block just stops applying "
            "to automatic placement."
        )
        if self.object.source_event_id:
            text += (
                " It was imported from a calendar: it stays deleted when the calendar syncs, "
                "and you can bring it back from the calendar's page (Hidden by hand)."
            )
        return text

    def form_valid(self, form):
        # Runs inside the locked transaction of ``ConfirmDeleteView.post``.
        record_hand_deletion(self.object, actor=self.request.user)
        return super().form_valid(form)
