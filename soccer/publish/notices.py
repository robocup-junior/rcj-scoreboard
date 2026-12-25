"""The published matches as the items notifications track (``core.notifications.items``): one per
team of a match, and one per referee assigned to it."""

from core.notifications import reminders
from core.notifications.items import Item, display_opponent
from soccer.models import Match, Referee
from soccer.publish.snapshot import published_view
from soccer.schedule.timing import effective_match_duration


def _iso(dt) -> str | None:
    return dt.isoformat() if dt else None


def opponent_of(match, team_id) -> tuple[str, bool]:
    """``(name or placeholder text, known)`` for the other side of ``match``.

    The single place that decides whether an opponent is filled in yet. A bracket slot with no
    team carries its placeholder text; when it resolves, the fingerprint changes and the planner
    reports it.
    """
    home = match.home_team_id == team_id
    other = match.away_team if home else match.home_team
    placeholder = match.away_placeholder if home else match.home_placeholder
    if other is not None:
        return other.name, True
    # The fingerprint keeps the raw placeholder text: a person's last known state must not read
    # as changed just because the wording of the page changed.
    # Readable text is made where it is shown (``display_opponent``).
    if match.hide_placeholders or not placeholder:
        return "to be decided", False
    return placeholder, False


def _soccer_match_end(match):
    """The published end time, including the league or tournament default."""
    if match.scheduled_start is None:
        return None
    return _iso(match.scheduled_start + effective_match_duration(match))


def team_items(tournament) -> list[Item]:
    # Notifications only ever concern published matches: unpublishing makes an
    # item "gone", which the planner already tells a person about once.
    # The published snapshot, not the working values: a plain save changes nothing here, so no
    # notice; publishing the changes does.
    matches = published_view(
        Match.objects.published()
        .filter(stage__league__tournament=tournament, is_bye=False)
        .select_related(
            "field",
            "home_team",
            "away_team",
            "stage__league__schedule_overrides",
            "stage__league__tournament__schedule_template",
        )
    )
    items = []
    for match in matches:
        for team in (match.home_team_id, match.away_team_id):
            if team is None:
                continue
            name, known = opponent_of(match, team)
            items.append(
                Item(
                    key=f"soccer.match:{match.pk}:{team}",
                    scope=("team", team),
                    title=f"Soccer match against {display_opponent(name, known)}",
                    start=match.scheduled_start,
                    fp={
                        "start": _iso(match.scheduled_start),
                        "end": _soccer_match_end(match),
                        "field": match.field.name if match.field else "",
                        "opponent": name,
                        "opponent_known": known,
                        "status": match.status,
                    },
                    finished=match.status in match.REPORTED_STATUSES,
                    cancelled=match.status == match.Status.CANCELLED,
                    category=reminders.MATCH,
                    discipline="soccer",
                    league_id=match.stage.league_id,
                    team_id=team,
                    rule_key=f"soccer.match:{match.pk}",
                )
            )
    return items


def referee_items(tournament) -> list[Item]:
    # The published version, referee assignments included: assigning or removing
    # a referee on a published match is an unpublished change, and the referee hears about it
    # when the host publishes. A snapshot written before assignments were part of it falls
    # back to the live assignments.
    matches = list(
        Match.objects.published()
        .filter(stage__league__tournament=tournament)
        .select_related(
            "field",
            "home_team",
            "away_team",
            "stage__league__schedule_overrides",
            "stage__league__tournament__schedule_template",
        )
        .prefetch_related("match_referees")
    )
    assigned = {}
    for match in matches:
        snap = match.published_snapshot or {}
        pairs = snap.get("referees")
        if pairs is None:
            pairs = [[mr.referee_id, mr.role] for mr in match.match_referees.all()]
        assigned[match.pk] = pairs
    referees = Referee.objects.select_related("person").in_bulk(
        {rid for pairs in assigned.values() for rid, _role in pairs}
    )
    items = []
    for match in published_view(matches):
        for referee_id, role in assigned[match.pk]:
            referee = referees.get(referee_id)
            if referee is None or not referee.active:
                continue
            if referee.person.user_id is None and not referee.person.email:
                continue
            home = _referee_side(match, "home")
            away = _referee_side(match, "away")
            items.append(
                Item(
                    key=f"soccer.assign:{match.pk}:{referee_id}",
                    scope=("referee", referee_id),
                    title=f"Refereeing {home} vs {away}",
                    start=match.scheduled_start,
                    fp={
                        "start": _iso(match.scheduled_start),
                        "end": _soccer_match_end(match),
                        "field": match.field.name if match.field else "",
                        "home": home,
                        "away": away,
                        "role": role,
                        "status": match.status,
                    },
                    finished=match.status in match.REPORTED_STATUSES,
                    cancelled=match.status == match.Status.CANCELLED,
                    category=reminders.SHIFT,
                    discipline="soccer",
                    league_id=match.stage.league_id,
                    rule_key=f"shift:{match.pk}",
                )
            )
    return items


def _referee_side(match, side: str) -> str:
    """A side as the referee notice names it: the team, else the placeholder text, or
    "Opponent to be decided" when the match hides its placeholders."""
    team = getattr(match, f"{side}_team")
    if team is not None:
        return team.name
    if match.hide_placeholders:
        return "Opponent to be decided"
    return getattr(match, f"{side}_placeholder") or "TBD"


def notices(tournament) -> list[Item]:
    return team_items(tournament) + referee_items(tournament)
