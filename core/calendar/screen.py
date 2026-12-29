"""The venue screen's pages: panels of public data (``core.calendar.screen_setting``) as sections,
packed onto pages of a screen's shape so small panels share a page."""

from collections import Counter
from dataclasses import dataclass
from itertools import zip_longest

from django.template.defaultfilters import floatformat
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import ngettext

from core.calendar.feed import minutes
from core.calendar.page import hhmm, list_days
from core.calendar.public import public_items
from core.calendar.screen_setting import COMBINED, INTERVIEWS, NEXT, RESULTS, STANDINGS, Setting
from core.models import League, TeamEvent, tournament_tz
from core.team_events.display import public_events
from core.teams.schedule import published_runs
from soccer.services.live_push import playing_now

LIST, SOCCER, RANKING, RESCUE = "list", "soccer", "ranking", "rescue"


@dataclass
class Page:
    """One page of a screen. ``league``: the league whose turn it is (rotate), else None.
    Each section is placed on the shape's grid: ``column``, ``line`` (from 1) and ``span``."""

    setting: Setting
    league: League | None
    sections: list


def interview_door(tournament, room, now):
    """One room across leagues. Use the published times, rooms and teams even after
    a draft move. A gap leaves Now empty, and a group slot names all its teams."""
    talks = [
        event
        for event in public_events(tournament)
        if event.kind == TeamEvent.Kind.INTERVIEW and room.pk in event.field_ids
    ]
    # The query orders by working times, which can differ from the snapshot.
    talks.sort(key=lambda event: (event.starts_at, event.pk))
    current, upcoming = [], []
    for event in talks:
        if event.ends_at <= now:
            continue
        if event.starts_at > now:
            if upcoming and event.starts_at != upcoming[0]["start"]:
                break
            slot = upcoming
        else:
            slot = current
        slot.append(
            {
                "start": timezone.localtime(event.starts_at, now.tzinfo),
                "end": timezone.localtime(event.ends_at, now.tzinfo),
                "teams": ", ".join(team.name for team in event.teams.all()) or event.name,
            }
        )
    return {
        # A room without public interviews might only be known to staff.
        "room": room.name if talks else "",
        "current": current,
        "upcoming": upcoming,
    }


def _interview_details(data, days):
    """Use the team names and league from the public snapshot. The interview scheduler
    usually includes the teams in the title already, a manually named slot might not."""
    teams = {team["id"]: team for team in data["teams"]}
    leagues = {league["id"]: league["abbrev"] for league in data["leagues"]}
    for day in days:
        for row in day["rows"]:
            if row["data"]["kind"] != TeamEvent.Kind.INTERVIEW:
                continue
            group = [teams[pk] for pk in row["scope"]["teams"] if pk in teams]
            if len(group) == 1 and group[0]["name"] not in row["title"]:
                row["title"] += f" · {group[0]['name']}"
            codes = {leagues[t["league"]] for t in group}
            if len(codes) == 1:
                row["league"] = codes.pop()


def _of_league(days, league):
    """Only the rows of ``league``: its matches and runs, and the calendar items touching it."""
    return [
        {
            "day": day["day"],
            "rows": [
                row
                for row in day["rows"]
                if (
                    league.pk in row["data"].get("touches", ())
                    if row["kind"] == "event"
                    else row["data"]["league"] == league.pk
                )
            ],
        }
        for day in days
    ]


def _name_leagues(days, leagues):
    """In one list of several leagues every row names its leagues: a calendar item can touch
    more than one."""
    for day in days:
        for row in day["rows"]:
            if row["kind"] == "event":
                touches = row["data"].get("touches", ())
                row["league"] = " ".join(lg.abbrev for lg in leagues if lg.pk in touches)


def _line(row, *, now=False, score="", after="", live=None):
    return {
        "time": hhmm(row["start"]),
        "now": now,
        "label": row.get("league") or row["detail"],
        "title": row["title"] if row["kind"] == "event" else row["detail"],
        "score": score,
        "after": after,
        "live": live,
        "where": row["where"],
    }


def _match_of(row):
    return row["data"]["id"] if row["data"]["kind"] == "match" else None


def _upcoming(days, now, setting, interviews, playing):
    """Per location (an item without one shares one group), the slot playing now and the next
    ones, ``per_location`` in all, of the next day with slots; by time. An item held in several
    locations counts in each of them and shows while one of them has room. A match of
    ``playing`` (match to field, whatever its league) always shows, and holds its location beyond its slot.
    ``(day, lines)``."""
    today, clock = now.date().isoformat(), minutes(now)
    held = set(playing.values()) - {None}
    for day in days:
        date = day["day"]["date"]
        if date < today:
            continue
        kept, count = [], Counter()
        for row in day["rows"]:
            item = row["data"]
            if (item["kind"] == TeamEvent.Kind.INTERVIEW) != interviews or item.get("result"):
                continue
            is_played = _match_of(row) in playing
            if date == today and row["end"] <= clock and not is_played:
                continue
            places = item.get("locations") or [item.get("table") or row["where"]]
            if is_played or any(count[place] < setting.per_location for place in places):
                kept.append(row)
                count.update(places)
        rows = sorted(kept, key=lambda r: r["start"])
        if rows:
            marked = setting.now_mark and date == today
            lines = [
                _line(
                    r,
                    now=marked
                    and (
                        _match_of(r) in playing
                        or (r["start"] <= clock and r["data"].get("table") not in held)
                    ),
                    live=_match_of(r),
                )
                for r in rows
            ]
            return day["day"]["short"], lines
    return "", []


def _match_results(days):
    """``(when, line)`` of the soccer matches with a published result."""
    return [
        (
            (day["day"]["date"], row["end"]),
            _line(row, score=row["data"]["result"], after=row["data"]["away"])
            | {"title": row["data"]["home"]},
        )
        for day in days
        for row in day["rows"]
        if row["data"]["kind"] == "match" and row["data"].get("result")
    ]


def _run_results(leagues, tz) -> dict:
    """``{league pk: [(when, line)]}``: the finished runs of the rounds the committee published,
    scored as the public round tables score them (``rescue.publishing.round_tables``: the
    counting run of a team's round, normalized when the league shows it so). A run of an
    unpublished round never shows."""
    from rescue.models import RescuePublishedRound, RescuePublishing, RescueRun
    from rescue.publishing import publishing_of
    from rescue.ranking import counting_runs, effective_score, normalized_scores

    out = {}
    for league in leagues:
        if league.league_type != League.Type.RESCUE:
            continue
        published = set(
            RescuePublishedRound.objects.filter(stage__league=league).values_list(
                "stage_id", "round_id"
            )
        )
        if not published:
            continue
        settings = publishing_of(league)
        runs = published_runs(
            RescueRun.objects.filter(
                stage__league=league,
                team__isnull=False,
                status__in=RescueRun.FINISHED_STATUSES,
            )
        ).select_related("team", "round", "map", "field")
        by_stage = {}
        for run in runs:
            if (run.stage_id, run.round_id) in published:
                by_stage.setdefault(run.stage_id, []).append(run)
        rows = out.setdefault(league.pk, [])
        for stage_runs in by_stage.values():
            counting = counting_runs(stage_runs, settings.rerun_rule)
            shown = {run.pk: effective_score(run) for run in counting}
            normalized = settings.score_display == RescuePublishing.Display.NORMALIZED
            if normalized:
                shown = normalized_scores(counting, shown)
            for run in counting:
                if run.start_time is None:
                    continue
                start = timezone.localtime(run.start_time, tz)
                if run.status == RescueRun.Status.NO_SHOW:
                    score = _("No show")
                elif normalized:
                    score = floatformat(shown[run.pk], 3)
                else:
                    points = shown[run.pk]
                    score = ngettext(
                        "%(points)s point",
                        "%(points)s points",
                        int(points) if points == int(points) else 2,
                    ) % {"points": floatformat(points, -2)}
                end = minutes(start) + int(run.length.total_seconds() // 60)
                rows.append(
                    (
                        (start.date().isoformat(), end),
                        {
                            "time": hhmm(minutes(start)),
                            "now": False,
                            "label": league.abbrev,
                            "title": f"{run.team.name} · {run.round.name}",
                            "score": score,
                            "after": "",
                            "where": run.field.name,
                        },
                    )
                )
    return out


def _latest(results, per_location):
    """The newest ``per_location`` results of each location, newest first."""
    kept = {}
    for when, line in sorted(results, key=lambda r: r[0], reverse=True):
        at = kept.setdefault(line["where"], [])
        if len(at) < per_location:
            at.append((when, line))
    return [
        line
        for _when, line in sorted(
            (r for at in kept.values() for r in at), reverse=True, key=lambda r: r[0]
        )
    ]


def _standings(leagues, top) -> dict:
    """``{league pk: section}``: the top ``top`` rows of a soccer league's latest stage with
    results (a knockout's places once its final ranking is published, else its table), or of a
    Rescue league's Overall ranking while published. OnStage: none."""
    from rescue.publishing import public_overall
    from soccer.views.standings import _standings_context, shown_stages

    out = {}
    soccer = [lg for lg in leagues if lg.league_type == League.Type.SOCCER]
    stages = shown_stages(soccer) if soccer else {}
    for league in leagues:
        title = _("Standings · %(league)s") % {"league": league.name}
        if league.league_type == League.Type.SOCCER and stages.get(league.pk):
            stage = stages[league.pk][-1]
            context = _standings_context(league, stage)
            if context["ranking"] is not None:
                out[league.pk] = {
                    "kind": RANKING,
                    "title": title,
                    "detail": stage.name,
                    "rows": [
                        {
                            "place": ""
                            if row.place is None
                            else f"{row.place}{'=' if row.shared else ''}",
                            "team": row.team.name,
                            "how": row.how,
                        }
                        for row in context["ranking"].rows[:top]
                    ],
                }
                continue
            rows = context["overall_rows"][:top]
            out[league.pk] = {
                "kind": SOCCER,
                "title": title,
                "detail": stage.name,
                "rows": [
                    {
                        "place": f"{row.place}{'=' if row.shared else ''}",
                        "team": row.team.name,
                        "played": row.played,
                        "wdl": f"{row.won}-{row.drawn}-{row.lost}",
                        "goals": f"{row.goals_for}:{row.goals_against}",
                        "points": row.points,
                    }
                    for row in rows
                ],
            }
        elif league.league_type == League.Type.RESCUE and (rows := public_overall(league)):
            out[league.pk] = {
                "kind": RESCUE,
                "title": title,
                "detail": _("Overall"),
                "rows": [
                    {
                        "place": "" if row.rank is None else row.rank,
                        "team": row.team.name,
                        "score": "—" if row.total is None else floatformat(row.total, 2),
                    }
                    for row in rows[:top]
                ],
            }
    # A stage with results but no entered teams has no table.
    return {pk: section for pk, section in out.items() if section["rows"]}


def _sections(setting, days, now, leagues, runs, standings, playing) -> list:
    """The panels of ``leagues`` as sections, in the order of ``PANELS``; empty ones left out."""
    out = []
    for panel in setting.panels:
        if panel in (NEXT, INTERVIEWS):
            day, lines = _upcoming(days, now, setting, panel == INTERVIEWS, playing)
            if lines:
                title = _("Interviews") if panel == INTERVIEWS else _("Up next")
                out.append({"kind": LIST, "title": title, "detail": day, "rows": lines})
        elif panel == RESULTS:
            results = _match_results(days) + [r for lg in leagues for r in runs.get(lg.pk, ())]
            if lines := _latest(results, setting.results_per_location):
                out.append(
                    {"kind": LIST, "title": _("Results"), "detail": _("Latest"), "rows": lines}
                )
        elif panel == STANDINGS:
            out += [standings[lg.pk] for lg in leagues if lg.pk in standings]
    return out


def _pack(sections, shape) -> list[list]:
    """Lay ``sections`` out in columns of ``shape.rows`` lines, ``shape.columns`` to a page; a
    heading takes a line (and a table's column names one more). A section that does not fit
    goes on in the next column under its heading again, split only where both parts keep at
    least two rows; one that fits a column of its own is not split over two pages."""
    pages, page = [], []
    column, line = 1, 1

    def next_column():
        nonlocal page, column, line
        column, line = column + 1, 1
        if column > shape.columns:
            pages.append(page)
            page, column = [], 1

    for section in sections:
        head = 1 if section["kind"] == LIST else 2
        rows, more = section["rows"], False
        while rows:
            room = shape.rows - line + 1 - head
            take = len(rows)
            if take > room:
                whole = head + take <= shape.rows
                take = min(room, take - 2)
                if line > 1 and (take < 2 or (whole and column == shape.columns)):
                    next_column()
                    continue
                take = max(take, 1)
            page.append(
                {
                    **section,
                    "rows": rows[:take],
                    "more": more,
                    "column": column,
                    "line": line,
                    "span": head + take,
                }
            )
            rows, more = rows[take:], True
            line += head + take
            if line > shape.rows:
                next_column()
    if page:
        pages.append(page)
    return pages


def league_turns(tournament, setting, now) -> list[tuple[League | None, list]]:
    """What ``setting`` shows, before it is cut into pages: ``(league, sections)`` per turn.
    Rotate: one turn per league; combined: one turn for all, each row naming its league. The
    screen's shape plays no part, so a TV group reads this once for all of its shapes."""
    tz = tournament_tz(tournament)
    now = timezone.localtime(now, tz)
    leagues = list(setting.leagues)
    days = []
    if set(setting.panels) - {STANDINGS}:  # standings alone need no schedule
        data = public_items(tournament, leagues=leagues)
        days = list_days(data)
        _interview_details(data, days)
    runs = _run_results(leagues, tz) if RESULTS in setting.panels else {}
    standings = _standings(leagues, setting.standings_top) if STANDINGS in setting.panels else {}
    playing = playing_now(tournament) if NEXT in setting.panels else {}
    if setting.mode == COMBINED or len(leagues) < 2:
        if len(leagues) > 1:
            _name_leagues(days, leagues)
        league = leagues[0] if len(leagues) == 1 else None
        return [(league, _sections(setting, days, now, leagues, runs, standings, playing))]
    return [
        (
            league,
            _sections(setting, _of_league(days, league), now, [league], runs, standings, playing),
        )
        for league in leagues
    ]


def paginate(setting, turns, shape) -> list[Page]:
    """``turns`` (``league_turns``) as the pages of ``shape``, never none: each league's own
    pages, the leagues taking turns (one with nothing to show is skipped). Reads no data and
    leaves ``turns`` as it was, so the same turns serve every shape."""
    by_league = [
        [Page(setting, league, sections) for sections in _pack(shown, shape)]
        for league, shown in turns
    ]
    found = [page for turn in zip_longest(*by_league) for page in turn if page]
    return found or [Page(setting, None, [])]


def pages(tournament, setting, shape, now=None) -> list[Page]:
    """The pages ``setting`` shows in ``shape``, never none."""
    return paginate(setting, league_turns(tournament, setting, now or timezone.now()), shape)
