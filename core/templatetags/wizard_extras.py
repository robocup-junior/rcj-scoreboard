"""Template tags of the setup wizard: the bar on the normal pages, and the counts for the
dashboard banner and the sidebar badge (``core.setup.wizard``)."""

from django import template
from django.template.loader import render_to_string

from core.setup import wizard

register = template.Library()


@register.simple_tag
def wizard_pending(tournament) -> int:
    """How many setup steps are still open, skipped ones included: the same count as the
    dashboard banner and the to-do list (0 when the tournament has no wizard)."""
    return wizard.open_count(tournament) if tournament is not None else 0


@register.simple_tag(takes_context=True)
def wizard_bar(context) -> str:
    """The wizard bar for a tournament page, or "" when there is none to show.

    Shown to hosts while the bar is open. The page counts as "on the step" when it is one of
    the step's pages (and, in the league walk, the current league's); anywhere else the bar
    says the host left the wizard and offers the way back.
    """
    tournament = context.get("tournament")
    request = context.get("request")
    if (
        tournament is None
        or request is None
        or tournament.is_archived
        or not wizard.bar_open(tournament)
        or "tournament.settings" not in (context.get("nav_caps") or context.get("caps") or ())
    ):
        return ""
    leagues = context.get("nav_tournament_leagues")
    codes = [lg.abbrev for lg in leagues] if leagues is not None else None
    match = request.resolver_match
    view_name = getattr(match, "view_name", "") or ""
    kwargs = getattr(match, "kwargs", {}) or {}
    here = wizard.normalized(tournament, wizard.position(tournament), codes)
    page_step = wizard.step_for_page(view_name)
    # With no leagues the settings walk lands on the dashboard. Keep Skip and Continue there.
    if view_name == "tournament:dashboard" and here.step == wizard.WALK and not here.league:
        page_step = wizard.WALK
    on_step = page_step == here.step and (
        here.step != wizard.WALK or kwargs.get("abbrev", "") == here.league
    )
    previous, following = wizard.neighbours(tournament, here, codes)
    steps = wizard.STEPS
    number = wizard.KEYS.index(here.step) + 1
    league_count = len(codes) if codes is not None else None
    pills = []
    for i, step in enumerate(steps, start=1):
        state = wizard.status(tournament, step.key)
        pill = wizard.normalized(tournament, wizard.Position(step.key), codes)
        pills.append(
            {
                "step": step,
                "number": i,
                "status": state,
                "current": step.key == here.step,
                "locked": bool(wizard.blockers(tournament, step.key, league_count=league_count)),
                "league": pill.league,
            }
        )
    # What the page on show needs and lacks, whether or not the cursor is on it.
    warnings = []
    if page_step in wizard.BY_KEY:
        for need, reason in wizard.blockers(tournament, page_step, league_count=league_count):
            target = wizard.normalized(tournament, wizard.Position(need.key), codes)
            warnings.append(
                {"step": need, "reason": reason, "url": wizard.page_url(tournament, target)}
            )
    return render_to_string(
        "setup/_bar.html",
        {
            "tournament": tournament,
            "request": request,
            "here": here,
            "step": wizard.BY_KEY[here.step],
            "number": number,
            "total": len(steps),
            "on_step": on_step,
            "page_step": wizard.BY_KEY.get(page_step),
            "title_label": wizard.label(here),
            "previous": previous,
            "following": following,
            "following_label": wizard.label(following) if following else "",
            "is_last": here.step == wizard.LAST,
            "pills": pills,
            "warnings": warnings,
            "path": request.get_full_path(),
            "csrf_token": context.get("csrf_token"),
        },
    )


@register.simple_tag(takes_context=True)
def wizard_on_page(context, key: str) -> bool:
    """Whether the wizard bar is open and the page on show is a page of step ``key``: pages use
    it for a note that belongs to the step (the Teams page says registration is coming)."""
    tournament = context.get("tournament")
    request = context.get("request")
    if tournament is None or request is None or not wizard.bar_open(tournament):
        return False
    match = request.resolver_match
    return wizard.step_for_page(getattr(match, "view_name", "")) == key
