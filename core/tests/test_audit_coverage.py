"""Every signal-skipping ORM write either audits explicitly or is allowlisted with a reason.

``bulk_create``, ``bulk_update`` and ``QuerySet.update()`` send no model signals, so
auditlog never sees them. A flagged call passes when its enclosing function also calls one
of ``AUDIT_HELPERS``, or when ``ALLOWED`` names it. A queryset held in a plain variable
(``qs.update()``) is not detected.
"""

import ast
from pathlib import Path

from django.conf import settings

ROOTS = ("core", "soccer", "rcj_scoreboard")
BULK_METHODS = {"bulk_create", "bulk_update"}
# ``X.update(...)`` counts as a queryset update when X is one of these calls or ``.objects``.
QUERYSET_METHODS = {"all", "exclude", "filter", "order_by", "select_for_update", "select_related"}
AUDIT_HELPERS = {"log_created", "log_row_changes", "log_result_change"}

ALLOWED = {
    "core/context_processors.py::_claim_pending_toasts": "PendingToast is UI delivery state, not audited",
}


def _call_name(node):
    return node.func.attr if isinstance(node.func, ast.Attribute) else None


def _is_unaudited_write(node):
    name = _call_name(node)
    if name in BULK_METHODS:
        return True
    if name != "update":
        return False
    receiver = node.func.value
    if isinstance(receiver, ast.Attribute):
        return receiver.attr == "objects"
    return isinstance(receiver, ast.Call) and _call_name(receiver) in QUERYSET_METHODS


class _CallsByFunction(ast.NodeVisitor):
    """Collect each function's own calls (not its nested functions'), keyed by qualname."""

    def __init__(self):
        self.scope = []
        self.calls = {}

    def _visit_scope(self, node, is_function):
        self.scope.append(node.name)
        if is_function:
            self.calls.setdefault(".".join(self.scope), [])
        self.generic_visit(node)
        self.scope.pop()

    def visit_ClassDef(self, node):
        self._visit_scope(node, is_function=False)

    def visit_FunctionDef(self, node):
        self._visit_scope(node, is_function=True)

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_Call(self, node):
        qualname = ".".join(self.scope)
        if qualname in self.calls:
            self.calls[qualname].append(node)
        self.generic_visit(node)


def _flagged_sites():
    """``{"path::qualname": audits_explicitly}`` for every function with a flagged call."""
    base = Path(settings.BASE_DIR)
    sites = {}
    for root in ROOTS:
        for path in sorted((base / root).rglob("*.py")):
            relative = path.relative_to(base)
            if {"tests", "migrations"} & set(relative.parts):
                continue
            visitor = _CallsByFunction()
            visitor.visit(ast.parse(path.read_text(), filename=str(path)))
            for qualname, calls in visitor.calls.items():
                if any(_is_unaudited_write(c) for c in calls):
                    names = {c.func.id for c in calls if isinstance(c.func, ast.Name)}
                    sites[f"{relative.as_posix()}::{qualname}"] = bool(names & AUDIT_HELPERS)
    return sites


def test_signal_skipping_writes_are_audited_or_allowlisted():
    unaudited = sorted(
        key for key, audited in _flagged_sites().items() if not audited and key not in ALLOWED
    )
    assert unaudited == [], (
        "These functions write through bulk_create/bulk_update/QuerySet.update(), which "
        "auditlog never sees. Log the rows with core.audit.log_created / log_row_changes / "
        "audited_update, or add the function to ALLOWED with a reason."
    )


def test_allowlist_has_no_stale_entries():
    sites = _flagged_sites()
    assert [key for key in ALLOWED if key not in sites] == []


def test_detector_flags_queryset_writes_and_ignores_dict_updates():
    def flagged(src):
        return _is_unaudited_write(ast.parse(src).body[0].value)

    assert flagged("Match.objects.filter(pk=1).update(x=1)")
    assert flagged("Match.objects.update(x=1)")
    assert flagged("stage.entries.filter(a=1).update(x=1)")
    assert flagged("Match.objects.bulk_create(rows)")
    assert not flagged("payload.update(x=1)")
    assert not flagged("groups[key].update(pair)")
