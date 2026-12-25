"""What a reminder or change notice says.

One place writes it, for the planner that queues the mail and for the outbox, which writes it again
when the schedule, the settings or the person's roles changed while the mail waited. A message is a
list of *parts*, one per thing it tells: ``{"type": "reminder" | "change", "scope": [kind, id],
"line": plain text}``; a part about changed values also has ``change``, which the HTML e-mail shows
with the old value struck through.
"""

from zoneinfo import ZoneInfo

from django.template.defaultfilters import pluralize
from django.urls import reverse
from django.utils.dateparse import parse_datetime

from core.models import NotifiedItemState, OutboundEmail, tournament_tz
from core.notifications.audience import Audience, FollowerPrefs
from core.notifications.items import Item, display_opponent

Kind = OutboundEmail.Kind

FOLLOWER_WHY = "you follow a team"


def fmt_when(value, tz: ZoneInfo) -> str:
    """ "Sat 14 Mar 14:20 CET" in the tournament's zone; ``value`` is a datetime or ISO string."""
    if isinstance(value, str):
        value = parse_datetime(value)
    if value is None:
        return "no time yet"
    return value.astimezone(tz).strftime("%a %-d %b %H:%M %Z")


NONE_YET = "none yet"
CHANGED_SINCE = "Changed since your last notice"


def _change_rows(item_key: str, old: dict, new: dict, tz: ZoneInfo) -> list[dict]:
    """``[{"label", "old", "new"}]``: the changed facts of an item, as the person reads them."""
    rows = []

    def row(label, before, after):
        rows.append({"label": label, "old": before or NONE_YET, "new": after or NONE_YET})

    if new.get("name") != old.get("name"):
        row("Name", old.get("name"), new.get("name"))
    if new.get("start") != old.get("start"):
        row("Time", fmt_when(old.get("start"), tz), fmt_when(new.get("start"), tz))
    if "end" in old and new.get("end") != old.get("end") and new.get("end"):
        row("Ends", old.get("end") and fmt_when(old["end"], tz), fmt_when(new["end"], tz))
    if new.get("field") != old.get("field"):
        word = "Location" if item_key.startswith("event:") else "Field"
        row(word, old.get("field"), new.get("field"))
    if "opponent" in new and new.get("opponent") != old.get("opponent"):
        before = old.get("opponent")
        row(
            "Opponent",
            before and display_opponent(before, bool(old.get("opponent_known"))),
            display_opponent(new["opponent"], bool(new.get("opponent_known"))),
        )
    for key, label in (("home", "Home"), ("away", "Away")):
        if new.get(key) != old.get(key):
            row(label, old.get(key), new.get(key))
    if new.get("role") != old.get("role"):
        row("Your role", old.get("role"), new.get("role"))
    if new.get("round") != old.get("round"):
        row("Round", old.get("round"), new.get("round"))
    # A run given to another team of the same person; a team's new name alone is no news to it.
    if "team" in old and "team" in new and new.get("_scope") != old.get("_scope"):
        row("Team", old["team"], new["team"])
    return rows


def _is_cancelled(fp: dict) -> bool:
    return fp.get("status") == "cancelled"


def has_news(state: NotifiedItemState, tz: ZoneInfo) -> bool:
    """Whether the item differs from what the person knows in something a notice can say.
    The rest of a fingerprint (a run that started, the seat an event reaches them through)
    is no change to them."""
    old, new = state.notified_fp, state.current_fp
    if old is None or new is None:
        return True
    return old != new and (
        _is_cancelled(old) != _is_cancelled(new) or bool(_change_rows(state.item_key, old, new, tz))
    )


def _place(fp: dict) -> str:
    return f", {fp['field']}" if fp.get("field") else ""


def _describe(state: NotifiedItemState, tz: ZoneInfo) -> tuple[str, dict | None]:
    """``(line, change)`` for one pending item. ``line`` is the plain text. ``change`` is set
    when values changed: ``{"item": "Opening ceremony, Fri 9 Apr 09:00", "rows": [{"label",
    "old", "new"}]}``, which the HTML e-mail shows with the old value struck through and the
    new one in bold. A new, cancelled, reinstated or removed item is one sentence and has no
    ``change``."""
    old, new, title = state.notified_fp, state.current_fp, state.title
    if new is None:
        return f"No longer on your schedule: {title} (was {fmt_when(old.get('start'), tz)}).", None
    when = fmt_when(new.get("start"), tz)
    place = _place(new)
    if old is None:
        return f"New: {title}, {when}{place}.", None
    if _is_cancelled(new) and not _is_cancelled(old):
        return f"Cancelled: {title} ({fmt_when(old.get('start'), tz)}).", None
    if _is_cancelled(old) and not _is_cancelled(new):
        return f"Back on: {title}, {when}{place}.", None
    rows = _change_rows(state.item_key, old, new, tz)
    item = f"{title}, {when}"
    lines = [item] + [f"{r['label']}: {r['old']} → {r['new']}" for r in rows]
    return "\n".join(lines), {"item": item, "rows": rows}


def reminder_part(item: Item, tz: ZoneInfo) -> dict:
    return {
        "type": Kind.REMINDER,
        "scope": list(item.scope),
        "line": f"{item.title}, {fmt_when(item.start, tz)}{_place(item.fp)}.",
    }


def change_part(state: NotifiedItemState, tz: ZoneInfo, *, in_reminder=False) -> dict:
    """The change of one pending item. ``in_reminder``: it goes out with the item's reminder, so
    it says that it is news."""
    line, change = _describe(state, tz)
    if in_reminder:
        line = f"{CHANGED_SINCE}: {line}"
        change = change and {**change, "lead": CHANGED_SINCE}
    part = {
        "type": Kind.CHANGE,
        "scope": (state.current_fp or state.notified_fp or {}).get("_scope"),
        "line": line,
    }
    return {**part, "change": change} if change else part


def schedule_path(tournament, team) -> str:
    return reverse(
        "tournament:team_schedule",
        kwargs={"slug": tournament.slug, "abbrev": team.league.abbrev, "team_pk": team.pk},
    )


def fill(mail: OutboundEmail, recipient: Audience, parts: list[dict], teams, item=None) -> None:
    """Make the unsent ``mail`` tell ``recipient`` ``parts``: its types, subject, heading, links
    and the reason they get it. ``teams`` (``{pk: Team}``) has the teams the parts are about;
    ``item`` is what the mail reminds of. A follower's mail has a stop link per followed team
    and nothing about other roles."""
    tournament, tz = mail.tournament, tournament_tz(mail.tournament)
    mail.types = [k for k in (Kind.REMINDER, Kind.CHANGE) if any(p["type"] == k for p in parts)]
    mail.kind = mail.types[0]
    payload = {**mail.payload, "parts": parts}
    if mail.kind == Kind.CHANGE:
        payload["heading"] = "Your schedule changed"
        subject = f"Schedule change{pluralize(len(parts))} for {tournament.name}"
        mail.subject = subject[:255]
    elif item is not None:
        when = fmt_when(item.start, tz)
        payload["heading"] = f"Coming up at {when}"
        mail.subject = f"Reminder: {item.title} at {when}"[:255]
    if item is not None:
        payload["item_fp"] = item.fp
    team_ids = sorted({p["scope"][1] for p in parts if p["scope"] and p["scope"][0] == "team"})
    if team_ids and team_ids[0] in teams:
        payload["link_path"] = schedule_path(tournament, teams[team_ids[0]])
    if isinstance(recipient.optin, FollowerPrefs):
        stops = [
            {"team": teams[pk].name, "path": f"/notify/follow/{recipient.follow_tokens[pk]}/"}
            for pk in team_ids
            if pk in recipient.follow_tokens and pk in teams
        ]
        payload |= {
            "follow_stops": stops,
            "manage_path": stops[0]["path"] if stops else "",
            "recipient_sports": {},
            "why": FOLLOWER_WHY,
        }
        mail.for_referee = False
    else:
        payload.pop("follow_stops", None)
        payload["manage_path"] = recipient.manage_path
        if payload.get("why") == FOLLOWER_WHY:
            payload["why"] = "your address is opted in to schedule emails"
    mail.payload = payload
