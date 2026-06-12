"""Turn a Plan into template-safe context for the web preview page."""


def plan_to_context(plan):
    warnings_by_kind = {}
    for w in plan.warnings:
        warnings_by_kind.setdefault(w.kind, []).append(w.message)
    t = plan.tournament
    return {
        "summary": plan.summary(),
        "tournament_name": t.name if t else "",
        "tournament_action": t.action.value if t else "",
        "timezone": t.timezone if t else "",
        "start_date": plan.tournament_start_date,
        "end_date": plan.tournament_end_date,
        "warning_count": len(plan.warnings),
        "warnings_by_kind": warnings_by_kind,
    }
