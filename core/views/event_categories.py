"""Calendar -> Event categories (P-C2, AUD-2 a): table of categories and reassign-on-delete."""

import json

from django.contrib import messages
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect
from django.utils.html import format_html
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, ngettext
from django.views.generic import TemplateView

from core.ids import parse_pk
from core.mixins import TournamentLockedPostMixin
from core.roles import Cap
from core.team_events import categories as cats
from core.views.team_event import _EventAccessMixin
from core.web.crud import ReassignDeleteView


def _posted_needs(post, label_name, count_name):
    if label_name not in post:
        return None
    return list(zip(post.getlist(label_name), post.getlist(count_name), strict=False))


def _reminder_text(rule) -> str:
    from core.notifications import reminders

    if rule is None or not rule.reminders:
        return ""
    befores = [e["before"] for e in rule.reminders if "before" in e]
    fixed = any("at" in e for e in rule.reminders)
    if not befores:
        return _("fixed times") if fixed else ""
    text = _("%(times)s + fixed times before") if fixed else _("%(times)s before")
    return text % {"times": ", ".join(reminders.describe(m) for m in sorted(befores, reverse=True))}


class EventCategoriesView(TournamentLockedPostMixin, _EventAccessMixin, TemplateView):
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
                "others_json": json.dumps([[o.pk, o.shown] for o in movable if o.pk != c.pk]),
                "reminders": _reminder_text(rules.get(c.key)),
                "scheduling": dict(cats.SCHEDULING_CHOICES).get(c.default_scheduling, ""),
                "has_rule": c.key in rules,
                "deletable": not c.built_in and c.pk is not None,
            }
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

    def locked_post(self, request, *args, **kwargs):
        post = request.POST
        cats.ensure(self.tournament)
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
            for row in rows:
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
        messages.success(request, _("Saved the calendar item categories."))
        return redirect(self.url("tournament:event_categories"))


class EventCategoryDeleteView(_EventAccessMixin, ReassignDeleteView):
    required_caps = {"GET": Cap.TOURNAMENT_SETTINGS, "POST": Cap.TOURNAMENT_SETTINGS}
    page_title = gettext_lazy("Calendar Item Categories")
    tournament_heading = gettext_lazy("Calendar item categories")
    list_url_name = "tournament:event_categories"
    error_cls = cats.CategoryError

    def get_item(self):
        return get_object_or_404(
            self.tournament.event_categories.all(), pk=self.kwargs["pk"], built_in=False
        )

    def confirm_context(self, item):
        events = cats.events_in(self.tournament, item.key)
        count = len(events)
        others = [
            c for c in cats.categories_of(self.tournament, for_events=True) if c.pk != item.pk
        ]
        lead = (
            format_html(
                ngettext(
                    "<strong>{count} calendar item</strong> is in this category. Move it to another "
                    "category first.",
                    "<strong>{count} calendar items</strong> are in this category. Move them to "
                    "another category first.",
                    count,
                ),
                count=count,
            )
            if count
            else _("No calendar item is in this category.")
        )
        warning = (
            _(
                "The category goes for good. Reminder rules set for it go with it; the moved "
                "calendar items follow the rules of the category they move to."
            )
            if count
            else _("The category goes for good. Reminder rules set for it go with it.")
        )
        return {
            "confirm_heading": _("Delete the category %(name)s") % {"name": item.shown},
            "lead_html": lead,
            "warning_text": warning,
            "in_use": bool(count),
            "move_choices": [(c.pk, c.shown) for c in others],
        }

    def resolve_target(self, raw_value: str):
        pk = parse_pk(raw_value)
        return self.tournament.event_categories.filter(pk=pk).first() if pk is not None else None

    def perform_delete(self, item, move_to):
        moved = cats.delete_category(item, move_to=move_to)
        if not moved:
            return moved, _("Deleted %(name)s.") % {"name": item.shown}
        message = ngettext(
            "Deleted %(name)s; moved %(count)s calendar item to %(target)s.",
            "Deleted %(name)s; moved %(count)s calendar items to %(target)s.",
            moved,
        )
        return moved, message % {"name": item.shown, "count": moved, "target": move_to.shown}
