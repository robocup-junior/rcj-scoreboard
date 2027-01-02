"""The Rescue stage's Runs page: its rounds, the schedule (generate or import, preview on the
calendar, drag, save) and the runs list with bulk judge assignment, on one page.

Nothing of a preview is written before Save: Generate and Import render the proposed runs
(``rescue.schedule_plan``), a drag on the small calendar asks ``probe`` for the checks again, and
Save posts the rows as shown. Every POST runs under the tournament lock.
"""

import csv
import io
import json
from datetime import datetime
from functools import cached_property

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, Max, ProtectedError
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import urlencode
from django.utils.translation import gettext, ngettext, pgettext, pgettext_lazy
from django.utils.translation import gettext_lazy as _
from django.views.generic import TemplateView

from core.calendar.busy import holds
from core.calendar.component import plan_calendar
from core.concurrency import Stale, page_submitted, token_for, token_matches
from core.csv_io import ParsedImport, decode_upload
from core.mixins import CapabilityRequiredMixin, StageScopedMixin, TournamentLockedPostMixin
from core.models import Field, User, tournament_tz
from core.numbering import natural_name_key
from core.people import seats as people
from core.roles import Cap
from core.team_events.service import BlockingEvents
from core.web.saved_filters import (
    FilterSpec,
    filter_bar_context,
    multi_cleaner,
    resolve_filters,
)
from core.web.ui import tab_list
from rescue import schedule_plan as plan
from rescue.calendar_moves import calendar_fit, commit_run_move, judge_lines
from rescue.forms import (
    RescueCsvImportForm,
    RescueRoundForm,
    RescueRoundsForm,
    RescueScheduleGeneratorForm,
)
from rescue.inspection_gate import KIND
from rescue.models import RescueRound, RescueRun
from rescue.rules import rescore
from rescue.rules.service import time_limit
from rescue.run_page import STATUS_PILL
from rescue.run_writes import BULK_STATUS_CHOICES, plan_bulk_status, status_change
from rescue.schedule_generator import generate_schedule
from rescue.views.guards import _is_map_stage, _require_rescue_stage, _require_run_stage

PAGE_SIZE = 50
#: The CSV columns that name a row of the stage.
NAMED_COLUMNS = ("Round", "Team", "Map", "Field")  # not translated
TABS = (("generate", pgettext_lazy("tab", "Generate")), ("csv", _("Import CSV")))


#: The POST actions that work on the ticked runs.
BULK_ACTIONS = frozenset({"assign_judge", "set_status", "rescore", "delete"})


class RescueRunsView(
    TournamentLockedPostMixin, CapabilityRequiredMixin, StageScopedMixin, TemplateView
):
    """GET: the page. POST ``action``: ``add_rounds``, ``edit_round``, ``delete_round``,
    ``generate`` and ``import_csv`` (render the preview), ``probe`` (the checks of the posted
    rows, JSON), ``save``, ``assign_judge``, ``set_status``, ``rescore`` and ``delete`` (the ticked
    runs)."""

    required_caps = {"GET": Cap.SCHEDULE_VIEW, "POST": Cap.SCHEDULE_EDIT}
    template_name = "rescue/run_overview.html"

    @property
    def run_stage(self):
        return _require_run_stage(_require_rescue_stage(self.stage))

    def page_url(self) -> str:
        return reverse(
            "rescue:stage_runs",
            kwargs={
                "slug": self.tournament.slug,
                "abbrev": self.league.abbrev,
                "pk": self.stage.pk,
            },
        )

    # -- the page --------------------------------------------------------------------

    def filter_spec(self, stage) -> FilterSpec:
        rounds = {str(pk) for pk in stage.rescue_rounds.values_list("pk", flat=True)}
        return FilterSpec(
            key=f"rescue_runs:{stage.pk}",
            fields={
                "round": multi_cleaner(rounds),
                "field": multi_cleaner({str(pk) for pk in self.field_names}),
                "status": multi_cleaner(set(RescueRun.Status.values)),
                "judge": lambda v: v if v == "none" else None,
                "team": multi_cleaner({str(pk) for pk in self.team_names}),
            },
            multi=frozenset({"round", "field", "status", "team"}),
        )

    @cached_property
    def field_names(self) -> dict[int, str]:
        """The fields this league plays on, as the generator's Fields list (no test field)."""
        return dict(
            sorted(
                Field.usable_by(self.run_stage.league)
                .filter(is_test=False)
                .values_list("pk", "name"),
                key=lambda row: natural_name_key(row[1]),
            )
        )

    @cached_property
    def team_names(self) -> dict[int, str]:
        return dict(self.run_stage.league.teams.order_by("name").values_list("pk", "name"))

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        stage = self.run_stage
        judges = plan.judges_of(self.tournament)
        tab = kwargs.get("tab") or self.request.GET.get("tab", "generate")
        tab = tab if tab in dict(TABS) else "generate"
        ctx.update(
            tournament=self.tournament,
            league=stage.league,
            stage=stage,
            has_maps=_is_map_stage(stage),
            can_edit=Cap.SCHEDULE_EDIT in self.staff.caps(stage.league)
            and not self.tournament.is_archived,
            rounds=sorted(
                stage.rescue_rounds.annotate(run_count=Count("runs")), key=natural_name_key
            ),
            rounds_form=kwargs.get("rounds_form") or RescueRoundsForm(),
            round_attrs={
                name: field.widget.attrs for name, field in RescueRoundForm().fields.items()
            },
            generator_form=kwargs.get("generator_form")
            or RescueScheduleGeneratorForm(stage=stage, judges=judges),
            csv_form=kwargs.get("csv_form") or RescueCsvImportForm(),
            tab=tab,
            schedule_tabs=tab_list(tab, [(k, label, f"?tab={k}") for k, label in TABS]),
            map_names=list(stage.rescue_maps.values_list("name", flat=True)),
            # The "none" row first: the preview's per-run and the bulk Judge pick lists.
            judges=[
                ("", gettext("Nobody yet")),
                *sorted(judges.items(), key=lambda j: j[1].casefold()),
            ],
        )
        if ctx["can_edit"]:
            for row in ctx["rounds"]:
                row.edit_token = RescueRoundForm(instance=row).initial_token()
        previewing = kwargs.get("planned") is not None
        ctx.update(self.runs_context(stage, previewing=previewing))
        if previewing:
            ctx.update(self.preview_context(kwargs["planned"], kwargs.get("source", "")))
        return ctx

    def runs_context(self, stage, *, previewing=False) -> dict:
        """The runs list and its filter bar. While a preview is open the bar and the paging
        wait (a GET drops the preview), and the list is the first page of every run: a saved
        filter would hide its bar but still cut the list."""
        spec = self.filter_spec(stage)
        state = resolve_filters(self.request, self.tournament, spec)
        values = {} if previewing else state.values
        every = RescueRun.objects.filter(stage=stage)
        runs = every.select_related("round", "team", "field", "map", "stage__league__tournament")
        if "round" in values:
            runs = runs.filter(round_id__in=values["round"])
        if "field" in values:
            runs = runs.filter(field_id__in=values["field"])
        if "team" in values:
            runs = runs.filter(team_id__in=values["team"])
        if "status" in values:
            runs = runs.filter(status__in=values["status"])
        if "judge" in values:
            runs = runs.exclude(people__role=people.JUDGE)
        page = Paginator(runs, PAGE_SIZE).get_page(
            None if previewing else self.request.GET.get("page")
        )
        blocks = KIND.blocks(page.object_list)
        seated = people.run_people(self.tournament, [run.pk for run in page.object_list])
        busy = plan.double_booked(self.tournament)
        for run in page.object_list:
            run.status_pill = STATUS_PILL[run.status]
            run.rescored = rescore.after_signing(run)
            clearance = blocks.get(run.pk, [None])[0]
            run.inspection_pill = (
                None if clearance is None else ("blocked" if clearance.blocked else "uninspected")
            )
            run.judges = ", ".join(
                person.name for role, person in seated.get(run.pk, []) if role == people.JUDGE
            )
            run.judge_busy = run.pk in busy
            # Statuses that would wipe this run's result: the bulk bar asks before applying them.
            run.wipes = " ".join(
                to for to, _label in BULK_STATUS_CHOICES if plan_bulk_status(run, to)[1]
            )
        rounds = dict(
            sorted(
                stage.rescue_rounds.values_list("pk", "name"),
                key=lambda row: natural_name_key(row[1]),
            )
        )
        fields, teams = self.field_names, self.team_names
        query = self.request.GET.copy()
        query.pop("page", None)
        return {
            **filter_bar_context(
                spec,
                state,
                shown=page.paginator.count,
                total=every.count(),
                noun="run",
                choices=(
                    ("round", gettext("Round"), {str(k): v for k, v in rounds.items()}),
                    ("field", gettext("Field"), {str(k): v for k, v in fields.items()}),
                    ("team", gettext("Teams"), {str(k): v for k, v in teams.items()}),
                    ("status", gettext("Status"), dict(RescueRun.Status.choices)),
                    ("judge", gettext("Judge"), {"none": gettext("nobody yet")}),
                ),
            ),
            "filters": values,
            "round_choices": [(str(k), v) for k, v in rounds.items()],
            "field_choices": [(str(k), v) for k, v in fields.items()],
            "team_choices": [(str(k), v) for k, v in teams.items()],
            "status_choices": list(RescueRun.Status.choices),
            "page": page,
            "page_query": query.urlencode(),
            "runs": page.object_list,
            "bulk_status_choices": BULK_STATUS_CHOICES,
            "can_set_status": Cap.RESULTS_ENTER in self.staff.caps(stage.league)
            and not self.tournament.is_archived,
            "can_rescore": Cap.LEAGUE_CONFIGURE in self.staff.caps(stage.league)
            and not self.tournament.is_archived,
        }

    def preview_context(self, planned, source) -> dict:
        planned.sort(key=lambda p: (p.start, natural_name_key(p.field), p.field.pk))
        items = plan.to_json(self.tournament, planned)
        calendar = plan_calendar(
            self.tournament,
            self.staff,
            [(p.start, p.end, p.field) for p in planned],
            only=set(self.field_names) | {p.field.pk for p in planned},
        )
        return {
            **calendar,
            "planned": list(zip(planned, items, strict=True)),
            "items_json": json.dumps(items),
            "plan_data": {"items": items, "groups": ["rescue"]},
            "plan_state": self.stage_state(self.run_stage),
            "source": source,
            "warned": sum(1 for p in planned if p.reasons),
        }

    # -- POST ------------------------------------------------------------------------

    def locked_post(self, request, *args, **kwargs):
        stage = self.run_stage
        # plan_preview.js posts the Save form with probe=1 to ask for the checks only.
        action = "probe" if request.POST.get("probe") == "1" else request.POST.get("action")
        handler = {
            "add_rounds": self.add_rounds,
            "edit_round": self.edit_round,
            "delete_round": self.delete_round,
            "generate": self.generate,
            "import_csv": self.import_csv,
            "probe": self.probe,
            "save": self.save,
            "assign_judge": self.assign_judge,
            "set_status": self.set_status,
            "rescore": self.rescore,
            "delete": self.delete_runs,
        }.get(action)
        if handler is None:
            raise Http404
        if action in BULK_ACTIONS and not request.POST.getlist("run_id"):
            messages.error(request, gettext("Tick at least one run first."))
            return redirect(self.page_url())
        return handler(request, stage)

    def add_rounds(self, request, stage):
        form = RescueRoundsForm(request.POST)
        if not form.is_valid():
            return self.render_to_response(self.get_context_data(rounds_form=form), status=400)
        added = form.save(stage)
        messages.success(
            request, gettext("Added %(names)s.") % {"names": ", ".join(r.name for r in added)}
        )
        return redirect(self.page_url())

    def edit_round(self, request, stage):
        round_ = get_object_or_404(RescueRound, pk=request.POST.get("round"), stage=stage)
        form = RescueRoundForm(request.POST, instance=round_)
        if form.is_valid():
            form.save()
            messages.success(request, gettext("Saved %(name)s.") % {"name": round_.name})
        elif form.stale:
            return render(request, "crud/conflict.html", {"form": form}, status=409)
        else:
            messages.error(request, " ".join(e for errs in form.errors.values() for e in errs))
        return redirect(self.page_url())

    def delete_round(self, request, stage):
        round_ = get_object_or_404(RescueRound, pk=request.POST.get("round"), stage=stage)
        try:
            round_.delete()
        except ProtectedError:
            messages.error(
                request,
                gettext("%(name)s has runs, so it is not deleted.") % {"name": round_.name},
            )
        else:
            messages.success(request, gettext("Deleted %(name)s.") % {"name": round_.name})
        return redirect(self.page_url())

    def generate(self, request, stage):
        judges = plan.judges_of(self.tournament)
        form = RescueScheduleGeneratorForm(request.POST, stage=stage, judges=judges)
        if not form.is_valid():
            return self.render_to_response(self.get_context_data(generator_form=form), status=400)
        data = form.cleaned_data
        # In natural order (R2 before R10): the rounds follow each other in it, and the fields
        # and maps are dealt in it.
        rounds = sorted(data["rounds"], key=natural_name_key)
        fields = sorted(data["fields_"], key=natural_name_key)
        maps = sorted(data["maps"], key=natural_name_key)
        teams = list(data["teams"])
        try:
            generated = generate_schedule(
                teams=[t.name for t in teams],
                rounds=[r.name for r in rounds],
                fields=[f.name for f in fields],
                maps=[m.name for m in maps],
                slot_minutes=[r.slot_minutes for r in rounds],
                break_minutes=data["break_minutes"],
                start_time=data["start_time"],
                schedule_mode=data["schedule_mode"],
                require_maps=_is_map_stage(stage),
                fit=calendar_fit(stage, teams, fields),
                map_change_minutes=data["map_change_minutes"],
            )
        except ValueError as exc:
            form.add_error(None, str(exc))
            return self.render_to_response(self.get_context_data(generator_form=form), status=400)
        picked = User.objects.in_bulk([int(pk) for pk in data["judges"]])
        seated = [picked[int(pk)] for pk in data["judges"]]
        by_field = {f.name: seated[i % len(seated)] for i, f in enumerate(fields)} if seated else {}
        planned = plan.from_generated(stage, generated, by_field)
        plan.check(stage, planned)
        # The bound form: the preview keeps what was typed (First run, break, picks).
        ctx = self.get_context_data(planned=planned, source="generated", generator_form=form)
        return self.render_to_response(ctx)

    def import_csv(self, request, stage):
        form = RescueCsvImportForm(request.POST, request.FILES)

        def refuse(error):
            form.add_error("file", error)
            ctx = self.get_context_data(csv_form=form, tab="csv")
            return self.render_to_response(ctx, status=400)

        if not form.is_valid():
            return self.render_to_response(
                self.get_context_data(csv_form=form, tab="csv"), status=400
            )
        raw = decode_upload(request.FILES["file"])
        if isinstance(raw, ParsedImport):
            return refuse(" ".join(raw.file_errors))
        reader = csv.DictReader(io.StringIO(raw))
        expected = {"Round", "Team", "Field", "StartTime", "NormalizationGroupId"}  # not translated
        if _is_map_stage(stage):
            expected.add("Map")  # not translated
        if not expected.issubset(set(reader.fieldnames or [])):
            return refuse(
                gettext("CSV must have columns: %(columns)s")
                % {"columns": ", ".join(sorted(expected))}
            )
        tz = tournament_tz(self.tournament)
        rows, errors = [], []
        for number, row in enumerate(reader, start=2):
            start_raw = (row.get("StartTime") or "").strip()  # not translated
            try:
                start = datetime.fromisoformat(start_raw)
            except ValueError:
                errors.append(
                    gettext("Row %(number)s: invalid StartTime %(value)s (use ISO 8601).")
                    % {"number": number, "value": repr(start_raw)}
                )
                continue
            if timezone.is_naive(start):
                start = timezone.make_aware(start, tz)
            cell = {k: (row.get(k) or "").strip() for k in NAMED_COLUMNS}
            rows.append(
                (
                    number,
                    {
                        "round": cell["Round"],
                        "team": cell["Team"],
                        "map": cell["Map"],
                        "field": cell["Field"],
                        "start": start,
                        "group": (row.get("NormalizationGroupId") or "").strip(),  # not translated
                    },
                )
            )
        planned, unknown = plan.from_rows(stage, rows)
        errors += unknown
        if errors:
            return refuse(" ".join(errors[:5]))
        if not planned:
            return refuse(gettext("The CSV has no runs."))
        plan.check(stage, planned)
        return self.render_to_response(
            self.get_context_data(planned=planned, source="csv", tab="csv")
        )

    def probe(self, request, stage):
        try:
            planned = plan.parse(stage, request.POST.get("items", ""))
        except plan.PlanError as exc:
            return JsonResponse({"error": str(exc)}, status=400)
        plan.check(stage, planned)
        return JsonResponse({"items": plan.to_json(self.tournament, planned)})

    def stage_state(self, stage) -> str:
        """The stage's runs as a preview saw them (how many, the newest): a preview saves only
        while this still holds, so a second post of the same Save (a double click, a reload) or
        a save after the runs changed writes nothing."""
        seen = RescueRun.objects.filter(stage=stage).aggregate(n=Count("pk"), last=Max("pk"))
        return f"{seen['n']}:{seen['last'] or 0}"

    def save(self, request, stage):
        source = request.POST.get("source", "")
        if request.POST.get("plan_state") != self.stage_state(stage):
            messages.error(
                request,
                gettext(
                    "Nothing was saved: the runs of this stage changed after the preview was made "
                    "(or it was already saved). Preview again to see where things stand."
                ),
            )
            return redirect(self.page_url())
        try:
            planned = plan.parse(stage, request.POST.get("items", ""))
        except plan.PlanError as exc:
            messages.error(request, str(exc))
            return redirect(self.page_url())
        try:
            runs = plan.save(stage, planned, actor=request.user, imported=source == "csv")
        except plan.PlanError as exc:
            messages.error(request, f"{gettext('Nothing was saved.')} {exc}")
            plan.check(stage, planned)
            ctx = self.get_context_data(planned=planned, source=source)
            return self.render_to_response(ctx, status=400)
        unjudged = sum(1 for p in planned if p.judge is None)
        text = ngettext("Saved %(count)s run.", "Saved %(count)s runs.", len(runs)) % {
            "count": len(runs)
        }
        if unjudged:
            text += " " + gettext("%(count)s without a judge yet.") % {"count": unjudged}
        messages.success(request, text)
        return redirect(self.page_url())

    def selected(self, request, stage):
        return RescueRun.objects.filter(stage=stage, pk__in=request.POST.getlist("run_id"))

    @staticmethod
    def _seen(request, run):
        key = f"version_{run.pk}"
        return request.POST.get(key) if page_submitted(request.POST, key) else token_for(run)

    def _bulk_conflict(self, request, stale, draft):
        # The list command deliberately saves the unaffected rows. Keep only the
        # refused rows in the draft, so a retry doesn't apply the whole batch twice.
        messages.error(
            request,
            gettext("%(count)s run(s) changed after the list was shown and were left as they are.")
            % {"count": len(stale)},
        )
        return render(
            request,
            "crud/conflict.html",
            {"draft": draft, "refused": [plan.label_of(run) for run in stale]},
            status=409,
        )

    def assign_judge(self, request, stage):
        """Seat the chosen judge (or nobody) on the ticked runs, then say where the judge is
        busy then (another run, a match they referee, a calendar item seat). Not refused."""
        judges = plan.judges_of(self.tournament)
        if "judge" not in request.POST:
            messages.error(request, gettext("Pick a judge (or Nobody yet) to assign."))
            return redirect(self.page_url())
        raw = request.POST["judge"]
        if raw and (not raw.isdigit() or int(raw) not in judges):
            messages.error(request, gettext("Choose a person holding the Rescue judge role."))
            return redirect(self.page_url())
        user = User.objects.get(pk=int(raw)) if raw else None
        runs = list(self.selected(request, stage).select_related("round", "map", "team", "field"))
        clashes, stale, invalid = [], [], []
        limit = time_limit(stage.pk)
        for run in runs:
            # The version the list showed: a run changed since then is left alone.
            shown = self._seen(request, run)
            try:
                fresh = commit_run_move(
                    run,
                    shown,
                    run.start_time,
                    run.field,
                    judge=user.pk if user else None,
                )
            except Stale:
                stale.append(run)
                continue
            except ValidationError as exc:
                invalid.append(f"{plan.label_of(run)}: {' '.join(exc.messages)}")
                continue
            if user is None or fresh.start_time is None:
                continue
            end = fresh.start_time + run.length_with(limit)
            held = holds(
                self.tournament, fresh.start_time, end, user_ids=[user.pk], exclude_runs={run.pk}
            )
            events = BlockingEvents(self.tournament, fresh.start_time, end)
            for line in judge_lines(events, {user.pk: user}, fresh.start_time, end, held):
                clashes.append(f"{plan.label_of(run)}: {line}")
        done = len(runs) - len(stale) - len(invalid)
        if user:
            who = judges[user.pk]
            text = ngettext(
                "%(name)s judges %(count)s run now.", "%(name)s judges %(count)s runs now.", done
            )
        else:
            who = pgettext("judge of a run", "Nobody")
            text = ngettext(
                "Nobody judges %(count)s run now.", "Nobody judges %(count)s runs now.", done
            )
        messages.success(request, text % {"name": who, "count": done})
        if invalid:
            messages.error(
                request, gettext("Not saved: %(problems)s") % {"problems": " ".join(invalid)}
            )
        if clashes:
            messages.warning(
                request,
                gettext("Judge busy: %(clashes)s") % {"clashes": " ".join(dict.fromkeys(clashes))},
            )
        if stale:
            return self._bulk_conflict(request, stale, gettext("Judge: %(name)s") % {"name": who})
        return redirect(self.page_url())

    def set_status(self, request, stage):
        """Move the ticked runs to the chosen status, each as ``run_writes.plan_status`` allows:
        the run keeps consistent data (a wiped result, the no-show 0, no stale marker) and one
        that may not move is left as it is and named in the message. Needs the right to enter
        results, as the run's edit form does. A run changed since the list showed it is skipped."""
        if Cap.RESULTS_ENTER not in self.staff.caps(stage.league):
            raise PermissionDenied
        target = request.POST.get("status", "")
        if target not in dict(BULK_STATUS_CHOICES):
            messages.error(request, gettext("Pick the status to set."))
            return redirect(self.page_url())
        moved, left, stale = 0, [], []
        with transaction.atomic():
            runs = self.selected(request, stage).select_related("round", "team")
            for run in runs.select_for_update(of=("self",)):
                if not token_matches(token_for(run), self._seen(request, run)):
                    stale.append(run)
                    continue
                refusal, _destroys = plan_bulk_status(run, target)
                if refusal:
                    left.append(f"{plan.label_of(run)} ({refusal})")
                    continue
                status_change(run, target)
                moved += 1
        label = RescueRun.Status(target).label
        messages.success(
            request,
            ngettext("%(count)s run set to %(status)s.", "%(count)s runs set to %(status)s.", moved)
            % {"count": moved, "status": label},
        )
        if left:
            messages.warning(
                request,
                gettext("Left %(count)s run(s) as they are: %(runs)s")
                % {"count": len(left), "runs": "; ".join(left)},
            )
        if stale:
            return self._bulk_conflict(
                request, stale, gettext("Status: %(status)s") % {"status": label}
            )
        return redirect(self.page_url())

    def rescore(self, request, stage):
        """Open the confirm page of re-scoring for the ticked runs (it asks for a reason and
        applies nothing). Needs the right to configure the league, as the Rules page does."""
        if Cap.LEAGUE_CONFIGURE not in self.staff.caps(stage.league):
            raise PermissionDenied
        ids = self.selected(request, stage).values_list("pk", flat=True)
        url = reverse(
            "rescue:stage_rescore",
            kwargs={"slug": self.tournament.slug, "abbrev": stage.league.abbrev, "pk": stage.pk},
        )
        return redirect(f"{url}?{urlencode([('runs', pk) for pk in ids])}")

    def delete_runs(self, request, stage):
        """Delete the ticked runs that have not been played; played runs carry a result."""
        selected = self.selected(request, stage)
        count = selected.count()
        _total, per_model = selected.exclude(status__in=RescueRun.PLAYED_STATUSES).delete()
        deleted = per_model.get(RescueRun._meta.label, 0)
        messages.success(request, gettext("Deleted %(count)s run(s).") % {"count": deleted})
        if count - deleted:
            messages.warning(
                request,
                gettext(
                    "Skipped %(count)s played run(s) (running, scored, signed or no show); "
                    "played runs are not deleted."
                )
                % {"count": count - deleted},
            )
        return redirect(self.page_url())
