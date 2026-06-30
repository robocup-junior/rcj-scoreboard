"""Turn a Plan into template-safe context for the web preview page."""

# Warning kinds the host can act on before importing (supply a country, pick a
# timezone, accept a mismatch). Everything not listed here that is also not a
# "cannot import" kind falls back into this bucket, so a new warning kind is
# surfaced rather than silently hidden.
_RESOLUTION_KINDS = {
    "timezone_missing",
    "timezone_mismatch",
    "country_unresolved",
    "already_scored",
}
# Warning kinds for feed rows that cannot be imported at all (no decision will
# change that) — surfaced so the host knows exactly what was left out.
_CANNOT_KINDS = {
    "placeholder_dropped",
    "unknown_stage",
    "score_not_imported",
}

# Human-readable section headings per warning kind.
_KIND_LABELS = {
    "timezone_missing": "Timezone required (CatiGoal published none)",
    "timezone_mismatch": "Selected timezone differs from CatiGoal",
    "country_unresolved": "Country could not be resolved from CatiGoal",
    "already_scored": "Already scored on CatiGoal (imported as fixtures to play here)",
    "placeholder_dropped": "Dropped — fixtures with no teams assigned yet",
    "unknown_stage": "Skipped — stage type could not be recognized",
    "score_not_imported": "Score not imported (tied knockout)",
}


def _grouped(plan, kinds, *, default):
    """Return [{kind, label, messages}] for warnings in `kinds`, preserving
    first-seen order. `default=True` also captures any kind not classified as a
    'cannot import' kind, so unknown future kinds show up under resolution."""
    by_kind = {}
    for w in plan.warnings:
        in_set = w.kind in kinds
        is_fallback = default and w.kind not in _CANNOT_KINDS and w.kind not in _RESOLUTION_KINDS
        if in_set or is_fallback:
            by_kind.setdefault(w.kind, []).append(w.message)
    return [
        {"kind": k, "label": _KIND_LABELS.get(k, k), "messages": msgs}
        for k, msgs in by_kind.items()
    ]


def plan_to_context(plan):
    warnings_by_kind = {}
    for w in plan.warnings:
        warnings_by_kind.setdefault(w.kind, []).append(w.message)
    t = plan.tournament
    # Completed, non-bye matches only exist when the host opted into importing
    # scores; surface the count so the preview shows results are being brought in.
    scored_count = sum(1 for m in plan.matches if m.status == "completed" and not m.is_bye)

    # Issue #104/#107: split warnings into "needs your attention" vs "cannot be
    # imported", and carry the full per-row messages (e.g. the exact dropped
    # fixture numbers) instead of a bare count.
    needs_resolution = _grouped(plan, _RESOLUTION_KINDS, default=True)
    cannot_import = _grouped(plan, _CANNOT_KINDS, default=False)

    return {
        "summary": plan.summary(),
        "tournament_name": t.name if t else "",
        "tournament_action": t.action.value if t else "",
        "timezone": t.timezone if t else "",
        "start_date": plan.tournament_start_date,
        "end_date": plan.tournament_end_date,
        "warning_count": len(plan.warnings),
        "warnings_by_kind": warnings_by_kind,
        "scored_count": scored_count,
        "needs_resolution": needs_resolution,
        "cannot_import": cannot_import,
    }
