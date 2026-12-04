"""Calendar -> Event categories (P-C2, AUD-2 a): the table of every category and deleting
one."""

import json
from functools import cached_property

from django.contrib import messages
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect
from django.views.generic import TemplateView

from core.mixins import archived_response
from core.roles import Cap
from core.team_events import categories as cats
from core.views.team_event import _EventAccessMixin


def _posted_needs(post, label_name, count_name):
    """The ``(label, count)`` rows of one category's People needed cell; ``None`` when the
    cell was not on the page (a built-in category without one keeps its needs)."""
    if label_name not in post:
        return None
    return list(zip(post.getlist(label_name), post.getlist(count_name), strict=False))


def _reminder_text(rule) -> str:
    from core.notifications import reminders

    if rule is None or not rule.reminders:
        return ""
    befores = [e["before"] for e in rule.reminders if "before" in e]
    text = ", ".join(reminders.describe(m) for m in sorted(befores, reverse=True))
    if any("at" in e for e in rule.reminders):
        text = (text + " + fixed times").lstrip(" +")
    return text + " before" if befores else text


class EventCategoriesView(_EventAccessMixin, TemplateView):
    """Calendar -> Event categories: one table of every category with its defaults. Everyone who
    sees the calendar reads it; hosts edit it (a category is tournament-local)."""

    template_name = "team_events/categories.html"
    required_caps = {"GET": Cap.SCHEDULE_VIEW, "POST": Cap.TOURNAMENT_SETTINGS}

    def rows(self):
        from core.notifications.models import ReminderRule

        counts = cats.item_counts(self.tournament)
        rules = {
            r.category: r
            for r in ReminderRule.objects.filter(
                tournament=self.tournament, discipline="", league=None, team=None, item_key=""
            )
        }
        movable = [
            c for c in cats.categories_of(self.tournament, for_events=True) if c.pk is not None
        ]
        return [
            {
                "c": c,
                "count": counts.get(c.key, 0),
                # Where the items of this category can go: the Delete dialog's "Move them to".
                "others_json": json.dumps([[o.pk, o.label] for o in movable if o.pk != c.pk]),
                "reminders": _reminder_text(rules.get(c.key)),
                "scheduling": dict(cats.SCHEDULING_CHOICES).get(c.default_scheduling, ""),
                "has_rule": c.key in rules,
                "deletable": not c.built_in and c.pk is not None,
            }
            # Built-in categories first, then the tournament's own (the add row sits above both).
            for c in sorted(cats.categories_of(self.tournament), key=lambda c: not c.built_in)
        ]

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update(
            rows=kwargs.get("rows") or self.rows(),
            who_values=cats.WHO_VALUES,
            scheduling_choices=cats.SCHEDULING_CHOICES,
            can_edit=self.is_host and not self.tournament.is_archived,
            error=kwargs.get("error", ""),
            new=kwargs.get("new", {}),
        )
        return ctx

    def post(self, request, *args, **kwargs):
        if self.tournament.is_archived:
            return archived_response(request, self.tournament)
        post = request.POST
        cats.ensure(self.tournament)  # a write: only this POST stores a missing seed
        try:
            with transaction.atomic():
                for row in cats.categories_of(self.tournament):
                    if f"label_{row.pk}" not in post:
                        continue
                    cats.update_category(
                        row,
                        label=post.get(f"label_{row.pk}", ""),
                        colour=""
                        if post.get(f"auto_{row.pk}")
                        else post.get(f"colour_{row.pk}", ""),
                        who=post.getlist(f"who_{row.pk}"),
                        scheduling=post.get(f"scheduling_{row.pk}", ""),
                        public=post.get(f"public_{row.pk}") == "1",
                        needs=_posted_needs(post, f"need_label_{row.pk}", f"need_count_{row.pk}"),
                    )
                if post.get("new_label", "").strip():
                    cats.add_category(
                        self.tournament,
                        post["new_label"],
                        colour="" if post.get("new_auto") else post.get("new_colour", ""),
                        who=post.getlist("new_who"),
                        scheduling=post.get("new_scheduling", ""),
                        public=post.get("new_public") == "1",
                        needs=_posted_needs(post, "new_need_label", "new_need_count") or (),
                    )
        except cats.CategoryError as exc:
            rows = self.rows()
            for row in rows:  # the People needed cells as typed, not as stored
                typed = _posted_needs(
                    post, f"need_label_{row['c'].pk}", f"need_count_{row['c'].pk}"
                )
                if typed is not None:
                    row["c"].needs = [
                        {"label": label, "count": count}
                        for label, count in typed
                        if label.strip() or count.strip()
                    ]
            return self.render_to_response(
                self.get_context_data(error=str(exc), new=post, rows=rows), status=400
            )
        messages.success(request, "Saved the calendar item categories.")
        return redirect(self.url("tournament:event_categories"))


class EventCategoryDeleteView(_EventAccessMixin, TemplateView):
    """The red confirmation: an unused category goes at once; with items it asks where they go."""

    template_name = "team_events/category_delete.html"
    required_caps = {"GET": Cap.TOURNAMENT_SETTINGS, "POST": Cap.TOURNAMENT_SETTINGS}

    @cached_property
    def category(self):
        return get_object_or_404(
            self.tournament.event_categories.all(), pk=self.kwargs["pk"], built_in=False
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        events = cats.events_in(self.tournament, self.category.key)
        ctx.update(
            category=self.category,
            events=events,
            others=[
                c
                for c in cats.categories_of(self.tournament, for_events=True)
                if c.pk != self.category.pk
            ],
            error=kwargs.get("error", ""),
            cancel_url=self.url("tournament:event_categories"),
        )
        return ctx

    def post(self, request, *args, **kwargs):
        if self.tournament.is_archived:
            return archived_response(request, self.tournament)
        move_to = None
        if request.POST.get("move_to"):
            move_to = self.tournament.event_categories.filter(pk=request.POST["move_to"]).first()
        try:
            moved = cats.delete_category(self.category, move_to=move_to)
        except cats.CategoryError as exc:
            return self.render_to_response(self.get_context_data(error=str(exc)), status=400)
        messages.success(
            request,
            f"Deleted {self.category.label}"
            + (
                f"; moved {moved} calendar item{'s' if moved != 1 else ''} to {move_to.label}."
                if moved
                else "."
            ),
        )
        return redirect(self.url("tournament:event_categories"))
