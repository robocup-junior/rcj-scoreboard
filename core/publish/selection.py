"""Publishing a selection of matches and calendar items together: who may publish which of them,
and the one write behind the calendar's publish pop-up and its page without JavaScript."""

from __future__ import annotations

from dataclasses import dataclass

from django.db import transaction

from core.calendar import feed as calendar_feed
from core.concurrency import check_tokens
from core.ids import parse_pks
from core.publish import notice as publish_notice
from core.publish import state as publish_state
from core.team_events.service import (
    TeamEventError,
    can_edit_event,
    editable_leagues,
    event_league_ids,
    is_host,
)
from core.team_events.writes import event_can_publish, publish_events


def parse_items(keys) -> tuple[list[int], list[int]]:
    """``(match ids, event ids)`` of item keys (``"match:1"``, ``"event:2"``), each id once."""
    ids = {"match": [], "event": []}
    for key in keys:
        kind, _, ident = key.strip().partition(":")
        if kind in ids:
            ids[kind] += parse_pks([ident])
    return tuple(list(dict.fromkeys(found)) for found in ids.values())


def may_publish(staff, event, editable) -> bool:
    """Whether the caller may publish and unpublish ``event``: a host any event, anyone else one
    they may edit that touches a league they schedule (``editable``, their leagues). Editing
    reaches further: across leagues, with a confirmation."""
    return can_edit_event(staff, event, editable=editable) and (
        is_host(staff) or bool(event_league_ids(event) & {league.pk for league in editable})
    )


def publishable(staff, tournament, match_ids, event_ids=None) -> tuple[list, list]:
    """``(matches, events)``: those of the ids the caller may publish or unpublish, whatever
    their state. ``event_ids=None``: every calendar item."""
    matches = calendar_feed.mover("match").publish_rows(staff, tournament, match_ids)
    events = tournament.team_events.for_schedule()
    if event_ids is not None:
        events = events.filter(pk__in=event_ids)
    mine = editable_leagues(staff, tournament)
    return matches, [event for event in events if may_publish(staff, event, mine)]


def unpublished(events) -> list:
    """The events Publish would change: drafts and events changed since, without cancelled
    drafts."""
    return [
        event
        for event in events
        if event_can_publish(event) and event.publish_state != publish_state.PUBLISHED
    ]


@dataclass(frozen=True)
class Published:
    """What ``publish_selection`` changed: how many matches, the events, and why matches were
    skipped (``"SF1: cancelled"``)."""

    matches: int
    events: list
    skipped: list[str]


def publish_selection(
    tournament, matches, events, verb, *, tokens, notice=publish_notice.BATCH, actor
) -> Published:
    """Publish, republish or unpublish (``verb``) the rows of :func:`publishable`, all or none,
    then tell people as ``notice`` says. ``tokens``: each row's token as the caller saw it, by
    item key. Raises ``Stale`` for an old token, ``TeamEventError`` when an event cannot be
    published and ``TournamentArchived``."""
    check_tokens(
        (row, tokens.get(f"{kind}:{row.pk}"))
        for kind, rows in (("match", matches), ("event", events))
        for row in rows
    )
    publishes = verb != publish_state.UNPUBLISH
    if publishes and not all(event_can_publish(event) for event in events):
        raise TeamEventError(["A cancelled draft cannot be published. Nothing was published."])
    changed, skipped, changed_ids, done = 0, [], [], []
    with transaction.atomic():
        if matches:
            changed, skipped, changed_ids = calendar_feed.mover("match").publish(
                tournament, matches, verb, actor
            )
        if events:
            done = publish_events(tournament, events, verb)
    if publishes and (changed or done):
        publish_notice.apply(tournament, notice, changed_ids, event_pks=[e.pk for e in done])
    return Published(changed, done, skipped)
