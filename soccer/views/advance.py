"""Advance a source stage into its target stage.

Two ways in, over the same services. The one-click path is preview, confirm (seed, generate),
report. The wizard walks the same work in steps (Teams, Seeding, Pairings, Generate,
Placement): each step offers its default, can be skipped with "Next", and keeps its state in
the target stage's own entries, so the host can leave and come back. Whether a stage can be
advanced into at all comes from ``services.advance.advance_state`` for the league page and every
step alike. Each write commits on its own, so a later failure keeps earlier writes."""

import hashlib
from contextlib import suppress
from dataclasses import dataclass, field, replace
from urllib.parse import urlencode

from django.contrib import messages
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, ngettext, pgettext
from django.views.generic import TemplateView

from core.mixins import CapabilityRequiredMixin, SoccerStageMixin, StageScopedMixin
from core.models import Team
from core.roles import Cap
from core.web.actions import SessionReportMixin, StageActionView, StageReportView, match_count
from soccer.fixtures import GENERATED_MATCH_COUNT_ATTR, FillNeedsConfirmation, generate_fixtures
from soccer.fixtures.common import FixtureGenerationError
from soccer.fixtures.proposal import GeneratedBracket
from soccer.models import Match
from soccer.results.scoring import counted_note_context
from soccer.services.advance import (
    AdvanceState,
    active_entries,
    advance_state,
    discard_source_planned_rounds,
    placement_summary,
    ranked_order,
    save_seed_order,
    save_team_selection,
    tie_rows,
)
from soccer.services.auto_seed import (
    AutoSeedError,
    _deserialize_cut_snapshot,
    _serialize_cut_snapshot,
)
from soccer.stages.run_state import IneligibilityReason as Reason
from soccer.views.fixture_preview import confirmed_kinds, fill_confirm_context, parse_edits
from soccer.views.fixtures import StageGenerateFixturesView, build_plan, generated_match_count


@dataclass
class _AdvanceReport:
    seeded_count: int = 0
    tied_at_cut_names: list[str] = field(default_factory=list)
    generated_count: int = 0
    # {code, section, home, away} per generated match, readable ("Winner SF1 vs Winner SF2").
    matches: list[dict] = field(default_factory=list)
    seeded: list[dict] = field(default_factory=list)  # {seed, team}
    failed_step: str | None = None
    failure_message: str = ""


_REPORT_PREFIX = "advance_report_"


STEPS = (
    ("teams", gettext_lazy("Teams"), "soccer:advance_preview"),
    ("seeding", gettext_lazy("Seeding"), "soccer:advance_seeding"),
    ("pairings", gettext_lazy("Pairings"), "soccer:advance_pairings"),
    ("generate", gettext_lazy("Generate"), "soccer:advance_generate"),
    ("placement", gettext_lazy("Scheduling"), "soccer:advance_placement"),
)


class _Wizard:
    """The step bar and the shared readiness check of every Advance step."""

    step = ""

    def step_context(self) -> dict:
        index = [key for key, _label, _name in STEPS].index(self.step)
        # Going back is possible until Generate; after it the stage has fixtures.
        can_go_back = self.step != "placement"
        # A step is ticked when it was passed; "Teams" only once teams were actually chosen.
        has_teams = bool(active_entries(self.stage))
        return {
            "wizard_steps": [
                {
                    "number": i,
                    "label": label,
                    "current": key == self.step,
                    "done": i < index + 1 and (key != "teams" or has_teams),
                    "url": self.url(name) if can_go_back and i <= index + 1 else "",
                }
                for i, (key, label, name) in enumerate(STEPS, start=1)
            ],
            "state_url": self.url("soccer:advance_preview"),
        }

    def get_context_data(self, **kwargs):
        return super().get_context_data(**self.step_context(), **kwargs)

    def ready(self) -> tuple[AdvanceState, object | None]:
        """``(state, redirect)``: the redirect is set when this stage cannot be advanced into.

        Stage already has fixtures: on to Placement. Anything else sends the host to the
        Teams page, which says why.
        """
        state = advance_state(self.stage)
        if state.is_eligible:
            return state, None
        if state.reason == Reason.TARGET_HAS_MATCHES.value and self.step != "placement":
            return state, redirect(self.url("soccer:advance_placement"))
        if self.step != "teams":
            messages.error(self.request, state.reason_copy)
        return state, redirect(self.url("soccer:advance_preview"))


class _WizardView(_Wizard, CapabilityRequiredMixin, SoccerStageMixin, StageScopedMixin):
    """Scope and access (``schedule.edit``) for a step that is not an action page."""

    required_caps = Cap.SCHEDULE_EDIT


class AdvancePreviewView(_WizardView, TemplateView):
    """Step 1, Teams: the qualifiers pre-ticked from the source ranking; the host adds or
    removes anyone, and a tie at the cut is decided here."""

    template_name = "soccer/advance/preview.html"
    step = "teams"

    def get_context_data(self, **kwargs):
        state = advance_state(self.stage)
        ctx = super().get_context_data(**kwargs)
        token = _serialize_cut_snapshot(state.cut_snapshot) if state.cut_snapshot else ""
        ctx.update(state=state, confirmed_cut_token=token)
        ctx.update(counted_note_context(self.stage.league.goal_diff_cap, self.stage.league))
        if state.plan is not None:
            entries = active_entries(self.stage)
            fresh = self.request.GET.get("qualifiers") == "1"
            # Back on the page: the stage's own teams are the selection, when this page (or
            # Advance) put them there. Teams entered by hand are not "chosen earlier".
            config = getattr(self.stage, "soccer_config", None)
            seeded_here = config is not None and config.auto_seeded_at is not None
            resumed = bool(entries) and seeded_here and not fresh
            if resumed:
                ticked = {e.team_id for e in entries}
                ctx["choices"] = [
                    replace(c, ticked=c.team.pk in ticked) for c in state.plan.choices
                ]
            else:
                ctx["choices"] = state.plan.choices
            ctx["resumed"] = resumed
            ctx["tie_rows"] = tie_rows(state.plan)
        return ctx


class _SelectionPostMixin:
    """Shared selection-parsing, tie-at-cut confirmation, and replace-teams confirmation for
    ``AdvanceTeamsView`` (wizard step) and ``AdvanceConfirmView`` (one-click advance)."""

    http_method_names = ["post", "options"]
    template_name = "soccer/advance/confirm_teams.html"
    confirm_url_name = ""
    confirm_label = ""
    use_cut_token_without_selection = False
    tie_text = gettext_lazy(
        "Some teams are level at the cut line. Start number put the ticked ones ahead. "
        "Tick the teams you want, or choose to keep this order, then press Next."
    )

    def _carry_context(self, ids: list[int], **extra) -> dict:
        ctx = {
            "chosen": ids,
            "tie_ok": self.request.POST.get("tie_ok", ""),
            "cut_token": self.request.POST.get("confirmed_cut_token", ""),
            "next_url": self.url(self.confirm_url_name),
            "back_url": self.url("soccer:advance_preview"),
            **extra,
        }
        if self.use_cut_token_without_selection:
            ctx.setdefault("omit_selection", not self.request.POST.get("selection"))
        if self.confirm_label and "fill_confirm" not in extra:
            ctx["confirm_label"] = self.confirm_label
        return ctx

    def _resolve_posted_selection(self, state: AdvanceState, *, on_invalid):
        request = self.request
        plan = state.plan
        has_selection = bool(request.POST.get("selection"))
        if has_selection:
            try:
                selected = [int(v) for v in request.POST.getlist("advance")]
            except ValueError:
                return None, on_invalid(_("A ticked team is not a valid team id."))
        else:
            if self.use_cut_token_without_selection:
                confirm_cut = _deserialize_cut_snapshot(request.POST.get("confirmed_cut_token"))
                if plan.snapshot is not None and confirm_cut != plan.snapshot:
                    messages.warning(
                        request,
                        _(
                            "Qualification at the cut line was decided by start number. Review the "
                            "tied teams and click Advance again to confirm."
                        ),
                    )
                    return None, redirect(self.url("soccer:advance_preview"))
            selected = plan.suggested_ids

        current = active_entries(self.stage)
        entered = {e.team_id for e in current}
        if (
            (has_selection or not self.use_cut_token_without_selection)
            and plan is not None
            and plan.snapshot is not None
            and set(selected) == set(plan.suggested_ids)
            and set(selected) != entered
            and not request.POST.get("tie_ok")
        ):
            messages.warning(
                request,
                self.tie_text,
            )
            return None, redirect(self.url("soccer:advance_preview"))

        ids = [int(i) for i in dict.fromkeys(selected)]
        if current and set(ids) != entered and not request.POST.get("confirm_replace"):
            names = {t.pk: t.name for t in Team.objects.filter(pk__in=ids)}
            if plan is not None:
                names.update({c.team.pk: c.team.name for c in plan.choices})
            hand_set = [e.team_id for e in current] != ranked_order(self.stage, current)
            return None, self.render_to_response(
                self.get_context_data(
                    replace_confirm=_teams_change_text(state.source, current, ids, names, hand_set),
                    **self._carry_context(ids),
                )
            )
        return ids, None


class AdvanceTeamsView(_SelectionPostMixin, _WizardView, TemplateView):
    """Saves the ticked teams (the stage's entries, seeded by the ranking) and goes on."""

    step = "teams"
    confirm_url_name = "soccer:advance_teams"

    def post(self, request, *args, **kwargs):
        state, redirected = self.ready()
        if redirected:
            return redirected
        preview = self.url("soccer:advance_preview")

        def _invalid(msg):
            messages.error(request, msg)
            return redirect(preview)

        ids, response = self._resolve_posted_selection(state, on_invalid=_invalid)
        if response is not None:
            return response
        try:
            saved = save_team_selection(self.stage, ids, actor=request.user)
        except AutoSeedError as exc:
            return _invalid(str(exc))
        if saved.changed:
            messages.success(
                request,
                ngettext(
                    "%(count)s team selected, seeded by the ranking in %(stage)s.",
                    "%(count)s teams selected, seeded by the ranking in %(stage)s.",
                    saved.count,
                )
                % {"count": saved.count, "stage": state.source.name}
                + (
                    " " + _("The seeds you set by hand for the teams that stay are kept.")
                    if saved.kept_manual_seeds
                    else ""
                ),
            )
        return redirect(self.url("soccer:advance_seeding"))


def _seed_list(pairs) -> str:
    shown = ", ".join(f"{name} {seed}" for name, seed in pairs[:10])
    more = len(pairs) - 10
    if more <= 0:
        return shown
    return _("%(list)s, and %(count)s more") % {"list": shown, "count": more}


def _reset_seeds_text(entries, by_rank) -> dict:
    """What "Use the ranking order again" overwrites and the numbers that replace it."""
    new_seed = {team_id: n for n, team_id in enumerate(by_rank, start=1)}
    changed = [e for e in entries if e.seed != new_seed[e.team_id]]
    return {
        "replaces": (
            ngettext(
                "the seed numbers of %(count)s team, including any you set by hand: %(seeds)s",
                "the seed numbers of %(count)s teams, including any you set by hand: %(seeds)s",
                len(changed),
            )
            % {
                "count": len(changed),
                "seeds": _seed_list([(e.team.name, e.seed) for e in changed]),
            }
        ),
        "by": _("the order of the ranking: %(seeds)s")
        % {"seeds": _seed_list([(e.team.name, new_seed[e.team_id]) for e in changed])},
    }


def _teams_change_text(source, current, chosen, names, hand_set) -> dict:
    """What saving the ticked teams does to the stage's current entries."""
    removed = [e for e in current if e.team_id not in chosen]
    added = [names[i] for i in chosen if i not in {e.team_id for e in current}]
    if not removed:
        change = _("this adds %(added)s (%(new_teams)s)")
    elif not added:
        change = ngettext(
            "this removes %(count)s team (%(teams)s)",
            "this removes %(count)s teams (%(teams)s)",
            len(removed),
        )
    else:
        change = ngettext(
            "this removes %(count)s team (%(teams)s) and adds %(added)s (%(new_teams)s)",
            "this removes %(count)s teams (%(teams)s) and adds %(added)s (%(new_teams)s)",
            len(removed),
        )
    change %= {
        "count": len(removed),
        "teams": ", ".join(e.team.name for e in removed),
        "added": len(added),
        "new_teams": ", ".join(added),
    }
    now = ngettext(
        "the %(count)s team now entered (%(teams)s)",
        "the %(count)s teams now entered (%(teams)s)",
        len(current),
    ) % {"count": len(current), "teams": ", ".join(e.team.name for e in current)}
    ticked = ngettext("the %(count)s ticked team.", "the %(count)s ticked teams.", len(chosen)) % {
        "count": len(chosen)
    }
    seeds = (
        _(
            "The seeds you set by hand for the teams that stay are kept; the others follow "
            "the ranking in %(stage)s."
        )
        if hand_set
        else _("Seeds follow the ranking in %(stage)s, so some teams may change seed.")
    ) % {"stage": source.name}
    return {"replaces": f"{now}; {change}", "by": f"{ticked} {seeds}"}


def _entries_token(entries) -> str:
    """Which entries, with which seeds, a seeding form was rendered for."""
    raw = ",".join(f"{e.pk}:{e.team_id}:{e.seed}" for e in entries)
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


class AdvanceSeedingView(_WizardView, TemplateView):
    """Step 2, Seeding: seeds come from the ranks; the host can renumber."""

    template_name = "soccer/advance/seeding.html"
    step = "seeding"

    def get(self, request, *args, **kwargs):
        _state, redirected = self.ready()
        if redirected:
            return redirected
        if not active_entries(self.stage):
            messages.info(request, _("Choose the teams first."))
            return redirect(self.url("soccer:advance_preview"))
        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        state = advance_state(self.stage)
        rank = {row.team.pk: row.rank for row in state.rows}
        entries = active_entries(self.stage)
        by_rank = ranked_order(self.stage, entries)
        rows = [
            {
                "entry": e,
                "rank": rank.get(e.team_id),
                "differs": by_rank.index(e.team_id) + 1 != e.seed,
            }
            for e in entries
        ]
        ctx = super().get_context_data(**kwargs)
        ctx.update(
            state=state,
            rows=rows,
            differs=any(r["differs"] for r in rows),
            entries_token=_entries_token(entries),
            reset_confirm=_reset_seeds_text(entries, by_rank),
        )
        return ctx

    def post(self, request, *args, **kwargs):
        _state, redirected = self.ready()
        if redirected:
            return redirected
        here = self.url("soccer:advance_seeding")
        entries = active_entries(self.stage)
        posted = request.POST.get("entries_token")
        if posted and posted != _entries_token(entries):
            # The form was rendered for other entries (another tab, or a Teams step in
            # between): its numbers would renumber the wrong teams.
            messages.error(
                request,
                _("The teams or their seeds changed since you opened this page. Check them."),
            )
            return redirect(here)
        try:
            if request.POST.get("reset"):
                order = ranked_order(self.stage, entries)
            else:
                order = self.order_from_post(entries)
            changed = save_seed_order(self.stage, order, actor=request.user)
        except (AutoSeedError, ValueError) as exc:
            messages.error(request, str(exc))
            return redirect(here)
        if request.POST.get("reset"):
            messages.success(request, _("Seeds are back in the order of the ranking."))
            return redirect(here)
        if changed:
            messages.success(
                request,
                ngettext(
                    "Seed numbers saved for %(count)s team.",
                    "Seed numbers saved for %(count)s teams.",
                    changed,
                )
                % {"count": changed},
            )
        return redirect(self.url("soccer:advance_pairings"))

    def order_from_post(self, entries) -> list[int]:
        """Team ids by the numbers typed. A team moved up goes first among equals (typing "1"
        on the third team puts it ahead of the current first); one moved down goes last
        (typing "3" on the first team puts it behind the current third)."""
        keyed = []
        for e in entries:
            raw = self.request.POST.get(f"seed-{e.pk}", "").strip()
            if not raw:
                keyed.append((e.seed or 0, 1, e.seed or 0, e.pk, e))
                continue
            try:
                number = int(raw)
            except ValueError:
                number = 0
            if number < 1:
                raise ValueError(
                    _("The seed of %(team)s must be a whole number from 1.") % {"team": e.team.name}
                )
            moved_down = e.seed is not None and number > e.seed
            tie = 1 if number == e.seed else 2 if moved_down else 0
            keyed.append((number, tie, e.seed or 0, e.pk, e))
        return [e.team_id for *_key, e in sorted(keyed, key=lambda k: k[:4])]


class AdvanceConfirmView(
    _SelectionPostMixin,
    CapabilityRequiredMixin,
    SoccerStageMixin,
    StageScopedMixin,
    SessionReportMixin,
    TemplateView,
):
    session_key_prefix = _REPORT_PREFIX
    required_caps = Cap.SCHEDULE_EDIT
    confirm_url_name = "soccer:advance_confirm"
    confirm_label = gettext_lazy("Yes, replace the teams, seed and generate")
    use_cut_token_without_selection = True
    tie_text = gettext_lazy(
        "Some teams are level at the cut line. Start number put the ticked ones ahead. "
        "Tick the teams you want, or choose to keep this order, then press the button again."
    )

    def post(self, request, *args, **kwargs):
        target = self.stage
        report = _AdvanceReport()
        # auto_seed only requires source.order < target.order, so the adjacency rule
        # must be re-checked here; its other gates raise AutoSeedError below.
        preflight = advance_state(target)
        if preflight.reason == Reason.TARGET_SOURCE_INVARIANTS_BROKEN.value:
            return self._fail(report, "seed", preflight.reason_copy)
        if (
            preflight.reason == Reason.TARGET_HAS_MATCHES.value
            and self.session_key() in request.session
        ):
            # A second click (or a retried request) after the first one went through: keep
            # its report, do not replace it with "already has fixtures".
            return redirect(self.url("soccer:advance_report"))
        if not preflight.is_eligible:
            return self._fail(report, "seed", preflight.reason_copy)

        ids, response = self._resolve_posted_selection(
            preflight, on_invalid=lambda msg: self._fail(report, "seed", msg)
        )
        if response is not None:
            return response
        try:
            # What the Teams and Seeding steps would have left: seeds set by hand are kept.
            save_team_selection(target, ids, actor=request.user)
        except AutoSeedError as exc:
            return self._fail(report, "seed", str(exc))
        seeded = active_entries(target)
        report.seeded_count = len(seeded)
        report.seeded = [{"seed": e.seed, "team": e.team.name} for e in seeded]
        plan = preflight.plan
        if plan is not None and plan.snapshot is not None and set(ids) == set(plan.suggested_ids):
            report.tied_at_cut_names = [team.name for team in plan.tied_run]

        try:
            generated = generate_fixtures(
                target, actor=request.user, confirmed_kinds=confirmed_kinds(request.POST)
            )
            report.generated_count = getattr(generated, GENERATED_MATCH_COUNT_ATTR, None) or len(
                generated
            )
            report.matches = _match_rows(target)
        except FillNeedsConfirmation as exc:
            confirmation = fill_confirm_context(exc)
            confirmation["saved_state"] = _(
                "The team selection is saved. No matches have been generated."
            )
            return self.render_to_response(
                self.get_context_data(
                    fill_confirm=confirmation,
                    **self._carry_context(ids),
                )
            )
        except FixtureGenerationError as exc:
            return self._fail(report, "generate", " ".join(exc.messages))
        with suppress(AutoSeedError):
            discard_source_planned_rounds(target, actor=request.user)
        # A bracket planned ahead was filled by label: say which planned rows went or changed.
        if isinstance(generated, GeneratedBracket) and (notes := generated.notes()):
            messages.warning(request, notes)

        return self._finish(report)

    def _fail(self, report, step, message):
        report.failed_step = step
        report.failure_message = str(message)
        return self._finish(report)

    def _finish(self, report):
        self.stash_report(report)
        return redirect(self.url("soccer:advance_report"))


def _match_rows(stage) -> list[dict]:
    """Every match of ``stage`` in play order, as the report lists it."""
    matches = Match.objects.filter(stage=stage).select_related(
        "home_team", "away_team", "stage_round"
    )
    return [
        {
            "code": m.code,
            "section": m.stage_round.index if m.stage_round_id else m.group,
            "home": m.home_label,
            "away": pgettext("no opponent", "bye") if m.is_bye else m.away_label,
        }
        for m in matches.order_by("sequence")
    ]


class AdvanceReportView(StageReportView):
    template_name = "soccer/advance/report.html"
    session_key_prefix = _REPORT_PREFIX
    report_class = _AdvanceReport


def _edit_params(params) -> list[tuple[str, str]]:
    """The hand edits of the pairings step (``seat-*``, ``bench``, ``bring``,
    ``rendered-roster``), to carry on as hidden fields."""
    out = []
    for name in params:
        if name.startswith("seat-"):
            if value := params.get(name):
                out.append((name, value))
        elif name in ("bench", "bring"):
            out.extend((name, v) for v in params.getlist(name))
        elif name == "rendered-roster":
            out.append((name, params.get(name)))
    return out


class AdvancePairingsView(_Wizard, StageActionView):
    """Step 3, Pairings: the fixture proposal with swap, bench and bring-in. Nothing is saved;
    "Next" carries the hand edits to the Generate step."""

    template_name = "soccer/advance/pairings.html"
    title = gettext_lazy("Advance")
    step = "pairings"
    post_url_name = "soccer:advance_generate"
    page_url_name = "soccer:advance_pairings"
    cancel_url_name = "soccer:advance_seeding"
    http_method_names = ["get", "head", "options"]

    def get(self, request, *args, **kwargs):
        _state, redirected = self.ready()
        if redirected:
            return redirected
        if not active_entries(self.stage):
            messages.info(request, _("Choose the teams first."))
            return redirect(self.url("soccer:advance_preview"))
        return super().get(request, *args, **kwargs)

    def build_plan(self):
        edits, error = parse_edits(self.request.GET)
        return build_plan(self.stage, edits, error)

    def get_context_data(self, **kwargs):
        # "Next" is a GET: the hand edits travel to the Generate step as parameters.
        return super().get_context_data(form_method="get", **kwargs)


class AdvanceGenerateView(_Wizard, StageGenerateFixturesView):
    """Step 4, Generate: the last look, then the generator. Continues to Placement."""

    template_name = "soccer/advance/generate.html"
    step = "generate"
    title = gettext_lazy("Advance")
    post_url_name = "soccer:advance_generate"
    page_url_name = "soccer:advance_generate"
    cancel_url_name = "soccer:advance_pairings"

    def get(self, request, *args, **kwargs):
        _state, redirected = self.ready()
        if redirected:
            return redirected
        return super().get(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        _state, redirected = self.ready()
        if redirected:
            return redirected
        return super().post(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        # The Generate form posts the edits back: after a stale or failed Generate the page
        # is rendered from that POST, and its hidden fields must still carry them.
        params = self.request.POST if self.request.method == "POST" else self.request.GET
        edit_params = _edit_params(params)
        ctx["edit_params"] = edit_params
        ctx["back_url"] = self.url("soccer:advance_pairings") + (
            "?" + urlencode(edit_params) if edit_params else ""
        )
        return ctx

    def generated(self, result):
        # The source's Swiss rounds that were planned ahead and will not be played go now. The
        # fixtures are written already: if this fails, the source's planned rows can wait.
        with suppress(AutoSeedError):
            discard_source_planned_rounds(self.stage, actor=self.request.user)
        count = match_count(generated_match_count(result))
        notes = result.notes() if isinstance(result, GeneratedBracket) else ""
        messages.success(
            self.request,
            _("Generated %(matches)s.") % {"matches": count} + (f" {notes}" if notes else ""),
        )
        return redirect(self.url("soccer:advance_placement"))


class AdvancePlacementView(_WizardView, TemplateView):
    """Step 5, Placement: hands over to the existing placement tools. Planned times are kept;
    without them the tools are offered and auto-place is only the suggested one."""

    template_name = "soccer/advance/placement.html"
    step = "placement"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        summary = placement_summary(self.stage)
        ctx.update(
            summary=summary,
            league_url=reverse(
                "tournament:league_detail",
                kwargs={"slug": self.tournament.slug, "abbrev": self.league.abbrev},
            ),
            progress_url=self.url("soccer:stage_progress"),
            calendar_url=reverse("tournament:calendar", kwargs={"slug": self.tournament.slug}),
        )
        return ctx
