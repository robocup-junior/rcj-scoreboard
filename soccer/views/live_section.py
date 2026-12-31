"""The Live section: matches being played now, outages, how reliable each field and sender was,
and after how long a silent live score is a to-do. The page of the game controllers
(``soccer.views.live_feed``) is its last tab."""

from __future__ import annotations

import datetime
from urllib.parse import urlencode

from django.db.models.functions import TruncDate
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.utils.functional import cached_property
from django.views.decorators.cache import never_cache
from django.views.generic import TemplateView

from core.mixins import CapabilityRequiredMixin, TournamentLockedPostMixin
from core.models import Field
from core.models.hours import tournament_tz
from core.numbering import natural_name_key
from core.roles import Cap
from core.setup.todo_rules import TodoRules
from core.views.todo_settings import TodoSettingsPage
from core.web.saved_filters import FilterSpec, filter_bar_context, resolve_filters
from core.web.ui import tab_items
from soccer.models import LiveState, Match
from soccer.services import live_dropouts, live_outages, live_push

_TABS = (
    ("now", "Now", "soccer:live_now"),
    ("outages", "Outages", "soccer:live_outages"),
    ("reliability", "Reliability", "soccer:live_reliability"),
    ("settings", "Settings", "soccer:live_settings"),
)
_CONTROLLERS = ("controllers", "Controllers", "tournament:live_feed")
_SENDERS = {"phone": "Phones", "controller": "Controllers"}
_AT_LEAST = {"30": "30 seconds", "60": "1 minute", "180": "3 minutes"}
_AROUND = datetime.timedelta(seconds=30)
_HOUR, _FIVE_MINUTES = datetime.timedelta(hours=1), datetime.timedelta(minutes=5)


def live_tabs(view, active) -> list[dict]:
    """The Controllers tab holds access tokens: hosts only."""
    tabs = _TABS + ((_CONTROLLERS,) if view.holds(Cap.TOURNAMENT_SETTINGS) else ())
    return tab_items(view.request, tabs, active, slug=view.tournament.slug)


def _length(seconds) -> str:
    minutes, seconds = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours} h {minutes:02} min"
    return f"{minutes} min {seconds:02} s" if minutes else f"{seconds} s"


class _LivePage(CapabilityRequiredMixin):
    """Hosts and the soccer committee, who can correct results, as for the to-do."""

    required_caps = Cap.RESULTS_CORRECT
    capability_sport = "soccer"
    tab = ""

    @cached_property
    def now(self):
        return timezone.now()

    @cached_property
    def tz(self):
        return tournament_tz(self.tournament)

    def get_context_data(self, **kwargs):
        return super().get_context_data(
            tabs=live_tabs(self, self.tab), tz=self.tz, now=self.now, **kwargs
        )

    # The days that have live scores, and today

    @cached_property
    def today(self):
        return self.now.astimezone(self.tz).date()

    @cached_property
    def days(self) -> list:
        states = LiveState.objects.filter(match__stage__league__tournament=self.tournament)
        found = states.annotate(day=TruncDate("began_at", tzinfo=self.tz)).values_list(
            "day", flat=True
        )
        return sorted({self.today, *found.distinct()})

    @cached_property
    def day(self):
        """The day asked for, if it is one of them."""
        asked = self.request.GET.get("day", "")
        return next((d for d in self.days if d.isoformat() == asked), None)

    def bounds(self, day) -> dict:
        first = datetime.datetime.combine(day, datetime.time(), tzinfo=self.tz)
        last = datetime.datetime.combine(
            day + datetime.timedelta(days=1), datetime.time(), tzinfo=self.tz
        )
        return {"since": first, "until": last}

    def day_links(self, selected) -> list[dict]:
        return [{"date": d, "selected": d == selected, "today": d == self.today} for d in self.days]

    def dressed(self, rows) -> list:
        """The outages with what the page says about each."""
        names = live_outages.sender_names(self.tournament, [row.key for row in rows])
        rules = TodoRules.load(self.tournament)
        for row in rows:
            seconds = row.length.total_seconds()
            row.sender, row.lasted_text = names[row.key], _length(seconds)
            after = live_dropouts.todo_after(row.match.stage.league, rules)
            row.todo = after is not None and row.length >= after
            row.kind = "todo" if row.todo else "outage" if live_outages.is_outage(row) else "gap"
            row.title = f"{row.began_at.astimezone(self.tz):%H:%M:%S}, {row.lasted_text}"
        return rows


@method_decorator(never_cache, name="dispatch")
class LiveNowView(_LivePage, TemplateView):
    """``?part=now``: only the table, which the page asks for every 3 seconds."""

    template_name = "soccer/live/now.html"
    tab = "now"

    def get_template_names(self):
        part = self.request.GET.get("part") == "now"
        return ["soccer/live/_now.html" if part else self.template_name]

    def get_context_data(self, **kwargs):
        states = list(
            live_push.followed()
            .filter(
                match__stage__league__tournament=self.tournament,
                match__status=Match.Status.SCHEDULED,
            )
            .exclude(game_stage=LiveState.Stage.FULL_TIME)
            .select_related("match__stage__league", "match__field", "home_team", "away_team")
        )
        names = live_outages.sender_names(self.tournament, [state.key for state in states])
        dropped = {state.pk for state in live_dropouts.dropped_out(self.tournament, self.now)}
        for state in states:
            state.sender = names[state.key]
            seconds = max(0, (self.now - state.last_seen).total_seconds())
            state.age = _length(seconds)
            state.todo = state.pk in dropped
            state.late = seconds >= live_outages.GAP[state.source].total_seconds()
        states.sort(key=lambda s: (natural_name_key(s.match.field or ""), s.match.number))
        return super().get_context_data(states=states, **kwargs)


class LiveOutagesView(_LivePage, TemplateView):
    """One day: its outages in a list and on a line per field. ``?match=`` enlarges one match on
    that line, and only there the gaps show that are too short to be an outage."""

    template_name = "soccer/live/outages.html"
    tab = "outages"

    @cached_property
    def fields(self) -> list:
        return sorted(Field.objects.filter(tournament=self.tournament), key=natural_name_key)

    def filter_spec(self):
        return FilterSpec(
            key="live_outages",
            fields={
                "field": lambda raw: next((f for f in self.fields if str(f.pk) == raw), None),
                "source": lambda raw: raw if raw in _SENDERS else None,
                "least": lambda raw: raw if raw in _AT_LEAST else None,
            },
            carry=("day", "match"),
        )

    def get_context_data(self, **kwargs):
        day = self.day or self.days[-1]
        every = self.dressed(live_outages.outages(self.tournament, self.now, **self.bounds(day)))
        together = live_outages.same_moment(every)
        for group in together:
            for row in group:
                row.fields_at_once = len({r.field_id for r in group})
        spec = self.filter_spec()
        state = resolve_filters(self.request, self.tournament, spec)
        chosen = state.values
        rows = [
            row
            for row in every
            if ("field" not in chosen or row.field_id == chosen["field"].pk)
            and row.source == chosen.get("source", row.source)
            and row.length.total_seconds() >= int(chosen.get("least", 0))
        ]
        matches = live_outages.played(self.tournament, self.now, **self.bounds(day))
        return super().get_context_data(
            day=day,
            days=self.day_links(day),
            noon=datetime.datetime.combine(day, datetime.time(12), tzinfo=self.tz),
            rows=rows,
            together=[(group[0].began_at, group[0].fields_at_once) for group in reversed(together)],
            line=self._day_line(day, matches, every),
            enlarged=self._enlarged(day, matches),
            field_choices=[(field.pk, field.name) for field in self.fields],
            source_choices=list(_SENDERS.items()),
            least_choices=list(_AT_LEAST.items()),
            **filter_bar_context(
                spec,
                state,
                shown=len(rows),
                total=len(every),
                noun="outage",
                choices=(
                    ("field", "Field", {f: f.name for f in self.fields}),
                    ("source", "From", _SENDERS),
                    ("least", "At least", _AT_LEAST),
                ),
            ),
            **kwargs,
        )

    def _day_line(self, day, matches, rows) -> dict | None:
        if not matches and not rows:
            return None
        moments = [m for parts in matches.values() for a, b, _key in parts for m in (a, b)]
        moments += [m for row in rows for m in (row.began_at, row.ended_at)]
        whole_hour = {"minute": 0, "second": 0, "microsecond": 0}
        bounds = self.bounds(day)
        first = min(moments).astimezone(self.tz).replace(**whole_hour)
        last = min(max(moments), bounds["until"]).astimezone(self.tz).replace(**whole_hour)
        scale = _Scale(first, last + _HOUR)
        lanes = {}
        for match, parts in matches.items():
            start, end = parts[0][0], parts[-1][1]
            lanes.setdefault(match.field, ([], []))[0].append(
                scale.place(start, end)
                | {
                    "url": f"?{urlencode({'day': day.isoformat(), 'match': match.number})}",
                    "label": f"Enlarge match {match.code}, "
                    f"{start.astimezone(self.tz):%H:%M} to {end.astimezone(self.tz):%H:%M}",
                }
            )
        for row in rows:
            lanes.setdefault(row.field, ([], []))[1].append(self._mark(scale, row))
        return {
            "lanes": [
                {"name": field.name if field else "No field", "matches": blocks, "marks": marks}
                for field, (blocks, marks) in sorted(
                    lanes.items(), key=lambda lane: natural_name_key(lane[0] or "")
                )
            ],
            "ticks": scale.ticks(_HOUR, "%-H", self.tz),
            "now": scale.at(self.now) if first < self.now < last + _HOUR else None,
        }

    def _mark(self, scale, row) -> dict:
        return scale.place(row.began_at, row.ended_at) | {"kind": row.kind, "title": row.title}

    def _enlarged(self, day, matches) -> dict | None:
        """One match of this day over the whole width, with every gap."""
        number = self.request.GET.get("match", "")
        match = next((m for m in matches if str(m.number) == number), None)
        if match is None:
            return None
        parts, gaps = matches[match], self.dressed(live_outages.gaps_of(match, self.now))
        ends = [parts[-1][1], *(min(g.ended_at, parts[-1][1] + 4 * _AROUND) for g in gaps)]
        scale = _Scale(parts[0][0] - _AROUND, max(ends) + _AROUND)
        return {
            "match": match,
            "parts": [scale.place(start, end) for start, end, _key in parts],
            "marks": [self._mark(scale, gap) for gap in gaps],
            "ticks": scale.ticks(_FIVE_MINUTES, "%H:%M", self.tz),
            "gaps": gaps,
            "close": f"?{urlencode({'day': day.isoformat()})}",
        }


class _Scale:
    """Moments as percent of a line from ``first`` to ``last``."""

    def __init__(self, first, last):
        self.first, self.last = first, last

    def at(self, moment) -> str:
        share = (moment - self.first) / (self.last - self.first)
        return f"{100 * min(1, max(0, share)):.3f}%"

    def place(self, start, end) -> dict:
        width = max(0, (min(end, self.last) - max(start, self.first)) / (self.last - self.first))
        return {"left": self.at(start), "width": f"{100 * width:.3f}%"}

    def ticks(self, step, form, tz) -> list[dict]:
        midnight = self.first.astimezone(tz).replace(hour=0, minute=0, second=0, microsecond=0)
        while (self.last - self.first) / step > 12:
            step *= 2
        tick = midnight + -((midnight - self.first) // step) * step
        found = []
        while tick <= self.last:
            end = (self.last - tick) / (self.last - self.first) < 0.04  # else it is cut off
            text = tick.astimezone(tz).strftime(form)
            found.append({"left": self.at(tick), "text": text, "end": end})
            tick += step
        return found


class LiveReliabilityView(_LivePage, TemplateView):
    template_name = "soccer/live/reliability.html"
    tab = "reliability"

    def get_context_data(self, **kwargs):
        bounds = self.bounds(self.day) if self.day else {}
        matches = live_outages.played(self.tournament, self.now, **bounds)
        rows = live_outages.outages(self.tournament, self.now, **bounds)
        fields, senders = live_outages.reliability(matches, rows)
        names = live_outages.sender_names(self.tournament, senders)
        return super().get_context_data(
            days=self.day_links(self.day),
            day=self.day,
            fields=[
                self._row(field.name if field else "No field", fields[field])
                for field in sorted(fields, key=lambda f: natural_name_key(f or ""))
            ],
            senders=[
                self._row(names[key], senders[key])
                for key in sorted(senders, key=lambda k: (senders[k].percent, names[k]))
            ],
            **kwargs,
        )

    @staticmethod
    def _row(name, share) -> dict:
        outages = f"{share.outages} outage{'' if share.outages == 1 else 's'}"
        silent = f", {_length(share.silent.total_seconds())} without updates"
        return {
            "name": name,
            "percent": share.percent,
            "level": "low" if share.percent < 95 else "mid" if share.percent < 98 else "",
            "played": _length(share.played.total_seconds()),
            "outages": outages + (silent if share.outages else ""),
            "where": ", ".join(sorted(share.where, key=natural_name_key)),
        }


class LiveSettingsView(TournamentLockedPostMixin, _LivePage, TodoSettingsPage):
    """The line of this to-do from the tournament's to-do settings. The soccer committee sees it,
    hosts change it."""

    required_caps = {"GET": Cap.RESULTS_CORRECT, "POST": Cap.TOURNAMENT_SETTINGS}
    template_name = "soccer/live/settings.html"
    steps = (live_dropouts.KIND.step,)
    tab = "settings"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        may_change = self.holds(Cap.TOURNAMENT_SETTINGS) and not self.tournament.is_archived
        if not may_change:
            for field in context["form"].fields.values():
                field.disabled = True
        return context | {"may_change": may_change}

    def locked_post(self, request, *args, **kwargs):
        return self._save(request, self.url("soccer:live_settings"))
