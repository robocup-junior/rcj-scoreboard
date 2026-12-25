"""Reset a stage's teams to where they come from: the league, or the stage before."""

from django.contrib import messages
from django.core import signing
from django.db import transaction
from django.shortcuts import redirect, render
from django.template.defaultfilters import pluralize
from django.views import View

from core.activity.audit import log_created
from core.archive_views import TournamentLockedPostMixin
from core.models import StageEntry
from soccer.fixtures.single_elim import drawn_matches
from soccer.services.advance import tie_rows
from soccer.services.auto_seed import (
    AutoSeedError,
    AutoSeedTieAtCut,
    ConfirmedCutSnapshot,
    auto_seed_from_source,
    no_results_message,
    selection_plan,
)
from soccer.services.stage_source import (
    default_source,
    league_reset_diff,
    source_status,
    stage_reset_diff,
)
from soccer.views.stage_entry import EntryPageMixin, has_frozen_entries, lock_stage_for_write

TIE_TEMPLATE = "stage_entry/populate_from_source_confirm.html"
# The salt keeps tokens signed for other purposes (e.g. password reset) from replaying here.
_CONFIRM_SALT = "soccer.auto_seed.cut_snapshot"
# Long enough to review the tie, short enough that a stale tab can't confirm drifted state.
_CONFIRM_MAX_AGE_SECONDS = 3600


def _serialize_cut_snapshot(snapshot):
    """Signed token for a hidden field; sets are sorted so equal snapshots encode equally."""
    return signing.dumps(
        {
            "cut": snapshot.cut_position,
            "tied": sorted(snapshot.tied_ids),
            "qual": sorted(snapshot.qualifying_ids),
        },
        salt=_CONFIRM_SALT,
    )


def _deserialize_cut_snapshot(token):
    """The ``ConfirmedCutSnapshot`` in ``token``, or ``None`` if missing, forged or expired."""
    try:
        payload = signing.loads(token or "", salt=_CONFIRM_SALT, max_age=_CONFIRM_MAX_AGE_SECONDS)
    except signing.BadSignature:
        return None
    return ConfirmedCutSnapshot(
        cut_position=payload["cut"],
        tied_ids=frozenset(payload["tied"]),
        qualifying_ids=frozenset(payload["qual"]),
    )


class StageEntryResetToSourceView(TournamentLockedPostMixin, EntryPageMixin, View):
    """Reset the stage's teams to their source; pre-freeze only.

    GET lists what would change. The first stage adds the league teams that are missing and
    re-activates withdrawn entries, keeping groups and seeds. A later stage is re-seeded
    from its source stage (``auto_seed_from_source``), including the tie-at-the-cut confirm.
    """

    http_method_names = ["get", "post", "head", "options"]
    template_name = "stage_entry/reset_to_source_confirm.html"

    def refusal(self):
        # Rows planned ahead (no teams yet) are not fixtures: Advance treats them as empty too.
        if has_frozen_entries(self.stage) or drawn_matches(self.stage).exists():
            return (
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
        if message := no_results_message(source):
            return self.refuse(message)
        try:
            plan = selection_plan(self.stage, source)
        except AutoSeedError as exc:
            return self.refuse(str(exc))
        if plan.snapshot is not None:
            return render(request, TIE_TEMPLATE, self.tie_context(plan))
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

    def locked_post(self, request, *args, **kwargs):
        source = default_source(self.stage)
        if source is None:
            return self.reset_first_stage()
        return self.reset_from_stage(source)

    def reset_first_stage(self):
        stage, request = self.stage, self.request
        lock_stage_for_write(stage)
        if message := self.refusal():
            return self.refuse(message)
        new_entries = [
            StageEntry(stage=stage, team=team)
            for team in stage.league.teams.exclude(stage_entries__stage=stage)
        ]
        # ignore_conflicts covers an entry made in the admin, which takes no lock.
        StageEntry.objects.bulk_create(new_entries, ignore_conflicts=True)
        # ignore_conflicts leaves the pks unset: re-read, skipping rows a racing add logged.
        log_created(
            stage.entries.filter(team_id__in=[e.team_id for e in new_entries]), actor=request.user
        )
        # Per-row save, not update(), so auditlog records who re-activated what.
        withdrawn = list(
            stage.entries.select_for_update().filter(status=StageEntry.Status.WITHDRAWN)
        )
        for entry in withdrawn:
            entry.status = StageEntry.Status.ACTIVE
            entry.save(update_fields=["status"])
        if not new_entries and not withdrawn:
            messages.info(
                request, f"Nothing to reset: every team in {stage.league.abbrev} is entered."
            )
            return redirect(self.list_url())
        parts = []
        if new_entries:
            parts.append(f"added {len(new_entries)} team{pluralize(len(new_entries))}")
        if withdrawn:
            parts.append(f"re-activated {len(withdrawn)}")
        messages.success(
            request, f"Reset {stage.name} to {stage.league.abbrev}: {' and '.join(parts)}."
        )
        return redirect(self.list_url())

    def reset_from_stage(self, source):
        stage, request = self.stage, self.request
        lock_stage_for_write(stage)
        selected = None
        if request.POST.get("selection"):
            try:
                selected = [int(v) for v in request.POST.getlist("advance")]
            except ValueError:
                return self.refuse("A ticked team is not a valid team id.")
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
                entries = auto_seed_from_source(
                    stage,
                    confirm_cut=confirm_cut,
                    actor=request.user,
                    selected_team_ids=selected,
                )
        except AutoSeedTieAtCut as exc:
            return render(request, TIE_TEMPLATE, self.tie_context(exc.plan))
        except AutoSeedError as exc:
            return self.refuse(str(exc))
        count = len(entries)
        messages.success(
            request,
            f"Populated {count} seeded entr{'y' if count == 1 else 'ies'} from {source.name}.",
        )
        return redirect(self.list_url())

    def tie_context(self, plan):
        return {
            **self.scope_context(),
            "source_stage": plan.source,
            "diff": stage_reset_diff(self.stage, plan),
            "tied_rows": tie_rows(plan),
            "confirmed_cut_token": _serialize_cut_snapshot(plan.snapshot),
        }
