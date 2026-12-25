"""“Back to the suggested reminders” of the notification settings page."""

from functools import cached_property

from django.template.defaultfilters import pluralize

from core.notifications import reminders
from core.notifications.models import NotificationSettings

#: The categories the texts name, with their titles.
TITLES = {
    reminders.BRIEFING: "Referee briefing",
    reminders.SHIFT: "Referee shift",
    reminders.MATCH: "Team match",
}


def _in_words(rules, fixed: int) -> str:
    """The reminders of ``rules`` in words: the times per category, the least a team may be
    sent, and how many ``fixed`` times one-off items have."""
    by_category = {rule.category: rule for rule in rules}

    def times(category, name):
        rule = by_category.get(category)
        found = reminders.befores(getattr(rule, name)) if rule else []
        return ", ".join(reminders.describe(m) for m in found)

    parts = [f"{title}: {times(c, 'reminders') or 'none'} before" for c, title in TITLES.items()]
    least = "; ".join(
        f"{title} {floor}" for c, title in TITLES.items() if (floor := times(c, "minimum"))
    )
    parts.append(f"least a team may be sent: {least or 'no minimum'}")
    parts.append(f"{fixed or 'no'} fixed time{pluralize(fixed)} for one-off calendar items")
    return "; ".join(parts)


class ReminderReset:
    """What the reset drops, what it puts in its place, and the write."""

    def __init__(self, tournament):
        self.tournament = tournament
        rules = reminders.load_rules(tournament)
        #: The saved tournament-level rules of ``TITLES``.
        self.saved = [
            r for r in rules if r.category in TITLES and reminders.level(r) == "tournament"
        ]
        #: The rules of single events, which may hold fixed times.
        self.event_rules = [r for r in rules if r.item_key.startswith("event:")]

    @cached_property
    def token(self) -> str:
        return reminders.edit_token(self.tournament, [*self.saved, *self.event_rules])

    @property
    def replaces(self) -> str:
        if not self.saved:
            return "nothing is saved yet, so only what you have typed on this page and not saved"
        fixed = sum(len(reminders.fixed_times(rule.reminders)) for rule in self.event_rules)
        return (
            f"the saved reminders ({_in_words(self.saved, fixed)}), "
            "and anything typed on this page and not saved"
        )

    @property
    def by(self) -> str:
        suggested = _in_words(reminders.suggested_rules(self.tournament), 0)
        return f"the suggested reminders ({suggested})"

    def restore(self, user) -> None:
        """Write the suggested reminders back and drop every fixed time; an event keeps its own
        times before the start. Makes the settings row when there is none, switched off."""
        NotificationSettings.objects.get_or_create(tournament=self.tournament)
        reminders.seed(self.tournament, overwrite=True)
        for rule in self.event_rules:
            if before := reminders.befores(rule.reminders):
                rule.reminders, rule.set_by = reminders.as_entries(before), user
                rule.save()
            else:
                rule.delete()
