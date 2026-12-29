"""``stage-series/``: the stages of every soccer league as a series (setup wizard step "Stages").

The page is the wizard's Stages step and also the one place soccer stages are made: a league's
page links here. Anyone who configures a soccer league opens it (a host, the soccer committee)
and sees only the leagues they configure. It makes no stage of its own kind:
``soccer.stages.series`` calls the stage, intake and fixture services the stage pages use.
Saving creates the new stages and edits the existing ones; it never makes a second copy of a
stage that is already there.
"""

import json

from django.contrib import messages
from django.db import transaction
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.translation import gettext as _
from django.utils.translation import ngettext
from django.views.generic import TemplateView

from core.archive import lock_tournament
from core.forms.stage import STAGE_NAME_HELP
from core.mixins import CapabilityRequiredMixin
from core.models import League
from core.roles import Cap, Sport
from core.web.widgets import league_label
from soccer.models import MAX_RR_LEGS, Match
from soccer.stages import series


class StageSeriesView(CapabilityRequiredMixin, TemplateView):
    template_name = "setup/stage_series.html"
    required_caps = Cap.LEAGUE_CONFIGURE
    capability_sport = Sport.SOCCER

    #: Set by ``post`` when it shows the page again: ``{abbrev: rows}`` and ``{abbrev: error}``.
    posted: dict | None = None
    errors: dict | None = None
    #: The leagues whose shown rows are not saved yet (``None``: every league in ``posted``).
    unsaved: set | None = None
    #: Id of the field to focus (and scroll to) after "Add stage".
    focus: str = ""
    #: Set by ``post`` for "Copy from league": ``{abbrev: CopyPreview}``, shown before it replaces.
    copy_previews: dict | None = None
    copy_source: str = ""

    def soccer_leagues(self):
        """The soccer leagues the caller configures; the page shows and saves no other."""
        return [
            league
            for league in self.tournament.leagues.filter(league_type=League.Type.SOCCER).order_by(
                "order", "name"
            )
            if Cap.LEAGUE_CONFIGURE in self.staff.caps(league)
        ]

    def placement(self) -> list[dict]:
        """Per league, each saved stage with its fixtures and how many are not on the calendar
        yet, and the link to its Fixtures page (the embedded calendar, Auto-place, dragging)."""
        rows = []
        for league in self.soccer_leagues():
            stages = []
            for stage in league.stages.order_by("order", "pk"):
                matches = Match.objects.filter(stage=stage, is_bye=False)
                total = matches.count()
                stages.append(
                    {
                        "stage": stage,
                        "fixtures": total,
                        "unplaced": matches.filter(scheduled_start__isnull=True).count(),
                        "url": reverse(
                            "tournament:entry_list",
                            kwargs={
                                "slug": self.tournament.slug,
                                "abbrev": league.abbrev,
                                "pk": stage.pk,
                            },
                        ),
                    }
                )
            if stages:
                rows.append({"league": league, "stages": stages})
        return rows

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        sections = []
        leagues = self.soccer_leagues()
        for league in leagues:
            rows = (self.posted or {}).get(league.abbrev)
            if rows is None:
                rows = series.rows_for(league)
            if not rows:
                rows = [series.next_row([])]
            # Only a league the caller configures can be copied from (``_copy`` checks the same).
            sources = [lg for lg in series.copy_sources(league) if lg in leagues]
            teams = league.teams.count()
            sections.append(
                {
                    "league": league,
                    "rows": [
                        {
                            "index": i,
                            "row": row,
                            "first": i == 0,
                            "prefix": f"s.{league.abbrev}.{i}.",
                            "third": series.third_for(row),
                            "plays_final": series.shows_third(row),
                            # The Swiss rounds suggested for the teams this stage plays with.
                            "rounds_hint": series.suggested_rounds(n or 0),
                            # "This is the last round" is on the last row only (F04).
                            "is_last": i == len(rows) - 1,
                            "last_round": series.last_round(rows),
                            "last_auto": row.last is None,
                        }
                        for i, (row, n) in enumerate(
                            zip(rows, series.team_counts(rows, teams), strict=True)
                        )
                    ],
                    "error": (self.errors or {}).get(league.abbrev, ""),
                    "copy_sources": sources,
                    "copy_options": [(o.abbrev, league_label(o)) for o in sources],
                    # The one choice has no "none" row, so the first league stands unless a preview names one.
                    "copy_selected": (
                        self.copy_source
                        if self.copy_previews and league.abbrev in self.copy_previews
                        else sources[0].abbrev
                        if sources
                        else ""
                    ),
                    "copy_preview": (self.copy_previews or {}).get(league.abbrev),
                    "teams": teams,
                    # Rows added with "Add stage" (or a refused save) are not saved yet. Only that
                    # league's form is marked: the wizard bar posts marked forms on Continue, and
                    # an untouched league must not save its pre-filled first row.
                    "unsaved": league.abbrev
                    in ((self.posted or {}) if self.unsaved is None else self.unsaved),
                }
            )
        ctx.update(
            placement=self.placement(),
            sections=sections,
            focus=self.focus,
            copy_source=self.copy_source,
            kinds=series.KINDS,
            max_legs=MAX_RR_LEGS,
            intakes=series.INTAKES,
            name_help=STAGE_NAME_HELP,
            # The template swaps a new stage's name with its type until the host types one.
            name_defaults=json.dumps(series.DEFAULT_NAMES),
            knockout_sizes=series.knockout_choices(),
            other_leagues=self.tournament.leagues.exclude(league_type=League.Type.SOCCER).count(),
        )
        return ctx

    def post(self, request, *args, **kwargs):
        leagues = self.soccer_leagues()
        add = request.POST.get("add_stage")
        posted = {
            lg.abbrev: series.count_entries(lg, series.parse_rows(request.POST, lg.abbrev))
            for lg in leagues
        }
        copy = request.POST.get("copy_preview") or request.POST.get("copy_confirm")
        if copy:
            return self._copy(request, leagues, copy, posted)
        if add in posted:
            rows = posted[add]
            teams = next(lg for lg in leagues if lg.abbrev == add).teams.count()
            # Nothing is suggested after a final: a blank row, whose type is chosen.
            posted[add] = [*rows, series.next_row(rows, teams) or series.Row(name="", kind="")]
            self.focus = f"s.{add}.{len(rows)}.name"
            # Each league block is its own form, so a post carries only that league's fields:
            # the other leagues keep showing their saved stages.
            return self._show({a: r for a, r in posted.items() if r}, {})
        abbrev, _dot, index = request.POST.get("remove_row", "").rpartition(".")
        if abbrev in posted:
            rows = posted[abbrev]
            if index.isdigit() and int(index) < len(rows) and rows[int(index)].stage_id is None:
                # "Remove" drops a new row from the page only; nothing is saved until Save.
                del rows[int(index)]
            self.focus = f"add-stage-{abbrev}"
            shown = {a: r for a, r in posted.items() if r}
            # Back to what the page shows untouched (Add stage, then Remove): not marked unsaved,
            # or the wizard bar's Continue would save a first row nobody confirmed.
            league = next(lg for lg in leagues if lg.abbrev == abbrev)
            self.unsaved = {a for a in shown if a != abbrev or series.edited(league, shown[a])}
            return self._show(shown, {})
        selected = request.POST.get("save_league")
        if selected:
            leagues = [lg for lg in leagues if lg.abbrev == selected]
        errors: dict[str, str] = {}
        summary = []
        with transaction.atomic():
            lock_tournament(self.tournament.pk)
            for league in leagues:
                rows = posted[league.abbrev]
                if not rows:
                    continue
                try:
                    with transaction.atomic():
                        result = series.apply_series(league, rows, actor=request.user)
                except series.SeriesError as exc:
                    errors[league.abbrev] = str(exc)
                    continue
                summary.append((league, result))
        if errors:
            # Leagues without a problem are saved; the others show their problem.
            self._report(request, summary)
            return self._show({a: posted[a] for a in errors}, errors)
        self._report(request, summary)
        return redirect("tournament:stage_series", slug=self.tournament.slug)

    def _copy(self, request, leagues, abbrev, posted):
        """ "Copy from league": the first press shows what it replaces, the second does it."""
        by_abbrev = {lg.abbrev: lg for lg in leagues}
        target = by_abbrev.get(abbrev)
        source = by_abbrev.get(request.POST.get(f"copy_source.{abbrev}", ""))
        if target is None or source is None or source not in series.copy_sources(target):
            messages.error(request, _("Choose the league to copy the stages from."))
            return redirect("tournament:stage_series", slug=self.tournament.slug)
        if request.POST.get("copy_confirm"):
            try:
                with transaction.atomic():
                    lock_tournament(self.tournament.pk)
                    result = series.copy_series(source, target, actor=request.user)
            except series.SeriesError as exc:
                messages.error(request, f"{target.abbrev}: {exc}")
            else:
                messages.success(
                    request,
                    _("%(league)s: the stages of %(source)s were copied.")
                    % {"league": target.abbrev, "source": source.abbrev},
                )
                self._report(request, [(target, result)])
            return redirect("tournament:stage_series", slug=self.tournament.slug)
        self.copy_previews = {abbrev: series.copy_preview(source, target)}
        self.copy_source = source.abbrev
        # What was typed stays on the page; the copy replaces it only when confirmed. The form
        # is marked unsaved only if the host changed it: the untouched first row of an empty
        # league must not be saved by the wizard bar's Continue.
        shown = {a: rows for a, rows in posted.items() if rows}
        self.unsaved = {a for a in shown if a != abbrev or series.edited(target, shown[a])}
        return self._show(shown, {})

    def _show(self, posted, errors):
        self.posted, self.errors = posted, errors
        return self.render_to_response(self.get_context_data())

    def _report(self, request, summary):
        for league, result in summary:
            bits = []
            if result.created:
                n = len(result.created)
                bits.append(ngettext("made %(n)s stage", "made %(n)s stages", n) % {"n": n})
            if result.renamed:
                bits.append(_("renamed %(n)s") % {"n": result.renamed})
            if result.entered:
                n = result.entered
                bits.append(ngettext("entered %(n)s team", "entered %(n)s teams", n) % {"n": n})
            if result.generated:
                stages = ", ".join(result.generated)
                bits.append(_("generated fixtures for %(stages)s") % {"stages": stages})
            if bits:
                messages.success(request, f"{league.abbrev}: {', '.join(bits)}.")
            for note in result.notes:
                messages.info(request, f"{league.abbrev}: {note}")
            if not result.last:
                # Saved all the same (P05a): the host may add the remaining stages later.
                messages.warning(
                    request,
                    _(
                        '%(league)s: no stage is ticked "This is the last round", so the plan '
                        "stays open. Add the remaining stages, then tick it on the last one."
                    )
                    % {"league": league.abbrev},
                )
