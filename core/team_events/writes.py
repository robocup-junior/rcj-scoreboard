"""Team events: every write (save, batch save, cancel, discard, delete, publish).

Nothing here knows about views. Writers take the tournament row lock first (``lock_tournament``,
as ``change_schedule`` and auto-place do), so an event save and a schedule write never
interleave, and re-read ``is_archived`` on the locked row. A write that finds warnings (an
overlap with a game, a Rescue run or another event) raises ``TeamEventNeedsConfirmation``
unless ``confirm`` is set; a confirmed write is logged on the event.
"""

from __future__ import annotations

import datetime
import uuid
import zoneinfo
from collections import defaultdict
from collections.abc import Iterable
from contextlib import nullcontext
from dataclasses import replace

from auditlog.models import LogEntry
from django.db import transaction
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.functional import lazy
from django.utils.text import format_lazy
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, override, pgettext

from core import audience as audience_module
from core import audience_readers
from core.activity.audit import log_change
from core.archive import lock_tournament
from core.calendar.hours import day_time, move_text
from core.i18n.sentences import joined
from core.models import Field, Team, Tournament
from core.team_events.categories import default_scheduling
from core.team_events.models import INFO, VENUE_KINDS, TeamEvent
from core.team_events.overlaps import _clash, overlap_warnings, summarise
from core.team_events.service import (
    AVOID_BAND,
    MANY_TABLES,
    OUTSIDE_DATES,
    TRY_BAND,
    EventWarning,
    Probe,
    TeamEventError,
    TeamEventNeedsConfirmation,
    _team_rows,
    labelled_events,
    scope_league_ids,
    scope_league_ids_of_data,
    scope_team_ids,
)

#: Minutes a team needs between two of its items unless the schedule template says otherwise
#: (``ScheduleTemplate.transition_minutes``, P-S16a).
DEFAULT_TRANSITION_MINUTES = 15


# --- The audience in a to-be-saved item ------------------------------------------------


def with_audience(tournament, data: dict) -> dict:
    """``data`` with the scope columns written from its ``audience`` (rows for ``disciplines``,
    ``leagues``, ``teams``, ``staff_referees`` and ``staff_users``) and the shared directory
    under ``_directory``. Data without an audience (an API call, a test) is returned as it is
    and its audience is mirrored from its columns when it is written. Idempotent."""
    a = data.get("audience")
    if a is None or "_directory" in data:
        return data
    from core.models import User
    from soccer.models import Referee

    d = audience_module.Directory(tournament)
    cols = audience_readers.scope_columns(a, d)
    out = dict(data)
    out["_directory"] = d
    out["disciplines"] = cols["disciplines"]
    out["leagues"] = [d.leagues[i] for i in cols["league_ids"]]
    out["teams"] = (
        list(Team.objects.filter(pk__in=cols["team_ids"]).select_related("league"))
        if cols["team_ids"]
        else []
    )
    out["staff_referees"] = (
        list(
            Referee.objects.filter(
                pk__in=cols["referee_ids"], tournament=tournament
            ).select_related("person")
        )
        if cols["referee_ids"]
        else []
    )
    out["staff_users"] = (
        list(User.objects.filter(pk__in=cols["user_ids"])) if cols["user_ids"] else []
    )
    return out


def _directory_of(tournament, data):
    d = data.get("_directory")
    if d is None:
        d = data["_directory"] = audience_module.Directory(tournament)
    return d


# --- Validation ------------------------------------------------------------------------

_LINKS = ("leagues", "teams", "staff_referees", "staff_users", "fields")


def _check(tournament, data, *, event=None) -> list[str]:
    """Hard rules, checked under the lock against the rows as they are now."""
    errors = []
    starts, ends = data["starts_at"], data["ends_at"]
    if starts is None or ends is None or timezone.is_naive(starts) or timezone.is_naive(ends):
        errors.append(_("Enter a start and an end time."))
    elif ends <= starts:
        errors.append(_("The calendar item must end after it starts."))
    pitches = list(data.get("fields", ()))
    if any(p.tournament_id != tournament.pk for p in pitches):
        errors.append(_("Choose a location of this tournament."))
    for name, outside in (
        ("leagues", _("A league outside this tournament cannot be added.")),
        ("teams", _("A team outside this tournament cannot be added.")),
    ):
        for row in data.get(name, ()):
            owner = row.tournament_id if name == "leagues" else row.league.tournament_id
            if owner != tournament.pk:
                errors.append(outside)
                break
    for row in data.get("staff_referees", ()):
        if row.tournament_id != tournament.pk:
            errors.append(_("A referee outside this tournament cannot be added."))
            break
    kind = data.get("kind", getattr(event, "kind", TeamEvent.Kind.OTHER))
    if kind in ("blocked", "lunch", "soft") and data.get("teams"):
        errors.append(
            _(
                "An Avoid or Try to avoid calendar item applies to the whole tournament, to "
                "Soccer, Rescue or OnStage, or to a league, not to single teams."
            )
        )
    for name in data.get("disciplines", ()):
        if name not in TeamEvent.Discipline.values:
            errors.append(_("Unknown choice of Soccer, Rescue or OnStage."))
            break
    if kind == TeamEvent.Kind.LUNCH and starts is not None and not timezone.is_naive(starts):
        errors += _lunch_clash(tournament, data, event)
    return errors


def _lunch_clash(tournament, data, event) -> list[str]:
    """Two lunch windows on one day clash when both cover every league or share a league."""
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    day = data["starts_at"].astimezone(tz).date()
    leagues = list(tournament.leagues.all())
    if data.get("audience") is not None:
        found = audience_readers.league_ids_in(data["audience"], leagues, teams_only=True)
        wanted_all = found is None
        chosen = set(found or ())
    else:
        chosen = {lg.pk for lg in data.get("leagues", ())}
        chosen |= {lg.pk for lg in leagues if lg.league_type in set(data.get("disciplines", ()))}
        wanted_all = not (chosen or data.get("disciplines") or data.get("teams"))
    others = TeamEvent.objects.filter(
        tournament=tournament, kind=TeamEvent.Kind.LUNCH, status=TeamEvent.Status.SCHEDULED
    ).prefetch_related("leagues")
    if event is not None:
        others = others.exclude(pk=event.pk)
    for other in others:
        if other.starts_at.astimezone(tz).date() != day:
            continue
        theirs = scope_league_ids(other, leagues)
        shared = chosen & (theirs or set())
        if (wanted_all and theirs is None) or shared:
            if not shared:
                return [_("There is already a lunch window on this day for all leagues.")]
            names = ", ".join(sorted(lg.abbrev for lg in leagues if lg.pk in shared))
            return [
                _("There is already a lunch window on this day for %(leagues)s.")
                % {"leagues": names}
            ]
    return []


def _short_date(day: datetime.date) -> str:
    return date_format(day, pgettext("date format", "j M"))


#: Like the warnings' texts: in the language it is read in.
_short_date_lazy = lazy(_short_date, str)


def date_warnings(tournament, starts_at, ends_at) -> list[EventWarning]:
    """Setup days exist, so a day outside the tournament's dates is a warning, not an error."""
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    first, last = starts_at.astimezone(tz).date(), ends_at.astimezone(tz).date()
    if first < tournament.start_date or last > tournament.end_date:
        return [
            EventWarning(
                OUTSIDE_DATES,
                format_lazy(
                    gettext_lazy("This is outside the tournament's dates ({first} to {last})."),
                    first=_short_date_lazy(tournament.start_date),
                    last=_short_date_lazy(tournament.end_date),
                ),
            )
        ]
    return []


def table_warnings(data) -> list[EventWarning]:
    """Several locations: an item rarely uses more than one, so say so (asks for the confirmation)."""
    count = len(list(data.get("fields", ())))
    if count > 1:
        return [
            EventWarning(
                MANY_TABLES,
                format_lazy(
                    gettext_lazy(
                        "Calendar items rarely use more than one location: this one holds {count}."
                    ),
                    count=count,
                ),
            )
        ]
    return []


def _probe(tournament, data, *, key=None, exclude_pk=None, team_rows=None) -> Probe:
    """``team_rows``: the tournament's ``_team_rows``, when the caller has read them."""
    ids = set()
    referees, users = (), ()
    counts = data.get("kind") not in VENUE_KINDS and data.get("scheduling") != "info"
    a = data.get("audience")
    if a is not None:
        if counts:
            d = _directory_of(tournament, data)
            rows = _team_rows([tournament.pk]) if team_rows is None else team_rows
            ids = audience_readers.team_ids_in(a, rows, tournament.pk)
            referees = audience_readers.referee_ids(a, d, tournament)
            users = audience_readers.user_ids(a, d, tournament)
    else:
        if counts:
            ids = scope_team_ids(
                _team_rows([tournament.pk]) if team_rows is None else team_rows,
                disciplines=data.get("disciplines", ()),
                league_ids=[league.pk for league in data.get("leagues", ())],
                team_ids=[team.pk for team in data.get("teams", ())],
            )
        referees = [r.pk for r in data.get("staff_referees", ())]
        users = [u.pk for u in data.get("staff_users", ())]
    pitches = list(data.get("fields", ()))
    return Probe(
        key=key,
        starts_at=data["starts_at"],
        ends_at=data["ends_at"],
        team_ids=frozenset(ids),
        field_ids=frozenset(p.pk for p in pitches),
        exclude_pk=exclude_pk,
        staff_referee_ids=frozenset(referees),
        staff_user_ids=frozenset(users),
    )


_PLAIN = (
    "name",
    "kind",
    "categories",
    "starts_at",
    "ends_at",
    "staff",
    "public",
    "status",
    "series",
    "scheduling",
    "grid_after",
    "custom_start",
)


def _language_of_warnings(confirm: bool):
    """Confirmed warnings are only logged, in English; others are shown to whoever saves."""
    return override("en") if confirm else nullcontext()


def _confirmation_note(warnings) -> str:
    """For the Activity log, which is kept in English."""
    with override("en"):
        return "; ".join(summarise(warnings, 5))


# --- Writers ---------------------------------------------------------------------------


def save_team_event(
    tournament: Tournament,
    data: dict,
    *,
    event: TeamEvent | None = None,
    confirm: bool = False,
) -> TeamEvent:
    """Create (``event=None``) or update one event.

    ``data`` holds the plain fields (``name`` ... ``custom_start``), ``disciplines`` (a list of
    ``TeamEvent.Discipline`` values) and the four link lists. The scope is the disciplines,
    leagues and teams together; none of them is the whole competition. Raises ``TournamentArchived``, ``TeamEventError`` or ``TeamEventNeedsConfirmation``;
    nothing is written then.
    """
    with transaction.atomic():
        lock_tournament(tournament.pk)
        data = with_audience(tournament, {**data})
        if event is not None:
            event = TeamEvent.objects.get(pk=event.pk, tournament=tournament)
        if errors := _check(tournament, data, event=event):
            raise TeamEventError(errors)
        warnings = []
        with _language_of_warnings(confirm):
            if data.get("status", getattr(event, "status", None)) != TeamEvent.Status.CANCELLED:
                probe = _probe(tournament, data, key="one", exclude_pk=event.pk if event else None)
                warnings = overlap_warnings(tournament, [probe])["one"]
                warnings += date_warnings(tournament, data["starts_at"], data["ends_at"])
            warnings += table_warnings(data)
        if warnings and not confirm:
            raise TeamEventNeedsConfirmation(warnings)
        return _write_event(tournament, data, event, warnings)


def _write_event(tournament, data, event, warnings) -> TeamEvent:
    """Write one event (under the lock, checked) and log a confirmed warning on it."""
    creating = event is None
    if creating:
        event = TeamEvent(tournament=tournament)
    for name in _PLAIN:
        if name in data:
            setattr(event, name, data[name])
    if "disciplines" in data:
        event.disciplines = ",".join(data["disciplines"])
    event.scheduling_chosen = "scheduling" in data
    event.public_chosen = "public" in data
    if data.get("audience") is not None:
        event.audience = data["audience"]
    event.full_clean(exclude=["series", "external_ref"])
    event.save()
    _set_links(event, data, creating=creating)
    if data.get("audience") is None:
        _mirror_audience(event)
    if warnings:
        log_change(
            event,
            action=LogEntry.Action.UPDATE,
            changes={"confirmed_overlap": ["", _confirmation_note(warnings)]},
        )
    return event


def transition_of(tournament) -> datetime.timedelta:
    """The clear time a team needs between two of its items (``transition_minutes`` of the
    schedule template once P-S16a is in; 15 minutes until then)."""
    template = getattr(tournament, "schedule_template", None)
    minutes = getattr(template, "transition_minutes", None)
    if minutes is None:  # 0 is a real answer: no gap between a team's items
        minutes = DEFAULT_TRANSITION_MINUTES
    return datetime.timedelta(minutes=minutes)


def band_warnings(
    tournament, items: list[dict], league_ids_of, *, without=frozenset()
) -> dict[object, list[EventWarning]]:
    """``{key: warnings}``: an item inside an Avoid period (red) or a Try to avoid period (amber)
    that applies to a league of the item. ``items`` carry ``key``, ``starts_at``, ``ends_at``;
    ``league_ids_of(item)`` the leagues it is for. ``without``: pks of periods that do not count."""
    from core.team_events.models import AVOID, TRY_TO_AVOID

    bands = [
        (AVOID_BAND, gettext_lazy("Inside the Avoid period {name}"), e, lg)
        for e, lg in labelled_events(tournament, AVOID, without=without)
    ] + [
        (TRY_BAND, gettext_lazy("Inside the Try to avoid period {name}"), e, lg)
        for e, lg in labelled_events(tournament, TRY_TO_AVOID, without=without)
    ]
    found: dict[object, list[EventWarning]] = {item["key"]: [] for item in items}
    for item in items:
        mine = league_ids_of(item)
        for kind, sentence, band, league_id in bands:
            if league_id is not None and league_id not in mine:
                continue
            if _clash(item["starts_at"], item["ends_at"], band.starts_at, band.ends_at):
                text = format_lazy(sentence, name=band.name)
                if EventWarning(kind, text) not in found[item["key"]]:
                    found[item["key"]].append(EventWarning(kind, text))
    return found


def probe_items(tournament, form_data: dict, items: list[dict], exclude_pk=None):
    """The warnings of a batch of proposed items, per item index: the overlap check (games, runs,
    events, tables, people) with the transition time, plus the Avoid and Try to avoid periods.

    ``form_data`` is the shared form (name, kind, scope lists ...); an item is
    ``{"start", "end", "tables": [Field], "team": Team | None}``."""
    form_data = with_audience(tournament, form_data)
    return _probe_batch(tournament, [(form_data, item) for item in items], exclude_pk=exclude_pk)


def probe_events(tournament, planned: list[tuple[dict, dict]], *, without=frozenset()):
    """``probe_items`` for calendar items that each have a form of their own (``(form_data, item)``
    pairs), as if all of them were on the calendar and the events in ``without`` were not: each
    index gets the warnings that its item has once the batch is saved, and nothing is written."""
    keys = [data.get("categories", [data["kind"]])[0] for data, _ in planned]
    info = {key for key in set(keys) if default_scheduling(tournament, key) == INFO}
    return _probe_batch(
        tournament,
        planned,
        without=without,
        own=[
            {"name": data["name"], "blocks": key not in info}
            for (data, _), key in zip(planned, keys, strict=True)
        ],
    )


def _probe_batch(tournament, planned, *, exclude_pk=None, without=frozenset(), own=None):
    """The one check of ``probe_items`` and ``probe_events``. ``own``: per item, what its
    ``Probe`` tells the others of the batch."""
    transition = transition_of(tournament)
    team_rows, leagues = _team_rows([tournament.pk]), list(tournament.leagues.all())
    probes, band_items, scopes = [], [], {}
    for i, (form_data, item) in enumerate(planned):
        # In UTC, as the saved items: Python compares two times of one zone by the clock on the wall.
        start, end = item["start"].astimezone(datetime.UTC), item["end"].astimezone(datetime.UTC)
        data = {
            **form_data,
            "starts_at": start,
            "ends_at": end,
            "fields": item.get("tables", []),
        }
        if item.get("team") is not None:
            data["teams"] = [item["team"]]
            data["leagues"], data["disciplines"] = [], []
            if data.get("audience") is not None:
                data["audience"] = audience_readers.for_team(
                    data["audience"], item["team"].pk, item["team"].league.league_type
                )
        probe = _probe(tournament, data, key=i, exclude_pk=exclude_pk, team_rows=team_rows)
        probes.append(replace(probe, transition=transition, **(own[i] if own else {})))
        band_items.append({"key": i, "starts_at": start, "ends_at": end})
        scopes[i] = scope_league_ids_of_data(tournament, data, leagues)
    found = overlap_warnings(tournament, probes, compare_probes=True, without=without)
    bands = band_warnings(tournament, band_items, lambda it: scopes[it["key"]], without=without)
    return {i: found[i] + bands[i] for i in found}


def save_team_events(
    tournament: Tournament, form_data: dict, items: list[dict], *, confirm: bool = False
) -> list[TeamEvent]:
    """The one write path of the Add events screen (and of a drag, a series, the Breaks step):
    create one draft event per item under one lock, with one overlap check for the whole batch.

    Raises ``TeamEventNeedsConfirmation`` listing every warning once unless ``confirm``;
    ``TeamEventError`` for a hard error. Nothing is written then ("Cancel writes none").
    Items of one batch share a ``series`` id when there are several."""
    if not items:
        raise TeamEventError([_("There is nothing to add.")])
    with transaction.atomic():
        lock_tournament(tournament.pk)
        form_data = with_audience(tournament, {**form_data})
        datas = []
        for item in items:
            data = {
                **form_data,
                "starts_at": item["start"],
                "ends_at": item["end"],
                "fields": list(item.get("tables", form_data.get("fields", []))),
            }
            if item.get("name"):
                data["name"] = item["name"]
            elif item.get("team") is not None:
                name = form_data.get("name", "Calendar item")  # not translated
                data["name"] = f"{name}: {item['team'].name}"[:120]
            if item.get("team") is not None:
                data["teams"] = [item["team"]]
                data["leagues"], data["disciplines"] = [], []
                if data.get("audience") is not None:
                    data["audience"] = audience_readers.for_team(
                        data["audience"], item["team"].pk, item["team"].league.league_type
                    )
            if errors := _check(tournament, data):
                raise TeamEventError(errors)
            datas.append(data)
        warnings: list[EventWarning] = []
        with _language_of_warnings(confirm):
            flat = probe_items(tournament, form_data, items)
            for i in sorted(flat):
                warnings += [w for w in flat[i] if w not in warnings]
            for data in datas:
                warnings += [w for w in table_warnings(data) if w not in warnings]
                warnings += [
                    w
                    for w in date_warnings(tournament, data["starts_at"], data["ends_at"])
                    if w not in warnings
                ]
        if warnings and not confirm:
            raise TeamEventNeedsConfirmation(warnings)
        series = str(uuid.uuid4()) if len(datas) > 1 else ""
        created = []
        for data in datas:
            if series:
                data["series"] = series
            created.append(_write_event(tournament, data, None, warnings))
        return created


def _mirror_audience(event) -> None:
    """The audience of an event saved with scope fields only (an API call, a test)."""
    from core import audience

    mirrored = audience.from_scope(
        disciplines=event.discipline_list,
        leagues=event.leagues.all(),
        teams=event.teams.select_related("league"),
        referees=event.staff_referees.all(),
        users=event.staff_users.all(),
    )
    if mirrored != event.audience:
        event.audience = mirrored
        event.save(update_fields=["audience"])


_SEATS = {"staff_users": "user", "staff_referees": "referee"}


def _set_links(event, data, *, creating):
    roles = data.get("staff_roles")
    for name in _LINKS:
        if name not in data:
            continue
        manager = getattr(event, name)
        if roles is None or name not in _SEATS:
            manager.set(data[name])
            continue
        # A new seat row is created with its role, so its CREATE entry says it.
        wanted = {obj.pk: obj for obj in data[name]}
        have = set(manager.values_list("pk", flat=True))
        if gone := have - set(wanted):
            manager.remove(*gone)
        by_role = defaultdict(list)
        for pk, obj in wanted.items():
            if pk not in have:
                by_role[roles.get(f"{_SEATS[name]}:{pk}", "")].append(obj)
        for role, objs in by_role.items():
            manager.add(*objs, through_defaults={"role": role})
    if roles is not None:
        _set_roles(event, roles)


def _set_roles(event, roles: dict) -> None:
    """Each linked person's role on the item (``{"user:<id>": role}``; anyone else is a named
    person without a seat, role ""). A changed role is its own audited row update."""
    for name, kind in (("staff_users", "user"), ("staff_referees", "referee")):
        through = getattr(TeamEvent, name).through
        column = "user_id" if kind == "user" else "referee_id"
        for row in through.objects.filter(teamevent=event):
            role = roles.get(f"{kind}:{getattr(row, column)}", "")
            if row.role != role:
                row.role = role
                row.save(update_fields=["role"])


def set_cancelled(tournament, event: TeamEvent, *, cancelled: bool) -> TeamEvent:
    """Cancel an event (teams are told; it stops blocking) or put it back."""
    with transaction.atomic():
        lock_tournament(tournament.pk)
        event = TeamEvent.objects.get(pk=event.pk, tournament=tournament)
        event.status = TeamEvent.Status.CANCELLED if cancelled else TeamEvent.Status.SCHEDULED
        event.save(update_fields=["status", "updated_at"])
        return event


def change_lines(event: TeamEvent, tz) -> list[str]:
    """What differs between the working values and the published snapshot, in words ("moved
    08:15 → 08:30 CET"): the status line of the edit screen and the publish popup."""
    snap = event.without_seats(event.published_snapshot)
    if snap is None:
        return []
    from django.utils.dateparse import parse_datetime

    def local(raw):
        return parse_datetime(raw).astimezone(tz)

    now = event.publish_snapshot()
    lines = []
    if snap.get("name") != now["name"]:
        lines.append(
            _("renamed %(old)s -> %(new)s") % {"old": snap.get("name"), "new": now["name"]}
        )
    if "categories" in snap and snap["categories"] != now["categories"]:
        lines.append(_("category changed"))
    if snap.get("start") != now["start"]:
        lines.append(
            _("moved %(move)s") % {"move": move_text(local(snap["start"]), local(now["start"]))}
        )
    if snap.get("end") != now["end"]:
        lines.append(_("now ends %(time)s") % {"time": f"{local(now['end']):%H:%M %Z}"})
    if snap.get("tables") != now["tables"]:
        lines.append(_("location changed"))
    if snap.get("status") != now["status"]:
        lines.append(
            _("cancelled") if now["status"] == TeamEvent.Status.CANCELLED else _("reinstated")
        )
    if snap.get("public") != now["public"]:
        lines.append(_("now public") if now["public"] else _("no longer public"))
    if (snap.get("audience") is not None and snap.get("audience") != now["audience"]) or (
        snap.get("audience") is None
        and (snap.get("scope") != now["scope"] or snap.get("people") != now["people"])
    ):
        lines.append(_("who it is for changed"))
    return lines


def still_seen_by(event: TeamEvent) -> str:
    """Who still sees the published values: the kinds of people the published audience names."""
    a = (event.published_snapshot or {}).get("audience") or {}
    if a.get("everyone") and not a.get("teams_only"):
        return _("Everyone")
    words = []
    kinds = {sec.get("kind") for sec in a.get("sections", ())} | (
        {"teams"} if a.get("disciplines") or a.get("everyone") else set()
    )
    for kind, word in (
        ("teams", _("Teams")),
        ("referees", _("Referees")),
        ("volunteers", _("Volunteers")),
    ):
        if kind in kinds:
            words.append(word)
    if a.get("people"):
        words.append(_("The people named"))
    return joined(words) or _("People")


def restore_from_snapshot(event: TeamEvent, snapshot: dict) -> None:
    """Write the published values back as the working values (the one write path: lock, audit,
    scope columns). Called by ``publish_state.discard``."""
    from django.utils.dateparse import parse_datetime

    tournament = event.tournament
    audience = snapshot.get("audience") or audience_readers.seen(
        event, audience_module.Directory(tournament)
    )
    table_ids = snapshot.get("tables", ())
    data = {
        "name": snapshot["name"],
        "kind": snapshot.get("kind", event.kind),
        "categories": snapshot.get("categories", event.categories),
        "starts_at": parse_datetime(snapshot["start"]),
        "ends_at": parse_datetime(snapshot["end"]),
        "fields": list(Field.objects.filter(tournament=tournament, pk__in=table_ids)),
        "staff": event.staff,
        "public": snapshot.get("public", event.public),
        "status": snapshot.get("status", event.status),
        "scheduling": event.scheduling,
        "grid_after": event.grid_after,
        "custom_start": event.custom_start,
        "audience": audience,
    }
    # Seats are staff information, never published: discarding keeps who is seated.
    from core.people.audience import with_people

    seats = {
        **{f"user:{r.user_id}": r.role for r in event.teameventuser_set.all() if r.role},
        **{f"referee:{r.referee_id}": r.role for r in event.teameventreferee_set.all() if r.role},
    }
    if seats:
        data["audience"] = with_people(audience, list(seats))
        data["staff_roles"] = seats
    save_team_event(tournament, data, event=event, confirm=True)


def discard_texts(event: TeamEvent, tz) -> tuple[str, str]:
    """``(replaces, by)`` for the discard confirmation: each differing value as it is now and as
    people see it."""
    snap = event.without_seats(event.published_snapshot)
    if snap is None:
        return "", ""
    from django.utils.dateparse import parse_datetime

    now = event.publish_snapshot()
    directory = audience_module.Directory(event.tournament)
    table_names = dict(
        Field.objects.filter(pk__in=set(snap.get("tables", ())) | set(now["tables"])).values_list(
            "pk", "name"
        )
    )

    def when(raw):
        return day_time(parse_datetime(raw).astimezone(tz))

    def tables(ids):
        return ", ".join(table_names.get(i, str(i)) for i in ids) or _("no location")

    def people(audience_json):
        if not audience_json:
            return _("nobody")
        lines = audience_module.resolve(event.tournament, audience_json, directory).lines
        return "; ".join(lines) or _("nobody")

    statuses = {"scheduled": _("scheduled"), "cancelled": _("cancelled")}
    fields = [
        ("name", _("name “%(value)s”"), lambda v: v),
        ("categories", _("category %(value)s"), lambda v: ", ".join(v or ())),
        ("start", _("start %(value)s"), when),
        ("end", _("end %(value)s"), when),
        ("tables", _("location %(value)s"), tables),
        ("status", _("status %(value)s"), lambda v: statuses.get(v, v)),
        ("public", _("public %(value)s"), lambda v: _("yes") if v else _("no")),
    ]
    replaces, by = [], []
    for key, text, fmt in fields:
        if key in snap and snap.get(key) != now[key]:
            replaces.append(text % {"value": fmt(now[key])})
            by.append(text % {"value": fmt(snap.get(key))})
    old = snap.get("audience") or audience_readers.seen(event, directory)
    if seated := event.seat_keys():  # a legacy snapshot's seen audience has today's seats
        from core.people.audience import without_people

        old = without_people(old, seated)
    if old != now["audience"]:
        text = _("who it is for: %(people)s")
        replaces.append(text % {"people": people(now["audience"])})
        by.append(text % {"people": people(old)})
    return "; ".join(replaces), "; ".join(by)


def discard_changes(tournament, event: TeamEvent) -> list[str]:
    """ "Reset to published version": the working values go back to what people see. Returns what was
    different, in words; an event with nothing to discard is left alone."""
    from core.publish import state as publish_state

    with transaction.atomic():
        lock_tournament(tournament.pk)
        event = TeamEvent.objects.get(pk=event.pk, tournament=tournament)
        return publish_state.discard(event)


def delete_team_event(tournament, event: TeamEvent) -> None:
    with transaction.atomic():
        lock_tournament(tournament.pk)
        TeamEvent.objects.get(pk=event.pk, tournament=tournament).delete()


def event_can_publish(event: TeamEvent) -> bool:
    """A cancelled draft has never been visible and has no cancellation to publish."""
    return event.status != TeamEvent.Status.CANCELLED or event.published_at is not None


def location_warning(event: TeamEvent) -> str:
    """What publishing warns about an event that is not a venue event and holds no location
    (PB-01): a warning, never a refusal. ``""`` when there is nothing to warn about."""
    if event.is_venue or event.field_ids:
        return ""
    return _("%(name)s does not have a location set.") % {"name": event.name}


def publish_events(
    tournament, events: Iterable[TeamEvent], action: str = "publish"
) -> list[TeamEvent]:
    """Publish, republish or unpublish events (``core.publish.state``): refuses the whole batch
    if one is a cancelled draft. An event without a location is published too; the publish
    pop-up warns about it first (``location_warning``)."""
    from core.publish import state as publish_state

    with transaction.atomic():
        lock_tournament(tournament.pk)
        pks = [e.pk for e in events]
        rows = list(
            TeamEvent.objects.filter(pk__in=pks, tournament=tournament)
            .prefetch_related("leagues", "teams", "staff_referees", "staff_users", "fields")
            .order_by("pk")
        )
        errors = []
        if action != publish_state.UNPUBLISH:
            for row in rows:
                if not event_can_publish(row):
                    errors.append(
                        _("%(name)s: a cancelled draft cannot be published.") % {"name": row.name}
                    )
        if errors:
            raise TeamEventError(errors)
        changed = publish_state.set_published(rows, action)
        if action != publish_state.UNPUBLISH and changed:
            # The first publish in a tournament sends the contacts' welcome mail (Q6a).
            from core.notifications.optin import after_publish

            after_publish(tournament)
        return changed


def publish_notice(tournament, events) -> dict | None:
    """What publishing tells people, or ``None`` (notifications off, or not installed)."""
    try:
        from core.team_events.notify import affected_recipients
    except ImportError:  # the notification system (#184) is not part of this build
        return None
    return affected_recipients(tournament, events)
