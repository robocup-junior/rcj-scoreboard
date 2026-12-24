"""The words of the schedule mails, in the active language (the reader's, see ``speaking``).

What a person was last told is compared by its facts (``NotifiedItemState``), which stay the same
in every language; only what they read is translated here.
"""

import datetime
from zoneinfo import ZoneInfo

from django.utils import translation
from django.utils.dateparse import parse_datetime
from django.utils.formats import date_format
from django.utils.translation import gettext, gettext_noop, ngettext, pgettext

from core.notifications.items import display_opponent

#: The categories an event can have without an organizer naming one. Their own names stay as typed.
KINDS = frozenset(
    {
        gettext_noop("Interview"),
        gettext_noop("Technical challenge"),
        gettext_noop("Presentation"),
        gettext_noop("Recap"),
        gettext_noop("Award ceremony"),
        gettext_noop("Ceremony"),
        gettext_noop("Briefing"),
        gettext_noop("Other"),
    }
)


def speaking(payload: dict):
    """The language a queued notification is written in. Rows from before mails had one are in
    English."""
    return translation.override((payload or {}).get("language") or "en")


def fmt_when(value, tz: ZoneInfo) -> str:
    """ "Sat 14 Mar 14:20 CET" in the tournament's zone; ``value`` is a datetime or ISO string."""
    if isinstance(value, str):
        value = parse_datetime(value)
    if value is None:
        return gettext("no time yet")
    return date_format(value.astimezone(tz), pgettext("date format", "D j M H:i T"))


def staff_when(value, tz: ZoneInfo) -> str:
    """``fmt_when`` for the organizers' pages, which are in English."""
    with translation.override("en"):
        return fmt_when(value, tz)


def reminder(item, tz: ZoneInfo) -> tuple[str, str]:
    """``(subject, line)``."""
    values = {"item": item.title, "when": fmt_when(item.start, tz)}
    subject = gettext("Reminder: %(item)s at %(when)s") % values
    return subject, f"{item.title}, {values['when']}{_place(item.fp)}."


def reminder_by_kind(item, now) -> tuple[str, str]:
    """``(subject, line)`` of an event: "Interview in 15 minutes, Room B"."""
    minutes = max(int((item.start - now).total_seconds() // 60), 0)
    kind = item.extra["kind_label"]
    text = ngettext("%(kind)s in %(minutes)s minute", "%(kind)s in %(minutes)s minutes", minutes)
    text %= {"kind": gettext(kind) if kind in KINDS else kind, "minutes": minutes}
    text += _place(item.fp)
    return gettext("Reminder: %(what)s") % {"what": text}, f"{text}."


def coming_up(start: datetime.datetime, tz: ZoneInfo) -> str:
    return gettext("Coming up at %(when)s") % {"when": fmt_when(start, tz)}


def change_notice(count: int, tournament) -> tuple[str, str]:
    """``(subject, heading)``."""
    subject = ngettext(
        "Schedule change for %(tournament)s", "Schedule changes for %(tournament)s", count
    )
    return subject % {"tournament": tournament.name}, gettext("Your schedule changed")


def in_a_reminder(line: str, change: dict | None) -> tuple[str, dict | None]:
    """A change told together with a reminder of the same item."""
    lead = gettext("Changed since your last notice")
    return f"{lead}: {line}", change and {**change, "lead": lead}


def why(follower: bool) -> str:
    if follower:
        return gettext("you follow a team")
    return gettext("an organizer added your address to the schedule emails")


def describe_change(state, tz: ZoneInfo) -> tuple[str, dict | None]:
    """``(line, change)`` for one pending item. ``line`` is the plain text. ``change`` is set
    when values changed: ``{"item": "Opening ceremony, Fri 9 Apr 09:00", "rows": [{"label",
    "old", "new"}]}``, which the HTML e-mail shows with the old value struck through and the
    new one in bold. A new, cancelled or removed item is one sentence and has no ``change``."""
    old, new, title = state.notified_fp, state.current_fp, state.title
    before = {"item": title, "when": fmt_when(old.get("start"), tz)} if old else {}
    if new is None:
        return gettext("No longer on your schedule: %(item)s (was %(when)s).") % before, None
    when = fmt_when(new.get("start"), tz)
    if old is None:
        return gettext("New: %(item)s.") % {"item": f"{title}, {when}{_place(new)}"}, None
    if new.get("status") == "cancelled" and old.get("status") != "cancelled":
        return gettext("Cancelled: %(item)s (%(when)s).") % before, None
    rows = []

    def row(label, was, now):
        none = gettext("none yet")
        rows.append({"label": label, "old": was or none, "new": now or none})

    if new.get("start") != old.get("start"):
        row(gettext("Time"), before["when"], when)
    if "end" in old and new.get("end") != old.get("end") and new.get("end"):
        row(gettext("Ends"), old.get("end") and fmt_when(old["end"], tz), fmt_when(new["end"], tz))
    if new.get("field") != old.get("field"):
        event = state.item_key.startswith("event:")
        row(gettext("Location") if event else gettext("Field"), old.get("field"), new.get("field"))
    if "opponent" in new and new.get("opponent") != old.get("opponent"):
        row(gettext("Opponent"), _opponent(old), _opponent(new))
    if new.get("role") != old.get("role"):
        row(gettext("Your role"), _referee_role(old), _referee_role(new))
    if new.get("round") != old.get("round"):
        row(gettext("Round"), old.get("round"), new.get("round"))
    item = f"{title}, {when}"
    if not rows:
        return gettext("%(item)s: details changed.") % {"item": item}, None
    lines = [item] + [f"{r['label']}: {r['old']} → {r['new']}" for r in rows]
    return "\n".join(lines), {"item": item, "rows": rows}


def _place(fp: dict) -> str:
    return f", {fp['field']}" if fp.get("field") else ""


def _opponent(fp: dict) -> str:
    name = fp.get("opponent")
    return name and display_opponent(name, bool(fp.get("opponent_known")))


def _referee_role(fp: dict) -> str:
    role = fp.get("role")
    return {
        "main": pgettext("referee role", "main"),
        "assistant": pgettext("referee role", "assistant"),
        "reserve": pgettext("referee role", "reserve"),
    }.get(role, role)


def confirm_follow(team, tournament) -> dict[str, str | list[str]]:
    """The mail that asks whether an address really wants to follow ``team``."""
    names = {"team": team.name, "tournament": tournament.name}
    return {
        "subject": gettext("Confirm: follow %(team)s") % names,
        "heading": gettext("Follow %(team)s?") % names,
        "lines": [
            gettext("Someone asked to follow %(team)s at %(tournament)s by email.") % names,
            gettext(
                "If that was you, confirm below and you will get reminders and change notices "
                "about the team's schedule. If not, ignore this message."
            ),
        ],
        "link_label": gettext("Confirm following"),
        "why": gettext("this address was entered on the team's public schedule page"),
    }
