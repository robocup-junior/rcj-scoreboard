"""Public tournament-wide schedule, filterable by league / day / field and grouped by local day."""

import datetime as dt
from contextlib import suppress
from itertools import groupby

from django.db.models import Case, Prefetch, Value, When
from django.utils.formats import date_format
from django.utils.translation import gettext as _
from django.utils.translation import pgettext
from django.views.generic import TemplateView

from core.i18n import choice
from core.mixins import PublicOrMemberMixin
from core.models import League, tournament_tz
from core.numbering import natural_name_key
from core.roles import Cap, Sport
from core.web.saved_filters import FilterSpec, count_label, filter_chips, resolve_filters, sport_key
from core.web.widgets import league_label
from soccer.models import Match, MatchReferee, Referee
from soccer.publish.snapshot import only_what_the_caller_may_see, published_view
from soccer.results.scoring import result_rule, result_text

# Who officiates first, then who is on standby: the choices' declaration order.
ROLE_RANK = Case(
    *(When(role=role, then=Value(rank)) for rank, role in enumerate(MatchReferee.Role.values))
)


def shown_referees(rows):
    """Set each row's ``shown_referees``: ``(referee, role label)`` pairs, main first.

    A row in its published view (``soccer.publish.snapshot``) shows the published assignments from its
    snapshot, so an unpublished referee swap does not leak; other rows (schedule editors, and
    snapshots written before they held the referees) show the working ``match_referees``.
    """
    snapped = {
        m.pk: m.published_snapshot["referees"]
        for m in rows
        if getattr(m, "_published_view", False) and "referees" in m.published_snapshot
    }
    referees = Referee.objects.select_related("person").in_bulk(
        {referee_id for pairs in snapped.values() for referee_id, _role in pairs}
    )
    rank = {role: i for i, role in enumerate(MatchReferee.Role.values)}
    labels = dict(MatchReferee.Role.choices)
    for m in rows:
        if m.pk not in snapped:
            m.shown_referees = [
                (mr.referee, mr.get_role_display()) for mr in m.match_referees.all()
            ]
            continue
        pairs = [(referees[rid], role) for rid, role in snapped[m.pk] if rid in referees]
        pairs.sort(
            key=lambda p: (rank.get(p[1], len(rank)), p[0].person.last_name, p[0].person.first_name)
        )
        m.shown_referees = [(referee, labels.get(role, role)) for referee, role in pairs]


def group_by_day(matches, tz):
    """``(local date or None, matches)`` runs of consecutive same-day matches.

    Expects start-ordered input with unscheduled matches last, so each day is one run.
    """

    def day(match):
        return match.scheduled_start.astimezone(tz).date() if match.scheduled_start else None

    return [(key, list(group)) for key, group in groupby(matches, key=day)]


def _sort_key(match):
    start = match.scheduled_start
    return (
        start is None,
        start or dt.datetime.min.replace(tzinfo=dt.UTC),
        match.field.name if match.field else "",
        match.stage.league.order,
        match.stage.order,
        match.sequence,
    )


def _among(allowed):
    """Cleaner for a pick list's comma list: its values in ``allowed`` (in that order), or None."""

    def clean(raw):
        given = set(raw.split(","))
        return [value for value in allowed if str(value) in given] or None

    return clean


def _day(raw):
    """Cleaner for the Day field: an ISO date, else None.

    The first and last calendar days count as junk: in some timezones their day window
    overflows ``datetime``.
    """
    with suppress(ValueError):
        day = dt.date.fromisoformat(raw)
        if day not in (dt.date.min, dt.date.max):
            return day
    return None


class ScheduleView(PublicOrMemberMixin, TemplateView):
    template_name = "soccer/schedule.html"
    # The page's ``caps``: a match code links to its edit page for soccer result staff only.
    capability_sport = Sport.SOCCER

    def get_context_data(self, **kwargs):
        if Cap.LEAGUE_CONFIGURE in self.staff.caps(sport=Sport.SOCCER):
            choice.keep_english(self.request)  # the schedule settings are not translated yet
        tournament = self.tournament
        tz = tournament_tz(tournament)
        # The Soccer schedule: only soccer leagues are offered; another ?league= is ignored.
        leagues = list(
            tournament.leagues.filter(league_type=League.Type.SOCCER).order_by("order", "name")
        )
        fields = sorted(tournament.fields.filter(group="soccer"), key=natural_name_key)
        # Leagues by abbreviation, so the league page's ``?league=SO`` link keeps working.
        spec = FilterSpec(
            key=sport_key("schedule", Sport.SOCCER),
            fields={
                "league": _among([lg.abbrev for lg in leagues]),
                "field": _among([f.pk for f in fields]),
                "date": _day,
            },
            multi=frozenset({"league", "field"}),
        )
        state = resolve_filters(self.request, tournament, spec)
        filters = state.values
        # Schedule editors see their leagues' working values, internal matches included (Q6);
        # everyone else sees published matches only, as published (soccer.publish.snapshot).
        editable = {lg.pk for lg in leagues if Cap.SCHEDULE_EDIT in self.staff.caps(lg)}
        matches = only_what_the_caller_may_see(
            Match.objects.filter(stage__league__tournament=tournament, is_bye=False),
            self.staff,
            leagues,
        )
        loaded = list(
            matches.select_related("home_team", "away_team", "field", "stage__league")
            # Names only: the referee's notes, availability and conflicts stay private.
            .prefetch_related(
                Prefetch(
                    "match_referees",
                    queryset=MatchReferee.objects.select_related("referee__person").order_by(
                        ROLE_RANK, "referee__person__last_name", "referee__person__first_name"
                    ),
                )
            )
        )
        working = [m for m in loaded if m.stage.league_id in editable]
        rows = working + published_view(m for m in loaded if m.stage.league_id not in editable)
        for m in rows:
            m.shown_home = m.public_home_label
            m.shown_away = m.public_away_label
            m.is_internal = not m.is_published
            m.result_label = result_text(m, m.stage.league.goal_diff_cap)
            m.result_rule = result_rule(m, m.stage.league.goal_diff_cap)
        shown_referees(rows)
        total = len(rows)
        # Day and field come from what is shown (the snapshot for the public), so they are
        # filtered here rather than in the database: an unpublished move must not leak.
        if "league" in filters:
            rows = [m for m in rows if m.stage.league.abbrev in filters["league"]]
        if "date" in filters:
            rows = [
                m
                for m in rows
                if m.scheduled_start and m.scheduled_start.astimezone(tz).date() == filters["date"]
            ]
        if "field" in filters:
            rows = [m for m in rows if m.field_id in filters["field"]]
        rows.sort(key=_sort_key)
        active = {}  # field -> (label, text, raw GET value), for the chips
        if "league" in filters:
            active["league"] = (
                _("League"),
                [(a, a) for a in filters["league"]],
                ",".join(filters["league"]),
            )
        if "field" in filters:
            active["field"] = (
                _("Field"),
                [(str(f.pk), f.name) for f in fields if f.pk in filters["field"]],
                ",".join(str(pk) for pk in filters["field"]),
            )
        if "date" in filters:
            day = date_format(filters["date"], pgettext("date format", "D j M"))
            active["date"] = (_("Day"), day, str(filters["date"]))
        return super().get_context_data(
            day_groups=group_by_day(rows, tz),
            fields=fields,
            league_pick=[(lg.abbrev, league_label(lg)) for lg in leagues],
            field_pick=[(f.pk, f.name) for f in fields],
            display_tz=tz,
            filters=filters,
            state=state,
            chips=filter_chips(spec, active, carry=state.carry),
            count_label=count_label(len(rows), total, "match", filtered=bool(filters)),
            **kwargs,
        )
