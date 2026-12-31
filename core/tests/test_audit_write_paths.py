"""Static half of the audit guard (``tests/audit_guard.py`` is the runtime half).

The runtime guard only sees writes a test runs. This scan reads the app code for writes that
skip auditlog's signals (``bulk_create``, ``bulk_update``, ``update()`` on a queryset, raw
SQL) and requires each one either to sit in a function that also writes a log entry, or to
be listed below with the reason it needs none. Writes on a model that auditlog does not
watch are skipped when the receiver names the model (``PendingToast.objects...``).

``update()`` is only recognised on an evident queryset (``X.objects...``, ``.filter(...)``):
``some_queryset.update(...)`` reads like ``dict.update`` and is left to the runtime guard.
On a named audited model, an ``update()`` that sets no audited field (a ``version`` bump)
is not a write the log misses. ``cls``/``self``/``type(self)`` name the enclosing class.
"""

import ast
from pathlib import Path

import pytest
from auditlog.registry import auditlog
from django.apps import apps

from core.activity.audit import audited_fields

pytestmark = pytest.mark.sweep

ROOT = Path(__file__).resolve().parents[2]
SCANNED = ("core", "soccer", "rescue", "rcj_scoreboard")

ALWAYS = {"bulk_create", "bulk_update", "raw", "_raw_delete", "update_batch", "cursor"}
QUERYSET_HOPS = {
    "objects",
    "_base_manager",
    "_default_manager",
    "filter",
    "exclude",
    "all",
    "select_for_update",
    "select_related",
    "order_by",
    "only",
    "defer",
}
#: Calls that write a change-log entry (``log_result_change`` wraps ``log_change``).
LOGGERS = {"log_bulk", "log_change", "log_create", "log_result_change"}

#: "path::function" -> why the signal-free write there needs no change-log entry.
NO_LOG_NEEDED = {
    "core/mail/volunteer_texts.py::link_draft_reminders": (
        "sets the internal recipient link of mail rows; no page shows it and mail is not audited"
    ),
    "core/health.py::healthz": "SELECT 1 liveness probe; writes nothing",
    "soccer/refplan/solve.py::one_solve_at_a_time": (
        "pg_try_advisory_lock / pg_advisory_unlock: a lock, no row is written"
    ),
    "soccer/services/live_push.py::push": (
        "pg_notify with the live score, for the open pages; no row is written"
    ),
    "soccer/catigoal/replay.py::Replay._apply_pairing": (
        "transient clear of the teams so none is in two rows at once; every row is then "
        "saved, which writes the audit entry (DEBUG-only replay of a past tournament)"
    ),
    "core/notifications/outbox.py::_hold": (
        "marks queued outbox rows with why they wait (sending is switched off, PUBLIC_BASE_URL is "
        "not set); the outbox row is itself the record and is not audit-registered"
    ),
    "core/notifications/outbox.py::drain": (
        "clears the 'sending is switched off' reason from queued outbox rows once sending is on "
        "again; the outbox row is itself the record and is not audit-registered"
    ),
    "core/notifications/push/drain.py::_requeue_stale": (
        "puts push rows of an unfinished attempt back in the queue or ends them; the push row is "
        "itself the record and is not audit-registered"
    ),
    "core/notifications/archive.py::drop_queued_mail": (
        "ends the unsent messages of an archived tournament; archiving is logged, and each "
        "outbox row is itself the record"
    ),
    "core/notifications/push/drain.py::_settle": (
        "writes the result of sending a push row onto the row, which is itself the record, as "
        "the mail outbox does"
    ),
    "core/notifications/push/drain.py::drain_push": (
        "sets and clears the 'sending is switched off' reason on queued push rows; the push row "
        "is itself the record and is not audit-registered"
    ),
    "core/app_api/devices.py::_signed_in": (
        "moves a person's own devices to the new key of their browser session; signing a device "
        "in and out is logged, the hash of its session never is"
    ),
    "rescue/maps/tile_library/stage_tiles.py::_add": (
        "copies library tiles into a stage; the caller (load, apply) writes the one summary "
        "entry (summarize), by design: loading tiles is one entry, not one per tile (Shape 40)"
    ),
    "rescue/maps/tile_library/stage_tiles.py::copy_stage": (
        "a copied tournament's stage gets its tiles; one summary entry (summarize) says so"
    ),
    "rescue/maps/tile_library/stage_tiles.py::apply": (
        "Update from the site library: updated copies are part of the one summary entry "
        "(summarize) the function writes"
    ),
    "rescue/maps/tile_library/stage_tiles.py::clear_missing_links": (
        "a rule change: links to missing inputs become none; one summary entry (summarize), by "
        "design (Shape 40)"
    ),
    "core/notifications/planner.py::_write": (
        "notification recipient/item states are derived planner cursors and delivery dedupe "
        "state, not user-authored tournament changes; delivery rows are separately processed"
    ),
}


def _root_and_hops(node):
    hops = []
    while True:
        if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "type" and node.args:
            node = node.args[0]  # type(self).objects
        elif isinstance(node, ast.Call):
            node = node.func
        elif isinstance(node, ast.Attribute):
            hops.append(node.attr)
            node = node.value
        elif isinstance(node, ast.Subscript):
            node = node.value
        else:
            return (node.id if isinstance(node, ast.Name) else None), hops


class _Scan(ast.NodeVisitor):
    def __init__(self, path, models):
        self.path, self.models = path, models
        self.stack, self.found = [], []  # found: (qualname, line, method)
        self.classes = []
        self.logging = {}

    def _visit_scope(self, node):
        self.stack.append(node.name)
        self.generic_visit(node)
        self.stack.pop()

    visit_FunctionDef = visit_AsyncFunctionDef = _visit_scope

    def visit_ClassDef(self, node):
        self.classes.append(node.name)
        self._visit_scope(node)
        self.classes.pop()

    def visit_Call(self, node):
        name = ".".join(self.stack) or "<module>"
        func = node.func
        callee = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
        if callee in LOGGERS:
            self.logging[name] = True
        if isinstance(func, ast.Attribute) and self._bypasses_signals(node):
            self.found.append((name, node.lineno, func.attr))
        self.generic_visit(node)

    def _bypasses_signals(self, call) -> bool:
        func = call.func
        if func.attr not in ALWAYS and func.attr != "update":
            return False
        root, hops = _root_and_hops(func.value)
        if root in ("cls", "self") and self.classes:
            root = self.classes[-1]
        model = self.models.get(root)
        if model is not None and not auditlog.contains(model):
            return False
        if func.attr != "update":
            return True
        if model is None:
            return bool(QUERYSET_HOPS & set(hops))
        audited = {
            name
            for f in audited_fields(model)
            if not getattr(f, "auto_now", False)
            for name in (f.name, f.attname)
        }
        sets = [keyword.arg for keyword in call.keywords]
        return None in sets or bool(audited & set(sets))  # None: ``**values``


def _scan(source: str, rel: str):
    """(``"path::function"``, line, method, whether that function logs) per signal-free write."""
    scan = _Scan(rel, {model.__name__: model for model in apps.get_models()})
    scan.visit(ast.parse(source, filename=rel))
    sites = []
    for name, line, method in scan.found:
        # A method's own log call counts, and so does one in an enclosing function.
        parts = name.split(".")
        logs = any(scan.logging.get(".".join(parts[:i])) for i in range(len(parts), 0, -1))
        sites.append((f"{rel}::{name}", line, method, logs))
    return sites


def _signal_free_writes():
    sites = []
    for package in SCANNED:
        for path in sorted((ROOT / package).rglob("*.py")):
            rel = path.relative_to(ROOT)
            if not {"tests", "migrations"} & set(rel.parts):
                sites += _scan(path.read_text(), rel.as_posix())
    return sites


def test_scan_tells_audited_bulk_writes_apart():
    source = """
def unlogged(match, objs, ctx):
    MatchReferee.objects.bulk_create(objs)
    Match.objects.filter(pk=match.pk).update(comment="x")
    match.stage.matches.filter(status="scheduled").update(field=None)
    PendingToast.objects.filter(pk=1).update(delivered_at=None)
    Match.objects.filter(pk=match.pk).update(version=F("version") + 1)
    ctx.update(a=1)

class Referee:
    def rename(self):
        type(self).objects.filter(pk=self.pk).update(experience_level="x")

    @classmethod
    def tidy(cls):
        cls.objects.filter(active=False).update(updated_at=None)

def logged(rows):
    Match.objects.bulk_update(rows, ["comment"])
    log_bulk(rows, action=1, changes_for=dict)
"""
    found = [(site, method, logs) for site, _, method, logs in _scan(source, "x.py")]
    assert found == [
        ("x.py::unlogged", "bulk_create", False),
        ("x.py::unlogged", "update", False),
        ("x.py::unlogged", "update", False),
        ("x.py::Referee.rename", "update", False),
        ("x.py::logged", "bulk_update", True),
    ]


def test_signal_free_writes_are_logged_or_explained_and_the_explained_ones_still_exist():
    sites = _signal_free_writes()
    unexplained = [
        f"{site}:{line} .{method}()"
        for site, line, method, logs in sites
        if not logs and site not in NO_LOG_NEEDED
    ]
    assert not unexplained, (
        "Writes that skip auditlog's signals, in functions that write no change-log entry. "
        "Log them (core.activity.audit.log_bulk / log_change) or list them in NO_LOG_NEEDED with the "
        "reason:\n  " + "\n  ".join(unexplained)
    )
    found = {site for site, *_ in sites}
    assert set(NO_LOG_NEEDED) <= found, set(NO_LOG_NEEDED) - found
