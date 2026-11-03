"""The calendar-feed pages (#411): list, form with preview, detail, sync now.

Gate: ``tournament.settings`` (hosts). The feed URL is a secret: no page ever prints it. The
list and detail show the host name only, the edit form a "Replace the address" field.
"""

from __future__ import annotations

from functools import cached_property

from auditlog.models import LogEntry
from django.contrib import messages
from django.core.cache import cache
from django.db import transaction
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.timezone import now as timezone_now
from django.views import View
from django.views.generic import TemplateView

from core.archive_views import TournamentLockedPostMixin
from core.audit import log_change
from core.crud import ConfirmDeleteView
from core.ical import apply, status, sync
from core.ical.fetch import FeedFetchError, host_label
from core.ical.forms import FeedForm, RuleFormSet
from core.ical.parse import FeedParseError
from core.ical_models import CalendarFeed, CalendarSyncRun, HandDeletedBlock, ImportedEvent
from core.mixins import CapabilityRequiredMixin
from core.models import EventBlock
from core.roles import Cap

SYNC_NOW_GAP_SECONDS = 30
PREVIEW_GAP_SECONDS = 10


class _FeedAccess(CapabilityRequiredMixin):
    required_caps = Cap.TOURNAMENT_SETTINGS

    @cached_property
    def feed(self):
        return get_object_or_404(self.tournament.calendar_feeds, pk=self.kwargs["pk"])

    def back(self, name="tournament:calendar_feeds", **kwargs):
        return redirect(self.url(name, **kwargs))


# --- list and detail ------------------------------------------------------------------------


class FeedListView(_FeedAccess, TemplateView):
    template_name = "ical/feeds.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        current = timezone_now()
        feeds = (
            self.tournament.calendar_feeds.annotate(
                event_count=Count("events", distinct=True),
                block_count=Count("blocks", distinct=True),
            )
            .prefetch_related("leagues")
            .order_by("name", "pk")
        )
        rows = []
        for feed in feeds:
            last = feed.runs.first()
            rows.append(
                {
                    "feed": feed,
                    "host": host_label(feed.url),
                    "last_run": last,
                    "failing": sync.failing(feed),
                    "stale": feed.enabled and sync.stale(feed, current),
                    "held": last is not None and last.status == CalendarSyncRun.Status.HELD,
                }
            )
        ctx["rows"] = rows
        ctx["runner_alive"] = status.runner_alive(current)
        ctx["can_add"] = len(rows) < self._cap()
        return ctx

    def _cap(self):
        from django.conf import settings

        return settings.ICAL_FEEDS_PER_TOURNAMENT


class FeedDetailView(_FeedAccess, TemplateView):
    template_name = "ical/feed_detail.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        feed, current = self.feed, timezone_now()
        runs = list(feed.runs.all()[:10])
        last = runs[0] if runs else None
        held = next((r for r in runs[:1] if r.status == CalendarSyncRun.Status.HELD), None)
        latest_ok = next((r for r in runs if r.status == CalendarSyncRun.Status.OK), None)
        ctx.update(
            feed=feed,
            host=host_label(feed.url),
            rules=list(feed.rules.all()),
            leagues=list(feed.leagues.all()),
            events=list(feed.events.all()[:500]),
            event_total=feed.events.count(),
            flagged=list(
                EventBlock.objects.filter(source=feed)
                .filter(Q(locally_edited=True) | ~Q(source_note=""))
                .select_related("league")
            ),
            runs=runs,
            last_run=last,
            held=held,
            held_fresh=sync.held_fresh(held, current) if held else False,
            held_minutes=int(sync.HELD_PLAN_MAX_AGE.total_seconds() // 60),
            hidden_by_hand=list(feed.hand_deleted.select_related("league", "deleted_by")),
            clashes=(latest_ok.clashes if latest_ok else []),
            failing=sync.failing(feed),
            stale=feed.enabled and sync.stale(feed, current),
            runner_alive=status.runner_alive(current),
            kinds=CalendarFeed.Kind.choices,
        )
        return ctx


# --- create, edit, preview -----------------------------------------------------------------------


class _FeedFormView(_FeedAccess, View):
    template_name = "ical/feed_form.html"

    def instance(self):
        return CalendarFeed(tournament=self.tournament)

    def render_form(self, request, form, formset, *, preview=None, error="", status_code=200):
        return render(
            request,
            self.template_name,
            {
                "tournament": self.tournament,
                "form": form,
                "formset": formset,
                "feed": form.instance if form.instance.pk else None,
                "masked": form.instance.masked_url if form.instance.pk else "",
                "preview": preview,
                "preview_error": error,
                "form_title": self.title,
                "kinds": CalendarFeed.Kind.choices,
                "feeds_url": self.url("tournament:calendar_feeds"),
            },
            status=status_code,
        )

    def get(self, request, *args, **kwargs):
        instance = self.instance()
        form = FeedForm(instance=instance, tournament=self.tournament)
        return self.render_form(request, form, RuleFormSet(instance=instance))

    def post(self, request, *args, **kwargs):
        instance = self.instance()
        form = FeedForm(request.POST, instance=instance, tournament=self.tournament)
        formset = RuleFormSet(request.POST, instance=instance)
        if not (form.is_valid() and formset.is_valid()):
            return self.render_form(request, form, formset, status_code=400)
        feed = form.save(commit=False)
        public_changed = bool(feed.pk) and "show_public" in form.changed_data
        if not feed.pk:
            feed.created_by = request.user
        feed.save()
        form.save_m2m()
        if public_changed:
            apply.reapply_feed_public(feed, actor=request.user)
        formset.instance = feed
        rules = formset.save(commit=False)
        for obj in formset.deleted_objects:
            obj.delete()
        for position, rule in enumerate(rules):
            rule.feed = feed
            rule.order = position
            rule.save()
        if getattr(form, "url_changed", False):
            log_change(
                feed,
                action=LogEntry.Action.UPDATE,
                actor=request.user,
                changes={"url": ["(hidden)", "(replaced)"]},
            )
        messages.success(request, self.saved_message)
        return redirect(self.url("tournament:calendar_feed_detail", pk=feed.pk))


class FeedCreateView(TournamentLockedPostMixin, _FeedFormView):
    title = "Add a calendar feed"
    saved_message = "Calendar saved. Press Sync now to import it."


class FeedEditView(TournamentLockedPostMixin, _FeedFormView):
    title = "Edit calendar feed"
    saved_message = "Calendar saved."

    def instance(self):
        return self.feed


class FeedPreviewView(_FeedFormView):
    """POST the form: fetch and show what the feed would bring in, without saving anything.
    Not under the tournament lock (a fetch takes seconds); it writes nothing."""

    http_method_names = ["post"]
    title = "Calendar feed"

    def post(self, request, *args, **kwargs):
        feed_id = request.POST.get("feed")
        existing = None
        if feed_id:
            existing = get_object_or_404(self.tournament.calendar_feeds, pk=feed_id)
        instance = existing or CalendarFeed(tournament=self.tournament)
        self.title = "Edit calendar feed" if existing else "Add a calendar feed"
        form = FeedForm(request.POST, instance=instance, tournament=self.tournament)
        formset = RuleFormSet(request.POST, instance=instance)
        if not (form.is_valid() and formset.is_valid()):
            return self.render_form(request, form, formset, status_code=400)
        url = form.new_url or (existing.url if existing else "")
        if not cache.add(f"ical-preview:{self.tournament.pk}", 1, PREVIEW_GAP_SECONDS):
            return self.render_form(
                request, form, formset, error="Wait a few seconds before previewing again."
            )
        rules = [
            r.instance for r in formset.forms if r.cleaned_data and not r.cleaned_data.get("DELETE")
        ]
        try:
            preview = sync.preview(
                url,
                tournament=self.tournament,
                default_kind=form.cleaned_data["default_kind"],
                rules=rules,
            )
        except (FeedFetchError, FeedParseError) as exc:
            return self.render_form(request, form, formset, error=str(exc))
        except Exception:
            return self.render_form(request, form, formset, error="The calendar could not be read.")
        return self.render_form(request, form, formset, preview=preview)


# --- delete ---------------------------------------------------------------------------------------


class FeedDeleteView(TournamentLockedPostMixin, _FeedAccess, ConfirmDeleteView):
    submit_label = "Delete calendar"

    def get_object(self, queryset=None):
        return self.feed

    def get_success_url(self):
        return self.url("tournament:calendar_feeds")

    def get_confirm_heading(self):
        return f"Delete calendar: {self.object.name}"

    def get_confirm_warning(self):
        blocks = EventBlock.objects.filter(source=self.object)
        edited = blocks.filter(locally_edited=True).count()
        text = (
            f"This also removes the {blocks.count()} event block"
            f"{'' if blocks.count() == 1 else 's'} imported from it"
        )
        if edited:
            text += f" (including {edited} you edited by hand)"
        return text + ". Matches already placed stay where they are."


# --- actions ---------------------------------------------------------------------------------------


class FeedSyncView(_FeedAccess, View):
    """POST: sync now (inline, bounded by the fetch time cap). ``apply=1`` applies a sync the
    fuse held. Not under the tournament lock: ``sync_feed`` takes it only to write."""

    http_method_names = ["post"]

    def post(self, request, *args, **kwargs):
        feed = self.feed
        apply_held = None
        stale_plan = False
        if request.POST.get("apply"):
            held = feed.runs.first()
            if held is None or held.status != CalendarSyncRun.Status.HELD or not held.held_detail:
                messages.error(request, "There is no held sync to apply.")
                return self.back("tournament:calendar_feed_detail", pk=feed.pk)
            apply_held = held.pk
            stale_plan = not sync.held_fresh(held, timezone_now())
        elif not cache.add(f"ical-sync-now:{feed.pk}", 1, SYNC_NOW_GAP_SECONDS):
            messages.warning(request, "That calendar was just synced. Wait a moment.")
            return self.back("tournament:calendar_feed_detail", pk=feed.pk)
        run = sync.sync_feed(feed.pk, trigger="manual", actor=request.user, apply_held=apply_held)
        if stale_plan:
            minutes = int(sync.HELD_PLAN_MAX_AGE.total_seconds() // 60)
            messages.info(
                request,
                f"The held sync was more than {minutes} minutes old, so the calendar was "
                "fetched again and nothing from the old plan was applied. "
                + (
                    "Look at the new plan below and apply it if it is right."
                    if run.status == CalendarSyncRun.Status.HELD
                    else "It no longer looked like an emptied calendar, so it was synced normally."
                ),
            )
        messages.add_message(
            request,
            {"ok": messages.SUCCESS, "unchanged": messages.SUCCESS}.get(
                run.status, messages.WARNING
            ),
            _run_message(run),
        )
        return self.back("tournament:calendar_feed_detail", pk=feed.pk)


def _run_message(run) -> str:
    if run.status == "ok":
        return (
            f"Synced: {run.added} added, {run.updated} changed, {run.removed} removed"
            f"{f', {run.flagged} flagged' if run.flagged else ''}."
            f"{f' {len(run.clashes)} match clash(es) to look at.' if run.clashes else ''}"
        )
    if run.status == "unchanged":
        return "Nothing changed in the calendar."
    if run.status == "held":
        return run.error or "The sync is held for review."
    return f"The sync failed: {run.error}"


class FeedEventKindView(TournamentLockedPostMixin, _FeedAccess, View):
    http_method_names = ["post"]

    def post(self, request, *args, **kwargs):
        event = get_object_or_404(ImportedEvent, pk=kwargs["event_pk"], feed=self.feed)
        kind = request.POST.get("kind", "")
        if kind not in {"", *dict(CalendarFeed.Kind.choices)}:
            messages.error(request, "Choose a kind.")
        else:
            apply.set_event_kind(event, kind, actor=request.user)
            messages.success(request, "Saved. This choice stays through later syncs.")
        return self.back("tournament:calendar_feed_detail", pk=self.feed.pk)


class FeedBlockResyncView(TournamentLockedPostMixin, _FeedAccess, View):
    http_method_names = ["post"]

    def post(self, request, *args, **kwargs):
        block = get_object_or_404(
            EventBlock.objects.select_related("source", "source_event"),
            pk=kwargs["block_pk"],
            source=self.feed,
        )
        with transaction.atomic():
            message = apply.resync_block(block, actor=request.user)
        messages.success(request, message)
        return self.back("tournament:calendar_feed_detail", pk=self.feed.pk)


class FeedEventPublicView(TournamentLockedPostMixin, _FeedAccess, View):
    """Per-entry public / not-public choice; "follow the calendar" clears it. Survives syncs."""

    http_method_names = ["post"]
    CHOICES = {"": None, "public": True, "private": False}

    def post(self, request, *args, **kwargs):
        event = get_object_or_404(ImportedEvent, pk=kwargs["event_pk"], feed=self.feed)
        choice = request.POST.get("public", "")
        if choice not in self.CHOICES:
            messages.error(request, "Choose public, not public, or follow the calendar.")
        else:
            apply.set_event_public(event, self.CHOICES[choice], actor=request.user)
            messages.success(request, "Saved. This choice stays through later syncs.")
        return self.back("tournament:calendar_feed_detail", pk=self.feed.pk)


class FeedRestoreBlockView(TournamentLockedPostMixin, _FeedAccess, View):
    """Bring back an imported block someone deleted by hand."""

    http_method_names = ["post"]

    def post(self, request, *args, **kwargs):
        marker = get_object_or_404(
            HandDeletedBlock.objects.select_related("source_event", "feed"),
            pk=kwargs["marker_pk"],
            feed=self.feed,
        )
        with transaction.atomic():
            message = apply.restore_hand_deleted(marker, actor=request.user)
        messages.success(request, message)
        return self.back("tournament:calendar_feed_detail", pk=self.feed.pk)
