"""A team's own match reminders: what its form shows, and saving it.

They are one ``ReminderRule`` of the team; without it the reminders of the levels above are in
force. The minimum those levels insist on always stays.
"""

from functools import cached_property

from core.concurrency import posted_token_matches
from core.notifications import reminders
from core.notifications.models import ReminderRule

#: ``core.notifications.reminders.specificity`` of a team's own match rule.
_TEAM_RULE = (0, 1, 0, 0, 1)


class TeamReminders:
    def __init__(self, team):
        self.team = team
        self.tournament = team.league.tournament
        self.rules = reminders.load_rules(self.tournament)
        self.target = reminders.Target(
            category=reminders.MATCH,
            discipline=team.league.league_type,
            league_id=team.league_id,
            team_id=team.pk,
        )

    @cached_property
    def own(self) -> ReminderRule | None:
        """The team's own rule."""
        return next(
            (
                rule
                for rule in self.rules
                if rule.team_id == self.team.pk
                and rule.category == reminders.MATCH
                and not rule.item_key
                and rule.league_id is None
                and not rule.discipline
            ),
            None,
        )

    @cached_property
    def token(self) -> str:
        return reminders.edit_token(
            self.tournament, (r for r in self.rules if reminders.matches(r, self.target))
        )

    def is_current(self, post) -> bool:
        """Whether the rules are still as the posting form showed them."""
        return posted_token_matches(self.token, post)

    def context(self) -> dict:
        """What the form (``notifications/_team_reminders.html``) shows: the team's own rule, else
        the reminders in force for its matches, and the minimum from the levels above."""
        floor = reminders.minimum_above(self.rules, self.target, below=_TEAM_RULE)
        effective = reminders.effective_with_source(self.rules, self.target)
        context = {
            "reminder_own": self.own is not None,
            "reminder_token": self.token,
            "reminder_rows": reminders.rows(effective.befores),
            "reminder_source": self._source_line(effective.rule),
            "reminder_floor": [reminders.describe(m) for m in floor],
            "reminder_units": [unit for unit, _ in reminders.UNITS],
        }
        if self.own is not None:
            # What "Back to ..." puts in the place of the team's own list, and where it comes from.
            above = [r for r in self.rules if r is not self.own]
            inherited = reminders.effective_with_source(above, self.target)
            context["reminder_back_label"] = (
                self._level_label(inherited.rule) if inherited.rule else "the tournament's"
            )
            context["reminder_back_text"] = (
                ", ".join(reminders.describe(m) for m in inherited.befores) + " before"
                if inherited.befores
                else "no reminders"
            )
            context["reminder_own_text"] = ", ".join(
                reminders.describe(m) for m in reminders.befores(self.own.reminders)
            )
        return context

    def use_default(self) -> None:
        """Go back to the reminders of the levels above."""
        if self.own is not None:
            self.own.delete()

    def save(self, post, by) -> None:
        """Store the form's rows as the team's own rule. Raises ``ReminderError`` when they are not
        valid or leave out one of the minimum."""
        own = reminders.parse_rows(post, "own")
        if not own:
            raise reminders.ReminderError("Add at least one reminder, or use the default.")
        reminders.check_lower_level(self.rules, self.target, own, _TEAM_RULE)
        ReminderRule.objects.update_or_create(
            tournament=self.tournament,
            category=reminders.MATCH,
            discipline="",
            league=None,
            team=self.team,
            item_key="",
            defaults={"reminders": reminders.as_entries(own), "set_by": by},
        )

    def _level_label(self, rule) -> str:
        """Whose rule it is, in words: "this team's own", "the SE league's", ..."""
        league = self.team.league
        return {
            "team": "this team's own",
            "league": f"the {league.name} league's",
            "discipline": f"{league.get_league_type_display()}'s",
            "item": "one match's own",
            "tournament": "the tournament's",
        }[reminders.level(rule)]

    def _source_line(self, rule) -> str:
        if rule is None:
            return "No reminders apply to this team's matches."
        if reminders.level(rule) == "team":
            return "These are this team's own reminders."
        for_what = "" if rule.category else " for every calendar item category"
        return f"These come from {self._level_label(rule)} reminders{for_what}."
