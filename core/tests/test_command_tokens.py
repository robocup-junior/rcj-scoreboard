"""Pin token checks on existing calendar commands, including inherited command views.

Read-only POST previews and writes to models without a token are explicit, reasoned exclusions.
"""

import ast
import inspect

from django.urls import URLPattern, get_resolver

from core import calendar_feed
from core.views import calendar_api


def command_views(patterns):
    """Resolve every mounted view, including commands defined outside calendar_api.py."""
    for pattern in patterns:
        if isinstance(pattern, URLPattern):
            view = getattr(pattern.callback, "view_class", None)
            if view and issubclass(view, calendar_api._Api) and hasattr(view, "post"):
                yield view
        else:
            yield from command_views(pattern.url_patterns)


def test_token_commands_check_before_writing():
    expected = {
        "CalendarMoveView",
        "CalendarSwapView",
        "CalendarUnplaceView",
        "CalendarShiftView",
        "CalendarEventMoveView",
        "CalendarPublishView",
        "CalendarMoveColumnView",
    }
    no_token = {
        "CalendarRemindersView": "ReminderRule has no version or updated_at column.",
        "SetupRemindersView": "ReminderRule has no version or updated_at column.",
        "EventPlanView": "Computes proposals only; no writes.",
        "EventProbeMarksView": "Computes marks only; no writes.",
    }
    # These dispatch by kind to the movers the sports register: each mover's write checks.
    delegated = {"CalendarMoveView": "move", "CalendarUnplaceView": "unplace"}
    delegated["CalendarShiftView"] = "shift"
    movers = [calendar_feed.mover(kind) for kind in ("match", "run")]
    views = set(command_views(get_resolver().url_patterns))
    assert expected <= {cls.__name__ for cls in views}
    for cls in views:
        name = cls.__name__
        assert name in expected or name in no_token, f"{name}: classify its token requirements"
        if name in expected:
            sources = [getattr(m, delegated[name]) for m in movers] if name in delegated else [cls]
            for source in sources:
                assert _checks_a_token(source), f"{name}: {source}"


def _checks_a_token(obj) -> bool:
    return any(
        isinstance(n, ast.Call)
        and (
            (isinstance(n.func, ast.Name) and n.func.id == "check_token")
            or (isinstance(n.func, ast.Attribute) and n.func.attr == "check_items")
        )
        for n in ast.walk(ast.parse(inspect.getsource(obj)))
    )
