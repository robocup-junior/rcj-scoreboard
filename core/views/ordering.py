"""Sibling ``order`` handling for leagues and stages: append on create, drag-drop reorder.

Views supply ``order_parent()`` (the row whose lock serialises writers) and
``order_siblings()`` (the queryset being ordered under it). The tournament row is
locked first, with the archive re-checked on it (#213): a ``TournamentArchived``
answers 423 (``core.mixins.refusing_late_archive``).
"""

import json

from auditlog.models import LogEntry
from django.db import transaction
from django.db.models import Max
from django.http import HttpResponse, JsonResponse

from core.activity.audit import log_bulk, updated_changes
from core.archive import lock_tournament


def _lock_parent(view) -> None:
    """Tournament first (a no-op re-lock when it is the parent), then the order parent."""
    lock_tournament(view.tournament.pk)
    row = view.order_parent()
    type(row).objects.select_for_update().filter(pk=row.pk).get()


def _max_order(queryset) -> int:
    return queryset.aggregate(m=Max("order"))["m"] or 0


class AppendOrderMixin:
    """Create views: give the new row ``max(order) + 1`` under the parent's row lock."""

    def form_valid(self, form):
        with transaction.atomic():
            _lock_parent(self)
            form.instance.order = _max_order(self.order_siblings()) + 1
            return super().form_valid(form)


def _reindex(queryset, ordered_ids, actor) -> None:
    rows = list(queryset)
    # Park every row above the current max first so the per-parent unique
    # (order) constraint never fires mid-update, then assign 1..N.
    temp_base = _max_order(queryset) + len(ordered_ids) + 1
    for rank, pk in enumerate(ordered_ids, start=1):
        queryset.filter(pk=pk).update(order=temp_base + rank)
    for rank, pk in enumerate(ordered_ids, start=1):
        queryset.filter(pk=pk).update(order=rank)
    # update() skips auditlog's signals, so record the rows whose position changed.
    ranks = {pk: rank for rank, pk in enumerate(ordered_ids, start=1)}
    log_bulk(
        [row for row in rows if row.order != ranks[row.pk]],
        action=LogEntry.Action.UPDATE,
        actor=actor,
        changes_for=lambda row: updated_changes(row, order=ranks[row.pk]),
    )


class ReorderMixin:
    """POST ``{"ordered_ids": [pk, ...]}`` -> 204, or 400 with an ``error`` code.

    ``reorder_refusal(moved)`` may refuse a valid order: it gets the siblings whose
    position would change and returns a 400 response, or ``None`` to go ahead.
    """

    http_method_names = ["post", "options"]

    def reorder_refusal(self, moved):
        return None

    def post(self, request, *args, **kwargs):
        try:
            body = json.loads(request.body.decode("utf-8"))
        except json.JSONDecodeError, UnicodeDecodeError:
            return JsonResponse({"error": "invalid_json"}, status=400)

        ordered_ids = body.get("ordered_ids")
        if not isinstance(ordered_ids, list) or not all(isinstance(x, int) for x in ordered_ids):
            return JsonResponse({"error": "malformed_body"}, status=400)
        # Checked before the set diff: [1, 1, 2] vs {1, 2} would pass it.
        if len(ordered_ids) != len(set(ordered_ids)):
            return JsonResponse({"error": "duplicate_ids"}, status=400)

        with transaction.atomic():
            _lock_parent(self)
            queryset = self.order_siblings()
            current_ids = set(queryset.values_list("pk", flat=True))
            missing = sorted(current_ids - set(ordered_ids))
            extra = sorted(set(ordered_ids) - current_ids)
            if missing or extra:
                detail = {"missing": missing, "extra": extra}
                return JsonResponse({"error": "id_set_mismatch", "detail": detail}, status=400)
            ranks = {pk: rank for rank, pk in enumerate(ordered_ids, start=1)}
            moved = [row for row in queryset if row.order != ranks[row.pk]]
            refusal = self.reorder_refusal(moved)
            if refusal is not None:
                return refusal
            _reindex(queryset, ordered_ids, request.user)
        return HttpResponse(status=204)
