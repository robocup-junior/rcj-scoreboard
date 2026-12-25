"""Calendar -> Event categories: the table of every category and deleting one."""

import json

from core.ids import parse_pk
from core.roles import Cap
from core.team_events import categories as cats
from core.team_events.models import SCHEDULING_CHOICES, WHO_VALUES
from core.views.team_event import _EventAccessMixin
from core.web.crud import EditableListView, MoveAndDeleteView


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


class EventCategoriesView(_EventAccessMixin, EditableListView):
    """One table of every category with its defaults. Everyone who sees the calendar reads it;
    hosts edit it (a category is tournament-local)."""

    template_name = "team_events/categories.html"
    required_caps = {"GET": Cap.SCHEDULE_VIEW, "POST": Cap.TOURNAMENT_SETTINGS}
    listing = cats.CATEGORIES

    def stored_rows(self):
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
                "scheduling": dict(SCHEDULING_CHOICES).get(c.default_scheduling, ""),
                "deletable": not c.built_in and c.pk is not None,
            }
            # Built-in categories first, then the tournament's own (the add row sits above both).
            for c in sorted(cats.categories_of(self.tournament), key=lambda c: not c.built_in)
        ]

    def get_context_data(self, **kwargs):
        post = self.request.POST
        return super().get_context_data(
            who_values=WHO_VALUES,
            scheduling_choices=SCHEDULING_CHOICES,
            can_edit=self.is_host and not self.tournament.is_archived,
            new=post,
            new_who=post.getlist("new_who"),
            **kwargs,
        )

    def rows(self):
        post = self.request.POST
        rows = self.stored_rows()
        for row in rows:
            c = row["c"]
            if f"label_{c.pk}" not in post:
                continue
            c.label = post[f"label_{c.pk}"]
            c.colour = "" if post.get(f"auto_{c.pk}") else post.get(f"colour_{c.pk}", "")
            c.default_who = cats.clean_who(post.getlist(f"who_{c.pk}"))
            c.default_scheduling = cats.clean_scheduling(post.get(f"scheduling_{c.pk}", ""))
            c.default_public = post.get(f"public_{c.pk}") == "1"
            needs = _posted_needs(post, f"need_label_{c.pk}", f"need_count_{c.pk}")
            if needs is not None:
                c.needs = [
                    {"label": label, "count": count}
                    for label, count in needs
                    if label.strip() or count.strip()
                ]
        return rows

    def save_rows(self, post):
        for row in cats.categories_of(self.tournament):
            if f"label_{row.pk}" not in post:
                continue
            cats.update_category(
                row,
                label=post[f"label_{row.pk}"],
                colour="" if post.get(f"auto_{row.pk}") else post.get(f"colour_{row.pk}", ""),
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
        return "Saved the calendar item categories."


class EventCategoryDeleteView(_EventAccessMixin, MoveAndDeleteView):
    template_name = "team_events/category_delete.html"
    required_caps = {"GET": Cap.TOURNAMENT_SETTINGS, "POST": Cap.TOURNAMENT_SETTINGS}
    listing = cats.CATEGORIES
    back = "tournament:event_categories"
    counted = "calendar item"

    def count(self):
        return len(cats.events_in(self.tournament, self.row.key))

    def others(self):
        rows = cats.categories_of(self.tournament, for_events=True)
        return [(c.pk, c.label) for c in rows if c.pk != self.row.pk]

    def delete_row(self, move_to):
        target = self.tournament.event_categories.filter(pk=parse_pk(move_to)).first()
        return cats.delete_category(self.row, move_to=target)
