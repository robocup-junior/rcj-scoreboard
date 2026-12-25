from core.mixins import CapabilityRequiredMixin, PublicOrMemberMixin
from core.tests.access_matrix_declarations import (
    ANY_OF_CAPS,
    CAPABILITIES,
    EXCEPTIONS,
    GLOBAL,
    MEMBERS,
    PORTAL,
    PUBLIC,
    TOKEN,
    _global_kind,
)
from core.tests.access_matrix_helpers import GLOBAL_ROUTES, TOURNAMENT_ROUTES, route_class


def test_every_route_is_classified():
    """No route escapes the matrix, and the declarations agree with the views they describe."""
    problems = []
    for route in TOURNAMENT_ROUTES:
        try:
            klass = route_class(route)
        except AssertionError as exc:
            problems.append(str(exc))
            continue
        view = route.view
        is_public_view = issubclass(view, PublicOrMemberMixin)
        if is_public_view and klass not in ("public", "member", "token"):
            problems.append(f"{route.label}: PublicOrMemberMixin view missing from PUBLIC/MEMBERS")
        if klass in ("public", "member") and not is_public_view:
            problems.append(f"{route.label}: in {klass.upper()} but not a PublicOrMemberMixin view")
        if klass == "capability" and view.required_caps is None:
            problems.append(f"{route.label}: CapabilityRequiredMixin view without required_caps")
        if (
            klass in ("exception", "token", "portal")
            and issubclass(view, CapabilityRequiredMixin)
            and route.name not in ANY_OF_CAPS
        ):
            problems.append(f"{route.label}: plain capability view listed in {klass.upper()}")
    for route in GLOBAL_ROUTES:
        if _global_kind(route) is None:
            problems.append(f"{route.label}: root-mounted route missing from GLOBAL")
    names = {r.name for r in TOURNAMENT_ROUTES}
    for table, label in (
        (PUBLIC, "PUBLIC"),
        (MEMBERS, "MEMBERS"),
        (TOKEN, "TOKEN"),
        (PORTAL, "PORTAL"),
        (set(EXCEPTIONS), "EXCEPTIONS"),
        (set(CAPABILITIES), "CAPABILITIES"),
    ):
        problems += [f"{label} names no route: {n}" for n in sorted(table - names)]
    problems += [
        f"GLOBAL names no route: {n}" for n in sorted(set(GLOBAL) - {r.name for r in GLOBAL_ROUTES})
    ]
    assert not problems, "\n" + "\n".join(problems)
