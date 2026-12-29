"""StageEntry list / inline group+seed / CRUD / withdraw / reset-to-source / unfreeze views.

Every mutation takes the per-stage write lock (``_lock_stage_for_write``); one the freeze
forbids re-checks it under the lock, so the pre-lock freeze redirects are UX only. That lock
takes the tournament row first and re-checks the archive on it (#213), so an archive
that commits after dispatch's check still answers 423 (``refusing_late_archive``).
Lock order is always Tournament -> Stage -> StageEntry.
"""

from auditlog.models import LogEntry
from django.contrib import messages
from django.db import connection, transaction
from django.db.models import Q
from django.http import JsonResponse, QueryDict
from django.shortcuts import get_object_or_404, redirect, render
from django.template.defaultfilters import date as date_filter
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils.safestring import mark_safe
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, ngettext, pgettext, pgettext_lazy
from django.views import View
from django.views.generic import ListView, TemplateView
from django.views.generic.edit import CreateView

from core.activity.audit import created_changes, log_bulk, not_yet_logged
from core.archive import lock_tournament
from core.calendar.component import app_page_context
from core.forms.stage import StageEntryBulkFormSet, StageEntryForm, blank_if_none
from core.mixins import (
    CapabilityRequiredMixin,
    PublicOrMemberMixin,
    StageScopedMixin,
    TournamentLockedPostMixin,
)
from core.models import Stage, StageEntry, StageRound, tournament_tz
from core.roles import Cap
from core.web.crud import ConfirmDeleteView, FormPageMixin, UniqueRaceMixin
from soccer.fixtures.single_elim import is_planned_row
from soccer.models import Match
from soccer.services import (
    AutoSeedError,
    AutoSeedTieAtCut,
    auto_seed_from_source,
    preview_auto_seed,
)
from soccer.services.advance import tie_rows
from soccer.services.auto_seed import (
    _deserialize_cut_snapshot,
    _serialize_cut_snapshot,
    assert_source_has_results,
)
from soccer.services.stage_source import (
    default_source,
    league_reset_diff,
    source_status,
    stage_reset_diff,
)
from soccer.stages.fixtures_page import build_page, continue_checks, next_destination
from soccer.stages.withdrawals import open_matches_of
from soccer.templatetags.clash_notices import notices_html
from soccer.views.fixture_preview import parse_edits
from soccer.views.fixtures import build_plan
from soccer.views.progress import rerunnable_count, stage_match_sections, unplaced_count

TIE_TEMPLATE = "stage_entry/populate_from_source_confirm.html"

# Statuses owned by the fixtures pipeline; the UI never overwrites them.
_PIPELINE_STATUSES = frozenset({StageEntry.Status.ADVANCED, StageEntry.Status.ELIMINATED})


def _stage_has_frozen_entries(stage) -> bool:
    return stage.entries.filter(frozen_at__isnull=False).exists()


def _lock_stage_for_write(stage):
    """Row-lock the tournament, then the stage; every StageEntry writer takes them.

    Raises ``core.archive.TournamentArchived`` when the locked tournament is archived.
    Fixture generation takes the same two locks in the same order (``lock_stage``).
    """
    # select_for_update is silently a no-op outside a transaction on SQLite,
    # so guard explicitly to catch a broken call site in tests too.
    if not connection.in_atomic_block:
        raise RuntimeError(  # not translated
            "_lock_stage_for_write() must be called inside transaction.atomic(); "
            "callers depend on the lock serialising with the subsequent write."
        )
    lock_tournament(stage.league.tournament_id)
    Stage.objects.select_for_update().filter(pk=stage.pk).get()


class _EntryPageMixin(CapabilityRequiredMixin, StageScopedMixin):
    required_caps = Cap.LEAGUE_CONFIGURE
    pk_url_kwarg = "eid"

    def list_url(self):
        return self.url("tournament:entry_list")

    def get_success_url(self):
        return self.list_url()


class _FixturesPageMixin:
    """Context of the Fixtures page; the list GET and a failed bulk save render the same page."""

    template_name = "stage_entry/list.html"

    def can_edit_inline(self) -> bool:
        return Cap.LEAGUE_CONFIGURE in self.staff.caps(self.league) and not (
            _stage_has_frozen_entries(self.stage)
        )

    def fixtures_page(self):
        """The interactive page of a soccer stage (``soccer.stages.fixtures_page``): None for
        anyone who may not see the schedule, and for other sports, which keep the plain lists."""
        stage = self.stage
        if stage.league_app != "soccer" or Cap.SCHEDULE_VIEW not in self.staff.caps(self.league):
            return None
        params = self.request.GET if self.request.method == "GET" else QueryDict()
        edits, edit_error = parse_edits(params)
        plan = build_plan(stage, edits, edit_error)
        calendar = app_page_context(
            self.tournament,
            self.staff,
            QueryDict(),
            self.request.get_full_path(),
            stage=stage,
        )
        page = build_page(self, plan, calendar)
        page.calendar_html = mark_safe(
            render_to_string(
                "calendar/_component.html",
                {**calendar, "tournament": self.tournament},
                request=self.request,
            )
        )
        return page

    def bulk_queryset(self):
        return self.stage.entries.select_related("team").exclude(status__in=_PIPELINE_STATUSES)

    def build_bulk_formset(self, data=None):
        return StageEntryBulkFormSet(data, queryset=self.bulk_queryset())

    def get_context_data(self, bulk_formset=None, bulk_errors=(), bulk_stale=False, **kwargs):
        ctx = super().get_context_data(**kwargs)
        entries = list(self.stage.entries.select_related("team").order_by("group", "seed", "id"))
        ctx["entries"] = entries
        ctx["is_frozen"] = _stage_has_frozen_entries(self.stage)
        ctx["has_matches"] = Match.objects.filter(stage=self.stage).exists()
        # Without schedule.edit the panel shows the published version only (V1, Q6): a schedule
        # viewer never sees internal matches.
        public = Cap.SCHEDULE_EDIT not in self.staff.caps(self.league)
        matches, ctx["fixture_sections"] = stage_match_sections(self.stage, public=public)
        ctx["fixture_count"] = len(matches)
        ctx["unplaced_count"] = unplaced_count(matches)
        ctx["rerunnable_count"] = rerunnable_count(matches)
        ctx["pipeline_statuses"] = _PIPELINE_STATUSES
        if self.can_edit_inline():
            ctx["source_status"] = source_status(self.stage)
        ctx["fx"] = self.fixtures_page()
        if ctx["fx"] is not None and not public:
            # The stage schedule page now redirects here (P-C11): its "unpublished changes"
            # banner with the publish link comes along.
            from soccer.publish import matches as publishing

            ctx["changes_count"] = publishing.changed_count(self.tournament, stage=self.stage)
        if self.can_edit_inline():
            formset = bulk_formset or self.build_bulk_formset()
            by_pk = {form.instance.pk: form for form in formset}
            for entry in entries:
                entry.bulk_form = by_pk.get(entry.pk)
            ctx["bulk_formset"] = formset
            ctx["bulk_errors"] = list(bulk_errors)
            ctx["bulk_stale"] = bulk_stale
            if bulk_stale:
                ctx["latest_url"] = self.list_url()
        return ctx


class StageEntryListView(_FixturesPageMixin, PublicOrMemberMixin, StageScopedMixin, ListView):
    context_object_name = "entries"

    def get_queryset(self):
        return self.stage.entries.select_related("team").order_by("group", "seed", "id")


class StageEntryBulkUpdateView(_FixturesPageMixin, _EntryPageMixin, TemplateView):
    """Saves the inline group / seed inputs of the Fixtures page (one button, no JS needed)."""

    http_method_names = ["post", "options"]

    def post(self, request, *args, **kwargs):
        stage = self.stage
        formset = self.build_bulk_formset(request.POST)
        if _stage_has_frozen_entries(stage):
            return self.refuse_frozen()
        if not formset.is_valid():
            return self.render_to_response(
                self.get_context_data(bulk_formset=formset, bulk_errors=self.error_lines(formset))
            )
        if any(form.instance.pk is None for form in formset):
            # An id outside this stage's editable rows (tampered, or the row left meanwhile).
            return self.render_to_response(
                self.get_context_data(
                    bulk_formset=self.rebuild_formset(formset),
                    bulk_errors=[
                        _(
                            "The team list changed meanwhile, so nothing was saved. "
                            "The page now shows the current rows with your values kept."
                        )
                    ],
                    bulk_stale=True,
                ),
                status=409,
            )
        with transaction.atomic():
            _lock_stage_for_write(stage)
            if _stage_has_frozen_entries(stage):
                return self.refuse_frozen()
            locked = {e.pk: e for e in self.bulk_queryset().select_for_update(of=("self",))}
            edits, conflicts = [], []
            for form in formset:
                fields = form.changed_fields()
                if not fields:
                    continue
                row = locked.get(form.instance.pk)
                if row is None:
                    conflicts.append((form.instance.pk, form.instance.team.name))
                    continue
                if form.stale_fields(row, fields):
                    conflicts.append((row.pk, row.team.name))
                    continue
                edits.append((row, form, fields))
            if not conflicts:
                for row, form, fields in edits:
                    for f in fields:
                        setattr(row, f, form.cleaned_data[f])
                    row.save(update_fields=fields)
        if conflicts:
            return self.render_to_response(
                self.get_context_data(
                    bulk_formset=self.rebuild_formset(formset, {pk for pk, _name in conflicts}),
                    bulk_errors=[
                        _(
                            "%(teams)s changed meanwhile, so nothing was saved. Your values are "
                            "kept and the changed rows are highlighted; save again to overwrite "
                            "them."
                        )
                        % {"teams": ", ".join(name for _pk, name in conflicts)}
                    ],
                    bulk_stale=True,
                ),
                status=409,
            )
        if not edits:
            messages.info(request, _("No changes to save."))
        else:
            saved = ngettext(
                "Saved group and seed for %(count)s team.",
                "Saved group and seed for %(count)s teams.",
                len(edits),
            )
            messages.success(request, saved % {"count": len(edits)})
            for group in self.duplicate_seed_groups():
                shared = (
                    _("Two or more teams in group %(number)s share a seed. Saved anyway.")
                    % {"number": group}
                    if group is not None
                    else _("Two or more teams in the ungrouped teams share a seed. Saved anyway.")
                )
                messages.warning(request, shared)
        return redirect(self.list_url())

    def refuse_frozen(self):
        messages.error(
            self.request,
            _(
                "This stage's team list is locked, so no changes were saved. To change groups or "
                "seeds, delete all matches of this stage first."
            ),
        )
        return redirect(self.list_url())

    def rebuild_formset(self, submitted, conflict_pks=frozenset()):
        """A bound formset over the *current* rows that keeps the host's submitted values.

        Rows that left the stage are dropped (the management form stays consistent with
        the inputs rendered). A conflicting row's token is reset to what is stored now, so
        saving again is an explicit overwrite instead of another conflict.
        """
        sent = {f.instance.pk: f for f in submitted if f.instance.pk is not None}
        fresh = list(self.build_bulk_formset())
        rows = [f.instance for f in fresh]
        tokens = {f.instance.pk: f["token"].value() for f in fresh}
        data = {
            "form-TOTAL_FORMS": str(len(rows)),
            "form-INITIAL_FORMS": str(len(rows)),
            "form-MIN_NUM_FORMS": "0",
            "form-MAX_NUM_FORMS": "1000",
        }
        for i, row in enumerate(rows):
            form = sent.get(row.pk)
            group, seed = row.group, row.seed
            token = tokens[row.pk]
            if form is not None:
                group, seed = form.cleaned_data["group"], form.cleaned_data["seed"]
                if row.pk not in conflict_pks:
                    token = form.cleaned_data["token"]
            data.update(
                {
                    f"form-{i}-id": str(row.pk),
                    f"form-{i}-group": blank_if_none(group),
                    f"form-{i}-seed": blank_if_none(seed),
                    f"form-{i}-token": token,
                }
            )
        rebuilt = self.build_bulk_formset(data)
        for form in rebuilt:
            if form.instance.pk in conflict_pks:
                form.mark_conflict()
        return rebuilt

    def error_lines(self, formset):
        lines = [str(e) for e in formset.non_form_errors()]
        for form in formset:
            for field_name, errors in form.errors.items():
                label = form.fields[field_name].label or field_name
                lines.extend(f"{label}: {error}" for error in errors)
        return lines

    def duplicate_seed_groups(self):
        counts = {}
        for group, seed in self.stage.entries.filter(seed__isnull=False).values_list(
            "group", "seed"
        ):
            counts[(group, seed)] = counts.get((group, seed), 0) + 1
        return sorted(
            {g for (g, _), n in counts.items() if n > 1}, key=lambda g: (g is None, g or 0)
        )


class StageEntryCreateView(_EntryPageMixin, FormPageMixin, UniqueRaceMixin, CreateView):
    """Adds a team to the stage, also once its team list is locked (ST-033).

    Fixtures already generated stay as they are; a late team in a Swiss stage joins the next
    round with no points and no goals, ranked by the usual tiebreaks (above teams with a
    negative goal difference), and gets that round's bye when it is the lowest-ranked team
    without one.
    """

    # GET shows the form, POST adds; ProcessFormView.put would delegate to post.
    http_method_names = ["get", "post", "head", "options"]
    form_class = StageEntryForm
    submit_label = pgettext_lazy("button", "Add")
    integrity_error_message = gettext_lazy("This team is already entered in this stage.")

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "stage": self.stage}

    def get_form_title(self):
        return _("Add team to %(stage)s") % {"stage": self.stage.name}

    def form_valid(self, form):
        with transaction.atomic():
            _lock_stage_for_write(self.stage)
            return super().form_valid(form)


class StageEntryDeleteView(_EntryPageMixin, ConfirmDeleteView):
    """Hard delete, pre-freeze only; once frozen the host must Withdraw instead."""

    submit_label = gettext_lazy("Remove entry")

    def get_queryset(self):
        return self.stage.entries.select_related("team")

    def post(self, request, *args, **kwargs):
        with transaction.atomic():
            _lock_stage_for_write(self.stage)
            return super().post(request, *args, **kwargs)

    def check_deletable(self):
        if _stage_has_frozen_entries(self.stage):
            return _(
                "This stage has fixtures, so Remove is unavailable. Withdraw the team "
                "instead (their already-played matches stay intact)."
            )
        team_id = self.object.team_id
        if (
            Match.objects.filter(stage=self.stage, status__in=Match.REPORTED_STATUSES)
            .filter(Q(home_team_id=team_id) | Q(away_team_id=team_id))
            .exists()
        ):
            return _(
                "%(team)s has a reported match in this stage, so it can't be removed. Withdraw "
                "the team instead."
            ) % {"team": self.object.team.name}
        return None

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        # A direct GET of the URL must not promise a removal the POST would refuse:
        # show the refusal instead of the confirm box and button.
        refusal = self.check_deletable()
        if refusal:
            ctx["delete_error"] = refusal
            ctx["confirm_refused"] = True
        return ctx

    def get_confirm_heading(self):
        return _("Remove %(team)s from %(stage)s?") % {
            "team": self.object.team.name,
            "stage": self.stage.name,
        }

    def get_confirm_warning(self):
        entry = self.object
        warning = _(
            "Removes %(team)s from %(stage)s. Nothing else is deleted: the stage has no fixtures "
            "yet, and %(team)s stays in %(league)s."
        ) % {
            "team": entry.team.name,
            "stage": self.stage.name,
            "league": self.stage.league.abbrev,
        }
        if entry.group and entry.seed is not None:
            extra = _("Its group %(group)s and seed %(seed)s in this stage is dropped too.")
        elif entry.group:
            extra = _("Its group %(group)s in this stage is dropped too.")
        elif entry.seed is not None:
            extra = _("Its seed %(seed)s in this stage is dropped too.")
        else:
            return warning
        return f"{warning} {extra % {'group': entry.group, 'seed': entry.seed}}"


class _EntryStatusView(_EntryPageMixin, View):
    """POST-only status flip; works pre- and post-freeze (withdraw is the escape hatch)."""

    http_method_names = ["post", "options"]
    target_status = None

    def post(self, request, *args, **kwargs):
        with transaction.atomic():
            _lock_stage_for_write(self.stage)
            entry = get_object_or_404(
                self.stage.entries.select_for_update().select_related("team"),
                pk=kwargs["eid"],
            )
            status_label = entry.get_status_display().lower()
            if entry.status in _PIPELINE_STATUSES:
                messages.error(
                    request,
                    _(
                        "Cannot change status of %(team)s: the fixtures pipeline marked it "
                        "'%(status)s'. The status follows the stage's fixtures and results, and a "
                        "change by hand can leave the stage inconsistent (an invariant: for "
                        "example a team marked as advanced that has no match to show it). Only a "
                        "site administrator should change it, in the Django admin, and only after "
                        "checking that the fixtures and results still agree with the new status."
                    )
                    % {"team": entry.team.name, "status": status_label},
                )
            elif entry.status == self.target_status:
                messages.info(
                    request,
                    _("%(team)s is already %(status)s.")
                    % {"team": entry.team.name, "status": status_label},
                )
            else:
                entry.status = self.target_status
                entry.save(update_fields=["status"])
        return redirect(self.list_url())


class StageEntryWithdrawView(_EntryStatusView):
    """GET asks first and lists the team's open matches; POST withdraws (nothing else changes).

    Withdrawing forfeits, moves and cancels nothing: the page says what the organizer may do
    about each open match, and an urgent to-do stays until none is left (ISS-6, ISS-7).
    The Fixtures page asks the same question in the shared dialog: its GET (``X-Requested-With:
    fetch``) gets the question as JSON, and the dialog's Withdraw posts here like the page does.
    """

    target_status = StageEntry.Status.WITHDRAWN
    http_method_names = ["get", "post", "head", "options"]
    template_name = "stage_entry/withdraw_confirm.html"

    def get(self, request, *args, **kwargs):
        entry = get_object_or_404(self.stage.entries.select_related("team"), pk=kwargs["eid"])
        popup = request.headers.get("X-Requested-With") == "fetch"
        if entry.status != StageEntry.Status.ACTIVE:
            message = _("%(team)s is already %(status)s.") % {
                "team": entry.team.name,
                "status": entry.get_status_display().lower(),
            }
            if popup:  # the pop-up opens this page instead, which says so
                return JsonResponse({"ok": False, "error": message}, status=409)
            messages.info(request, message)
            return redirect(self.list_url())
        tz = tournament_tz(self.tournament)
        rows = [
            {
                "match": match,
                "when": match.scheduled_start.astimezone(tz) if match.scheduled_start else None,
                "url": reverse(
                    "soccer:match_edit",
                    kwargs={"slug": self.tournament.slug, "number": match.number},
                ),
            }
            for match in open_matches_of(entry.team_id, self.stage)
        ]
        if popup:
            return JsonResponse(self._question(entry, rows))
        return render(
            request,
            self.template_name,
            {
                **self.scope_context(),
                "page_crumb": _("Withdraw"),
                "entry": entry,
                "open_matches": rows,
                "calendar_url": reverse(
                    "tournament:calendar", kwargs={"slug": self.tournament.slug}
                ),
                "cancel_url": self.list_url(),
            },
        )

    def _question(self, entry, rows) -> dict:
        """The confirmation page's question for ``rcj.dialog.confirm``."""
        names = {"team": entry.team.name, "stage": self.stage.name}
        body = [
            _(
                "Withdraw takes %(team)s out of %(stage)s; Re-activate on the team list undoes it. "
                "A withdrawn team gets no new fixtures in this stage, and its results so far stay "
                "in the standings. Nothing else changes: no match is forfeited, moved or cancelled "
                "for you."
            )
            % names
        ]
        if rows:
            count = ngettext(
                "%(team)s has %(count)s open match:",
                "%(team)s has %(count)s open matches:",
                len(rows),
            )
            body += [
                _(
                    "After withdrawing, forfeit each open match if the team might come back, or "
                    "reschedule the rounds if it will not. A to-do stays on the dashboard until "
                    "none of these matches is open."
                ),
                count % {**names, "count": len(rows)},
            ]
        else:
            body.append(_("%(team)s has no open matches in %(stage)s.") % names)
        when = pgettext("date format", "D H:i")
        lines = [
            _("#%(number)s %(when)s: %(home)s vs %(away)s")
            % {
                "number": row["match"].number,
                "when": date_filter(row["when"], when) if row["when"] else _("not scheduled"),
                "home": row["match"].home_label,
                "away": row["match"].away_label,
            }
            for row in rows
        ]
        return {
            "title": _("Withdraw %(team)s from %(stage)s?") % names,
            "body": body,
            "lines": lines,
            "action": _("Yes, withdraw %(team)s") % names,
        }


class StageEntryActivateView(_EntryStatusView):
    target_status = StageEntry.Status.ACTIVE


class _ResetToSourceBase(_EntryPageMixin, View):
    """Reset the stage's teams to their source; pre-freeze only (#374).

    GET lists what would change. The first stage adds the league teams that are missing and
    re-activates withdrawn entries, keeping groups and seeds. A later stage is re-seeded
    from its source stage (``auto_seed_from_source``), including the tie-at-the-cut confirm.
    """

    http_method_names = ["get", "post", "head", "options"]
    template_name = "stage_entry/reset_to_source_confirm.html"

    def refusal(self):
        # Rows planned ahead (no teams yet) are not fixtures: Advance treats them as empty too.
        has_fixtures = any(not is_planned_row(m) for m in Match.objects.filter(stage=self.stage))
        if _stage_has_frozen_entries(self.stage) or has_fixtures:
            return _(
                "This stage has fixtures, so its teams can no longer be reset. Delete all matches of "
                "this stage first if you intend to generate the fixtures again."
            )
        return None

    def refuse(self, message):
        messages.error(self.request, message)
        return redirect(self.list_url())

    def get(self, request, *args, **kwargs):
        source = default_source(self.stage)
        if source is None:
            if message := self.refusal():
                return self.refuse(message)
            diff = league_reset_diff(self.stage)
            return self.render_diff(diff, source=None)
        try:
            assert_source_has_results(source)
            plan = preview_auto_seed(self.stage, source)
        except AutoSeedError as exc:
            return self.refuse(str(exc))
        if plan.snapshot is not None:
            exc = AutoSeedTieAtCut(plan.tied_run, plan.rows, plan.snapshot)
            return render(request, TIE_TEMPLATE, self.tie_context(exc, source, plan))
        return self.render_diff(stage_reset_diff(self.stage, plan), source=source, plan=plan)

    def render_diff(self, diff, *, source, plan=None):
        action_label = source_status(self.stage).label
        return render(
            self.request,
            self.template_name,
            {
                **self.scope_context(),
                "page_crumb": action_label,
                "action_label": action_label,
                "source": source,
                "league_source": source is None,
                "diff": diff,
                "plan": plan,
            },
        )

    def post(self, request, *args, **kwargs):
        source = default_source(self.stage)
        if source is None:
            return self.reset_first_stage()
        return self.reset_from_stage(source)

    def reset_first_stage(self):
        stage, request = self.stage, self.request
        _lock_stage_for_write(stage)
        if message := self.refusal():
            return self.refuse(message)
        new_entries = [
            StageEntry(stage=stage, team=team)
            for team in stage.league.teams.exclude(stage_entries__stage=stage)
        ]
        # ignore_conflicts covers a racing manual create where the lock is weaker (SQLite).
        StageEntry.objects.bulk_create(new_entries, ignore_conflicts=True)
        # ignore_conflicts leaves the pks unset: re-read, skipping rows a racing add logged.
        log_bulk(
            not_yet_logged(stage.entries.filter(team_id__in=[e.team_id for e in new_entries])),
            action=LogEntry.Action.CREATE,
            actor=request.user,
            changes_for=created_changes,
        )
        # Per-row save, not update(), so auditlog records who re-activated what.
        withdrawn = list(
            stage.entries.select_for_update().filter(status=StageEntry.Status.WITHDRAWN)
        )
        for entry in withdrawn:
            entry.status = StageEntry.Status.ACTIVE
            entry.save(update_fields=["status"])
        if not new_entries and not withdrawn:
            nothing = _("Nothing to reset: every team in %(league)s is entered.")
            messages.info(request, nothing % {"league": stage.league.abbrev})
            return redirect(self.list_url())
        if new_entries and withdrawn:
            done = ngettext(
                "Reset %(stage)s to %(league)s: added %(count)s team and re-activated %(again)s.",
                "Reset %(stage)s to %(league)s: added %(count)s teams and re-activated %(again)s.",
                len(new_entries),
            )
        elif new_entries:
            done = ngettext(
                "Reset %(stage)s to %(league)s: added %(count)s team.",
                "Reset %(stage)s to %(league)s: added %(count)s teams.",
                len(new_entries),
            )
        else:
            done = _("Reset %(stage)s to %(league)s: re-activated %(again)s.")
        messages.success(
            request,
            done
            % {
                "stage": stage.name,
                "league": stage.league.abbrev,
                "count": len(new_entries),
                "again": len(withdrawn),
            },
        )
        return redirect(self.list_url())

    def reset_from_stage(self, source):
        stage, request = self.stage, self.request
        _lock_stage_for_write(stage)
        selected = None
        if request.POST.get("selection"):
            try:
                selected = [int(v) for v in request.POST.getlist("advance")]
            except ValueError:
                return self.refuse(_("A ticked team is not a valid team id."))
        confirm_cut = _deserialize_cut_snapshot(request.POST.get("confirmed_cut_token"))
        try:
            # The implied source is recorded in the same transaction as the seeding: when the
            # seeding is refused (or waits for the tie confirmation), the link is not left behind.
            with transaction.atomic():
                config = getattr(stage, "soccer_config", None)
                if config is not None and config.seed_source_stage_id != source.pk:
                    # The default source was implied (the previous stage); record it. Through
                    # save(), so auditlog logs the link.
                    config.seed_source_stage = source
                    config.save(update_fields=["seed_source_stage"])
                stage.refresh_from_db()
                result = auto_seed_from_source(
                    stage,
                    confirm_cut=confirm_cut,
                    actor=request.user,
                    selected_team_ids=selected,
                )
        except AutoSeedTieAtCut as exc:
            return render(request, TIE_TEMPLATE, self.tie_context(exc, source))
        except AutoSeedError as exc:
            return self.refuse(str(exc))
        count = len(result.entries)
        messages.success(
            request,
            ngettext(
                "Populated %(count)s seeded entry from %(stage)s.",
                "Populated %(count)s seeded entries from %(stage)s.",
                count,
            )
            % {"count": count, "stage": source.name},
        )
        return redirect(self.list_url())

    def tie_context(self, exc, source, plan=None):
        if plan is None:
            plan = preview_auto_seed(self.stage, source)
        return {
            **self.scope_context(),
            "source_stage": source,
            "diff": stage_reset_diff(self.stage, plan),
            "cut_position": exc.cut_position,
            "tied_rows": tie_rows(plan),
            "confirmed_cut_token": _serialize_cut_snapshot(exc.snapshot),
        }


class StageEntryResetToSourceView(TournamentLockedPostMixin, _ResetToSourceBase):
    """POST runs under the tournament row lock: a late archive answers 423, nothing written."""


class StageUnfreezeView(_EntryPageMixin, View):
    """GET confirms, POST deletes the stage's matches and rounds and clears ``frozen_at``."""

    http_method_names = ["get", "post", "head", "options"]
    template_name = "stage_entry/unfreeze_confirm.html"

    def get(self, request, *args, **kwargs):
        stage = self.stage
        return render(
            request,
            self.template_name,
            {
                **self.scope_context(),
                "page_crumb": _("Delete all matches"),
                "frozen_count": stage.entries.filter(frozen_at__isnull=False).count(),
                "match_count": Match.objects.filter(stage=stage).count(),
            },
        )

    def post(self, request, *args, **kwargs):
        stage = self.stage
        with transaction.atomic():
            _lock_stage_for_write(stage)
            match_count = Match.objects.filter(stage=stage).count()
            # StageRound does not cascade from Match (the FK points the other way).
            Match.objects.filter(stage=stage).delete()
            StageRound.objects.filter(stage=stage).delete()
            # Per-row save, not update(), so auditlog records who unfroze what.
            entries = list(stage.entries.select_for_update().filter(frozen_at__isnull=False))
            for entry in entries:
                entry.frozen_at = None
                entry.save(update_fields=["frozen_at"])

        if not entries and match_count == 0:
            messages.info(request, _("%(stage)s has no matches to delete.") % {"stage": stage.name})
        else:
            deleted = (
                ngettext(
                    "Deleted all %(count)s match of %(stage)s.",
                    "Deleted all %(count)s matches of %(stage)s.",
                    match_count,
                )
                if match_count
                else _("%(stage)s had no matches.")
            ) % {"count": match_count, "stage": stage.name}
            unlocked = _("Its team list is unlocked: generate the fixtures again from Fixtures.")
            messages.success(request, f"{deleted} {unlocked}")
        return redirect(self.list_url())


class StageContinueChecksView(CapabilityRequiredMixin, StageScopedMixin, View):
    """What Continue lists before leaving the fixtures page, as of now (``schedule.view``): the
    page asks when the host presses Continue, after any number of moves it did not reload for,
    and after each calendar write, with ``?notices=1``: then the stage's clash notices above the
    page come too, as HTML (``notices_html``, empty for someone who may not schedule)."""

    required_caps = Cap.SCHEDULE_VIEW
    http_method_names = ["get", "head", "options"]

    def get(self, request, *args, **kwargs):
        if self.stage.league_app != "soccer":  # other sports keep their plain pages
            return JsonResponse({"checks": [], "next": {"label": "", "url": ""}})
        label, url = next_destination(self.stage)
        reply = {"checks": continue_checks(self.stage), "next": {"label": label, "url": url}}
        if request.GET.get("notices"):
            league = self.stage.league
            editable = {league.pk} if Cap.SCHEDULE_EDIT in self.staff.caps(league) else set()
            reply["notices_html"] = notices_html(self.tournament, editable, stage=self.stage)
        response = JsonResponse(reply)
        response["Cache-Control"] = "no-store"
        return response
