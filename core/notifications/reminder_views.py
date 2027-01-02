"""Tournament reminder rules editor POST view and context builders (S16, S26)."""

from __future__ import annotations

import datetime

from django.contrib import messages
from django.db import transaction
from django.shortcuts import redirect, render
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, ngettext, pgettext
from django.views import View

from core.concurrency import FORM_STALE, posted_token_matches
from core.mixins import CapabilityRequiredMixin, TournamentLockedPostMixin
from core.models import NotificationSettings, ReminderRule, tournament_tz
from core.notifications import reminders
from core.roles import Cap
from core.web.nav import safe_next_url

#: The categories the editor shows, with their titles: ``(category, title)``.
EDITOR_BLOCKS = (
    (reminders.BRIEFING, gettext_lazy("Referee briefing")),
    (reminders.SHIFT, gettext_lazy("Referee shift")),
    (reminders.MATCH, gettext_lazy("Team match")),
)


def _tournament_rules(tournament) -> dict:
    """The tournament-level rule of each editor category: ``{category: ReminderRule}``."""
    return {
        rule.category: rule
        for rule in ReminderRule.objects.filter(
            tournament=tournament,
            category__in=[kind for kind, _title in EDITOR_BLOCKS],
            discipline="",
            league=None,
            team=None,
            item_key="",
        )
    }


def _event_rules(tournament) -> dict:
    """The item rules of events: ``{event pk (str): ReminderRule}``."""
    return {
        rule.item_key.split(":", 1)[1]: rule
        for rule in ReminderRule.objects.filter(
            tournament=tournament, item_key__startswith="event:"
        )
    }


def _befores(entries) -> list[int]:
    return reminders.Effective(entries or [], None, []).befores


def _fixed(entries) -> list:
    return reminders.Effective(entries or [], None, []).fixed_times


def _set_event_times(tournament, pk: str, times, rule, by) -> None:
    """Replace the fixed times of event ``pk``; its times before the start stay."""
    befores = _befores(rule.reminders) if rule is not None else []
    if not times and not befores:
        if rule is not None:
            rule.delete()
        return
    ReminderRule.objects.update_or_create(
        tournament=tournament,
        category="",
        discipline="",
        league=None,
        team=None,
        item_key=f"event:{pk}",
        defaults={"reminders": reminders.as_entries(befores, times), "set_by": by},
    )


class NotificationRemindersView(TournamentLockedPostMixin, CapabilityRequiredMixin, View):
    """POST: the several reminders per category (S16), the minimum set teams cannot go below
    (S26) and the fixed times of one-off events. ``action=defaults`` puts the suggested
    reminders back and drops the fixed times.

    Creates the settings row when there is none (notifications stay off until switched on on
    the settings page).
    """

    required_caps = Cap.TOURNAMENT_SETTINGS
    http_method_names = ["post"]

    def locked_post(self, request, *args, **kwargs):
        tournament = self.tournament
        back = redirect(
            safe_next_url(request, post_only=True) or self.url("tournament:notification_settings")
        )
        saved = _tournament_rules(tournament)
        events = _event_rules(tournament)
        if not posted_token_matches(_reset_token(tournament, saved, events), request.POST):
            return render(
                request,
                "crud/conflict.html",
                {"error": FORM_STALE, "latest_url": back.url},
                status=409,
            )
        if request.POST.get("action") == "defaults":
            plan = reminder_defaults()
            message = _("The default reminders are back.")
        else:
            try:
                plan = plan_from_post(request.POST, tournament)
            except reminders.ReminderError as exc:
                messages.error(request, _("Nothing was saved. %(reason)s") % {"reason": exc})
                return back
            message = _("Reminders saved.")
        with transaction.atomic():
            if not NotificationSettings.objects.filter(tournament=tournament).exists():
                NotificationSettings.objects.create(tournament=tournament)
            if request.POST.get("action") == "defaults":
                reminders.restore_suggested(tournament)
            else:
                for kind, _title in EDITOR_BLOCKS:
                    ReminderRule.objects.update_or_create(
                        tournament=tournament,
                        category=kind,
                        discipline="",
                        league=None,
                        team=None,
                        item_key="",
                        defaults={
                            "reminders": reminders.as_entries(plan["offsets"].get(kind, [])),
                            "minimum": reminders.as_entries(plan["minimum"].get(kind, [])),
                            "set_by": request.user,
                        },
                    )
            # Defaults drop every fixed time; a save replaces only the events it listed.
            changed = events.keys() if plan["once"] is None else plan["once"].keys()
            for pk in changed:
                times = (plan["once"] or {}).get(pk, [])
                _set_event_times(tournament, pk, times, events.get(pk), request.user)
        messages.success(request, message)
        return back


def reminder_defaults() -> dict:
    """The suggested reminders (the seed of ``core.notifications.reminders``), with no fixed times."""
    return {
        "offsets": {kind: list(before) for kind, (before, _floor) in reminders.SEED.items()},
        "minimum": {
            kind: list(floor) for kind, (_before, floor) in reminders.SEED.items() if floor
        },
        "once": None,  # every fixed time goes
    }


def _listed_events(tournament):
    """The one-off events the editor lists (at most 40): no series, venue or briefing."""
    from core.team_events.models import VENUE_KINDS, TeamEvent

    return (
        TeamEvent.objects.filter(tournament=tournament, series="")
        .exclude(kind__in=[*VENUE_KINDS, TeamEvent.Kind.BRIEFING])
        .order_by("starts_at")[:40]
    )


def _parse_times(post, name: str, tz) -> list:
    """The ``datetime-local`` inputs ``name`` (tournament time) as aware datetimes."""
    found = set()
    for raw in post.getlist(name):
        raw = raw.strip()
        if not raw:
            continue
        try:
            value = datetime.datetime.fromisoformat(raw)
        except ValueError as exc:
            raise reminders.ReminderError(
                _("%(value)s is not a date and time.") % {"value": repr(raw)}
            ) from exc
        found.add(value.replace(tzinfo=tz) if value.tzinfo is None else value)
    return sorted(found)


def plan_from_post(post, tournament) -> dict:
    """What a posted editor describes. ``offsets_<category>``, ``minimum_<category>`` (rows
    of ``__value``/``__unit``) and ``once_<event pk>`` (datetime-local inputs, tournament
    time) of the events the editor listed."""
    offsets, floor = {}, {}
    for kind, _title in EDITOR_BLOCKS:
        offsets[kind] = reminders.parse_rows(post, f"offsets_{kind}")
        low = reminders.parse_rows(post, f"minimum_{kind}")
        if low:
            floor[kind] = low
    tz = tournament_tz(tournament)
    once = {
        str(event.pk): _parse_times(post, f"once_{event.pk}", tz)
        for event in _listed_events(tournament)
    }
    return {"offsets": offsets, "minimum": floor, "once": once}


def _plan_text(offsets: dict, floor: dict, fixed: int) -> str:
    """Reminders in words: the times per category, the least a team may be sent, one-offs."""
    parts = []
    for kind, title in EDITOR_BLOCKS:
        minutes = offsets.get(kind)
        times = reminders.before(minutes) if minutes else pgettext("reminders", "none before")
        parts.append(f"{title}: {times}")
    least = "; ".join(
        f"{title} {', '.join(reminders.describe(m) for m in floor[kind])}"
        for kind, title in EDITOR_BLOCKS
        if floor.get(kind)
    )
    parts.append(_("least a team may be sent: %(least)s") % {"least": least or _("no minimum")})
    if fixed:
        text = ngettext(
            "%(count)s fixed time for one-off calendar items",
            "%(count)s fixed times for one-off calendar items",
            fixed,
        )
        parts.append(text % {"count": fixed})
    else:
        parts.append(_("no fixed times for one-off calendar items"))
    return "; ".join(parts)


def reminder_reset_text(saved, events) -> dict:
    """What "Back to the suggested reminders" drops and what it puts in their place."""
    defaults = reminder_defaults()
    offsets = {kind: _befores(rule.reminders) for kind, rule in saved.items()}
    floor = {kind: _befores(rule.minimum) for kind, rule in saved.items()}
    fixed = sum(len(_fixed(rule.reminders)) for rule in events.values())
    return {
        "replaces": (
            _("nothing is saved yet, so only what you have typed on this page and not saved")
            if not saved
            else _(
                "the saved reminders (%(reminders)s), and anything typed on this page and not saved"
            )
            % {"reminders": _plan_text(offsets, floor, fixed)}
        ),
        "by": _("the suggested reminders (%(reminders)s)")
        % {"reminders": _plan_text(defaults["offsets"], defaults["minimum"], 0)},
    }


def _reset_token(tournament, saved, events):
    return reminders.edit_token(tournament, [*saved.values(), *events.values()])


def reminder_context(tournament, conf=None) -> dict:
    """What the Reminders panel shows (P-S13b'): the event categories (Match first), the
    ``mode="where"`` tree of the levels, and whether anything is saved yet. Before anything is
    saved the panel shows the suggested reminders."""
    from core.forms.audience import AudienceField
    from core.notifications import reminders_describe

    saved = _tournament_rules(tournament)
    events = _event_rules(tournament)
    field = AudienceField(mode="where", required=False)
    field.bind(tournament)
    labels = reminders_describe.category_labels(tournament)
    ordered = [reminders.MATCH, *(k for k in labels if k != reminders.MATCH)]
    return {
        "reminder_categories": [(k, labels[k]) for k in ordered if k in labels],
        "reminder_tree": field.widget.render("level", [], {"id": "rem-level"}),
        "reminders_unset": not saved,
        "reminder_reset": reminder_reset_text(saved, events),
        "reminder_reset_token": _reset_token(tournament, saved, events),
        "reminder_units": reminders.unit_choices(),
    }
