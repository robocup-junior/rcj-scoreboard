"""The Setup tab of the inspection hub: every league's robots per team, what a missing inspection
means, and its inspection points on one page.

One implementation inside and outside the setup wizard: the wizard's Inspection step is this
page. Each league is one block: "Robots per team", "Missing inspection", then its points (Point,
When, Checklist, actions) and "+ Add inspection point". Changes to the points are commands, each
its own POST that comes back to the league's block; the league's two settings save themselves
on change (one small form per league, no Save button).
A change that touches recorded inspections asks first, in a red box, and so does picking another
sport's checklist for a point (the add row asks the same in place).
"""

from django.contrib import messages
from django.db.models import Count
from django.http import HttpResponseBadRequest
from django.shortcuts import redirect
from django.views.generic import TemplateView

from core.archive_views import TournamentLockedPostMixin
from core.concurrency import (
    Stale,
    field_tokens,
    page_submitted,
    posted_token_matches,
    snapshot_token,
    token_matches,
)
from core.ids import parse_pk
from core.web.post_actions import PostActions
from core.web.widgets import league_label
from inspection import points
from inspection.hub import InspectionTabMixin
from inspection.models import (
    ChecklistTemplate,
    Inspection,
    InspectionPoint,
    LeagueInspection,
    Robot,
)
from inspection.sports import hooks_for


def _settings_tokens(profile) -> dict[str, str]:
    """A conflict token per league setting. One each, not one for both: the form saves itself on
    every change, so its second save may leave before the page of the first one is back."""
    return field_tokens(
        profile, {"robots_per_team": profile.robots_per_team, "on_missing": profile.on_missing}
    )


def _checklist_token(point) -> str:
    """The conflict token of the checklist ``point`` uses."""
    return snapshot_token(point, {"checklist": point.checklist_id})


class InspectionSetupView(TournamentLockedPostMixin, PostActions, InspectionTabMixin, TemplateView):
    template_name = "inspection/setup.html"
    active_tab = "setup"

    # -- what the page shows -------------------------------------------------------------

    def _league(self, abbrev):
        return next((lg for lg in self.leagues() if lg.abbrev == abbrev), None)

    def _blocks(self, *, confirm=None, add=None, stale=(), stale_point=None):
        """One block per league. ``stale_point``: the point whose new checklist was refused because
        it changed meanwhile; its row keeps the pick and the token it came with."""
        leagues = self.leagues()
        all_points = list(
            InspectionPoint.objects.filter(league__in=leagues, active=True).select_related(
                "checklist"
            )
        )
        recorded = dict(
            Inspection.objects.filter(point__in=all_points)
            .values("point")
            .annotate(n=Count("pk"))
            .values_list("point", "n")
        )
        checklist_ids = {p.checklist_id for p in all_points if p.checklist_id}
        users = points.users_of(checklist_ids)
        confirm = confirm or {}
        add = add or {}
        blocks = []
        for league in leagues:
            profile = getattr(league, "inspection_setup", None)
            mine = []
            for point in all_points:
                if point.league_id != league.pk:
                    continue
                shared = users.get(point.checklist_id, [])
                pick, token = point.checklist_id, _checklist_token(point)
                if point == stale_point:
                    post = self.request.POST
                    pick, token = post.get("checklist", ""), post.get("token", "")
                mine.append(
                    {
                        "point": point,
                        "selected": pick,
                        "token": token,
                        "records": recorded.get(point.pk, 0),
                        "edit_url": self.edit_url(point.checklist_id),
                        "shared_with": shared if len(shared) > 1 else [],
                    }
                )
            mine.sort(key=lambda row: (row["point"].order, row["point"].pk))
            blocks.append(
                {
                    "league": league,
                    "anchor": f"insp-{league.abbrev}",
                    "surplus_url": self._surplus_url(league, profile),
                    "default_checklist": points.default_checklist(self.tournament, league),
                    "inspectable": points.is_inspectable(league),
                    "profile": profile,
                    "settings": self._settings(league, profile, stale) if profile else None,
                    "robots_fixed": hooks_for(league.league_type).defaults.robots_fixed,
                    "points": mine,
                    "point_conflict": [str(Stale(stale_point))]
                    if stale_point is not None and stale_point.league_id == league.pk
                    else [],
                    "options": points.checklist_menu(self.tournament, league),
                    "confirm": confirm if confirm.get("abbrev") == league.abbrev else None,
                    "add": add if add.get("abbrev") == league.abbrev else None,
                }
            )
        return blocks

    def _settings(self, league, profile, stale):
        """What the league's settings form shows: the saved values or, when a save was refused
        because the settings of the ``stale`` profiles changed meanwhile, what was posted with the
        token it came with."""
        post = self.request.POST if stale else {}
        return {
            "robots_per_team": post.get(f"robots__{league.abbrev}", profile.robots_per_team),
            "on_missing": post.get(f"on_missing__{league.abbrev}", profile.on_missing),
            "token": post.get(
                f"token__{league.abbrev}", "|".join(_settings_tokens(profile).values())
            ),
            "conflict": [str(Stale(profile))] if profile in stale else [],
        }

    @staticmethod
    def _overwrites(post, profile, field) -> bool:
        """Whether saving ``field`` would replace a value the posted page did not show."""
        name = f"token__{profile.league.abbrev}"
        if not page_submitted(post, name):
            return False
        current = _settings_tokens(profile)
        seen = dict(zip(current, post.get(name, "").split("|"), strict=False))
        return not token_matches(current[field], seen.get(field))

    def _surplus_url(self, league, profile):
        """The sport's page for deleting robots above the league's robots per team."""
        return hooks_for(league.league_type).surplus_robots_url(league) if profile else None

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.setdefault("blocks", self._blocks())
        ctx["moments"] = InspectionPoint.Moment.choices
        ctx["on_missing_choices"] = LeagueInspection.OnMissing.choices
        ctx["page_url"] = self._page_url()
        if "assign" not in ctx:
            ctx["assign"] = self._assign_context()
        return ctx

    def _assign_context(self, stale_point=None):
        """The "Assign this checklist" pop-over when arriving with ``?assign=<id>``, or again with
        the pick and its token when ``stale_point`` changed since the page was loaded."""
        pk = parse_pk(self.request.GET.get("assign") or self.request.POST.get("assign_checklist"))
        if pk is None:
            return None
        checklist = ChecklistTemplate.objects.filter(
            pk=pk, tournament=self.tournament, archived=False
        ).first()
        if checklist is None:
            return None
        leagues = [
            lg
            for lg in self.leagues()
            if points.is_inspectable(lg) and lg.league_type == checklist.sport
        ]
        existing = list(
            InspectionPoint.objects.filter(league__in=leagues, active=True).select_related("league")
        )
        tokens = {f"token__{p.pk}": _checklist_token(p) for p in existing}
        if stale_point is not None:
            name = f"token__{stale_point.pk}"
            tokens[name] = self.request.POST.get(name, "")
            selected = stale_point.pk
        else:
            selected = existing[0].pk if existing else ""
        choices = [(lg.abbrev, league_label(lg)) for lg in leagues]
        return {
            "checklist": checklist,
            "points": [(p.pk, f"{p.league.abbrev} · {p.name}") for p in existing],
            "selected": selected,
            "tokens": tokens,
            "conflict": [str(Stale(stale_point))] if stale_point is not None else [],
            "leagues": choices,
            "league_selected": choices[0][0] if choices else "",
        }

    def _page_url(self, abbrev=""):
        url = self.url("inspection:setup")
        return f"{url}#insp-{abbrev}" if abbrev else url

    def _render(self, *, confirm=None, add=None):
        return self.render_to_response(
            self.get_context_data(blocks=self._blocks(confirm=confirm, add=add))
        )

    # -- commands ------------------------------------------------------------------------

    def do_assign(self, request):
        """Use a checklist for an existing point (red box when it has records) or a new one."""
        checklist = ChecklistTemplate.objects.filter(
            pk=parse_pk(request.POST.get("assign_checklist")) or 0,
            tournament=self.tournament,
            archived=False,
        ).first()
        if checklist is None:
            return HttpResponseBadRequest("Unknown checklist.")
        if request.POST.get("target") == "new":
            league = self._league(request.POST.get("new_league", ""))
            if league is None:
                return HttpResponseBadRequest("Unknown league.")
            try:
                point = points.add_point(
                    league,
                    name=request.POST.get("new_name", ""),
                    moment=request.POST.get("new_moment", ""),
                    checklist_id=checklist.pk,
                )
            except points.PointError as exc:
                messages.error(request, str(exc))
                sep = "&" if "?" in self._page_url() else "?"
                return redirect(f"{self._page_url()}{sep}assign={checklist.pk}")
            return self._added(request, league, point)
        point = self._point(request.POST.get("existing"))
        if point is None:
            return HttpResponseBadRequest("Unknown point.")
        if point.checklist_id != checklist.pk and not posted_token_matches(
            _checklist_token(point), request.POST, f"token__{point.pk}"
        ):
            return self.render_to_response(
                self.get_context_data(assign=self._assign_context(stale_point=point)), status=409
            )
        return self._use_checklist(request, point, checklist)

    def _point(self, raw) -> InspectionPoint | None:
        """The active point whose id is ``raw``, of a league the caller configures."""
        return (
            InspectionPoint.objects.filter(
                pk=parse_pk(raw) or 0, active=True, league__in=self.leagues()
            )
            .select_related("league", "checklist")
            .first()
        )

    def _back(self, league):
        return redirect(self._page_url(league.abbrev))

    def do_add_point(self, request):
        league = self._league(request.POST.get("league", ""))
        if league is None:
            return HttpResponseBadRequest("Unknown league.")
        name = request.POST.get("name", "")
        moment = request.POST.get("moment", "")
        checklist = request.POST.get("checklist", "")
        add = {"abbrev": league.abbrev, "name": name, "moment": moment, "checklist": checklist}
        try:
            chosen = points.live_checklist(league, checklist)
        except points.PointError:
            chosen = None  # add_point says "Pick a checklist."
        # Another sport's checklist: the add row asks first. The confirm names the checklist it
        # warned about, so picking a different one after the warning asks again, and an error
        # after the yes keeps it.
        warning = points.sport_warning(league, chosen)
        if warning:
            add["warned"] = chosen.pk
            if request.POST.get("confirm") != str(chosen.pk):
                return self._render(add={**add, "warning": warning})
        try:
            point = points.add_point(league, name=name, moment=moment, checklist_id=checklist)
        except points.PointError as exc:
            return self._render(add={**add, "error": str(exc)})
        return self._added(request, league, point)

    def _added(self, request, league, point):
        """Say so and go back. A point "before each occasion" puts today's matches or runs in
        front of the desk: the sport says how many (``OccasionKind.before_each_warning``)."""
        if point.moment == InspectionPoint.Moment.BEFORE_EACH:
            text = hooks_for(league.league_type).before_each_warning(league)
            if text:
                messages.warning(request, text)
        messages.success(request, f"Added {point.name} to {league.abbrev}.")
        return self._back(league)

    def do_set_checklist(self, request):
        point = self._point(request.POST.get("point"))
        if point is None:
            return HttpResponseBadRequest("Unknown point.")
        try:
            new = points.live_checklist(point.league, request.POST.get("checklist", ""))
        except points.PointError as exc:
            messages.error(request, str(exc))
            return self._back(point.league)
        if point.checklist_id != new.pk and not posted_token_matches(
            _checklist_token(point), request.POST
        ):
            return self.render_to_response(
                self.get_context_data(blocks=self._blocks(stale_point=point)), status=409
            )
        return self._use_checklist(request, point, new)

    def _use_checklist(self, request, point, new):
        """Switch ``point`` to the checklist ``new``: a red box asks first when the point has
        records or the checklist is another sport's."""
        league = point.league
        if point.checklist_id == new.pk:
            return self._back(league)
        records = points.records_of(point)
        warning = points.sport_warning(league, new)
        if (records or warning) and not request.POST.get("confirm"):
            return self._render(
                confirm={
                    "kind": "change",
                    "abbrev": league.abbrev,
                    "point": point,
                    "records": records,
                    "warning": warning,
                    "old": points.checklist_label(point.checklist) if point.checklist else "",
                    "new": new.name,
                    "checklist": new.pk,
                    "token": _checklist_token(point),
                }
            )
        points.set_checklist(point, new.pk)
        messages.success(request, f"{league.abbrev} · {point.name} now uses {new.name}.")
        return self._back(league)

    def do_remove_point(self, request):
        point = self._point(request.POST.get("point"))
        if point is None:
            return HttpResponseBadRequest("Unknown point.")
        league = point.league
        records = points.records_of(point)
        if records and not request.POST.get("confirm"):
            return self._render(
                confirm={
                    "kind": "remove",
                    "abbrev": league.abbrev,
                    "point": point,
                    "records": records,
                }
            )
        name = point.name
        outcome = points.remove_point(point)
        if outcome == "switched_off":
            messages.success(
                request,
                f"Removed the inspection point {name} from {league.abbrev}; its {records} "
                f"recorded inspection{'s' if records != 1 else ''} stay{'s' if records == 1 else ''}.",
            )
        else:
            messages.success(request, f"Removed the inspection point {name} from {league.abbrev}.")
        return self._back(league)

    def do_save_robots(self, request):
        """Validate every number first, then save: a refused save changes nothing."""
        leagues = self.leagues()
        inspected = [lg for lg in leagues if getattr(lg, "inspection_setup", None)]
        changes, missing, problems = [], [], []
        for league in inspected:
            profile = league.inspection_setup
            value = request.POST.get(f"on_missing__{league.abbrev}")
            if value in LeagueInspection.OnMissing.values and value != profile.on_missing:
                missing.append((profile, value))
            raw = request.POST.get(f"robots__{league.abbrev}")
            if raw is None or hooks_for(league.league_type).defaults.robots_fixed:
                continue
            try:
                number = points.clean_robots(raw)
            except points.PointError as exc:
                problems.append(f"{league.abbrev}: {exc}")
                continue
            if number != league.inspection_setup.robots_per_team:
                changes.append((league.inspection_setup, number))
        if problems:
            messages.error(
                request,
                "Not saved: robots per team must be 1 to 10 ("
                + "; ".join(problems)
                + "). Nothing else was changed.",
            )
            return redirect(self._page_url())
        writes = [(p, "on_missing") for p, _ in missing] + [
            (p, "robots_per_team") for p, _ in changes
        ]
        stale = {p for p, field in writes if self._overwrites(request.POST, p, field)}
        if stale:
            return self.render_to_response(
                self.get_context_data(blocks=self._blocks(stale=stale)), status=409
            )
        for profile, value in missing:
            profile.on_missing = value
            profile.save(update_fields=["on_missing"])
        surplus = None
        for profile, number in changes:
            profile.robots_per_team = number
            profile.save(update_fields=["robots_per_team"])
            if (
                surplus is None
                and Robot.objects.filter(team__league=profile.league, number__gt=number).exists()
            ):
                surplus = profile.league
        sent = [
            lg.abbrev
            for lg in inspected
            if f"robots__{lg.abbrev}" in request.POST or f"on_missing__{lg.abbrev}" in request.POST
        ]
        if sent:
            messages.success(request, f"Saved {', '.join(sent)}.")
        if surplus is not None:  # robots above the new number: offer to remove them
            url = hooks_for(surplus.league_type).surplus_robots_url(surplus)
            if url:
                messages.warning(
                    request, "Some robots are now above the profile. You can remove them here."
                )
                return redirect(url)
        return redirect(self._page_url())
