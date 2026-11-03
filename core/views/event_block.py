"""Event blocks: blocked periods, lunch windows and calendar notes (#388 B3).

A block with no leagues applies to every league and only hosts may change it; a block
limited to some leagues may be changed by whoever can edit the schedule of every one of them
(its sport committee, for one league). Every write re-checks the archive on the locked tournament row.
"""

from functools import cached_property
from itertools import groupby

from django.shortcuts import get_object_or_404
from django.views.generic import TemplateView
from django.views.generic.edit import CreateView, UpdateView

from core.archive_views import TournamentLockedPostMixin
from core.crud import ConfirmDeleteView, FormPageMixin
from core.forms.event_block import EventBlockForm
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
        leagues = list(block.leagues.all())
        if not leagues:
            return self.is_host
        return all(Cap.SCHEDULE_EDIT in self.staff.caps(league) for league in leagues)


class EventBlockListView(_BlockAccessMixin, TemplateView):
    template_name = "event_block/list.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        blocks = list(self.tournament.event_blocks.prefetch_related("leagues"))
        for block in blocks:
            block.editable = self.can_edit(block)
        ctx["days"] = [(day, list(rows)) for day, rows in groupby(blocks, key=lambda b: b.date)]
        ctx["can_add"] = self.is_host or bool(self.editable_leagues)
        return ctx


class _BlockObjectMixin(TournamentLockedPostMixin, _BlockAccessMixin):
    """Edit and delete: the gate is the block's own scope. A league block asks for
    ``schedule.edit`` in each of its leagues; a block for every league asks for a host."""

    required_caps = Cap.SCHEDULE_EDIT

    @cached_property
    def block(self):
        return get_object_or_404(
            self.tournament.event_blocks.prefetch_related("leagues"), pk=self.kwargs["pk"]
        )

    def capability_league(self):
        # The permission rule is in ``has_required_role``; this names a league for the gate.
        return next(iter(self.block.leagues.all()), None)

    def has_required_role(self, user, tournament) -> bool:
        return self.can_edit(self.block)

    def permission_denied_message(self) -> str:
        if self.block.is_global:
            return role_denied_message("hosts", self.tournament)
        return role_denied_message(
            "hosts and the editors of every league it covers", self.tournament
        )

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
        ``end``, optionally ``kind`` and ``leagues``); the form validates every value."""
        get = self.request.GET
        initial = super().get_initial()
        for param, name in (
            ("date", "date"),
            ("start", "starts_at"),
            ("end", "ends_at"),
            ("kind", "kind"),
            ("name", "name"),
        ):
            if get.get(param):
                initial[name] = get[param]
        if get.getlist("leagues"):
            initial["leagues"] = get.getlist("leagues")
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
        return (
            "Matches already placed stay where they are; the block just stops applying "
            "to automatic placement."
        )
