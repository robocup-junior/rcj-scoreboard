"""Standings: a league's full page (one card per stage with results, soccer and rescue) and a
soccer stage's own table."""

from django.db.models import Exists, Max, OuterRef
from django.template.defaultfilters import floatformat
from django.urls import reverse
from django.views.generic import TemplateView

from core.mixins import LeagueScopedMixin, PublicOrMemberMixin, SoccerStageMixin, StageScopedMixin
from core.models import League, Stage
from core.roles import Cap
from core.standings_pdf.render import Table
from soccer.models import AwardScore, Match
from soccer.results import place_overrides
from soccer.results.award_ranking import award_ranking
from soccer.results.overall import final_ranking_context, final_ranking_ready
from soccer.results.scoring import counted_note_context
from soccer.results.stage_ranking import Rankings
from soccer.stages import run_state


def shown_stages(leagues) -> dict[int, list]:
    """``{league pk: [stages]}``: each league's stages with results the public may see, in
    order: a soccer stage with a reported match (standings are never gated by visibility,
    ``core.visibility``), a rescue stage with a published round (``rescue.publishing``). At most
    two queries, however many leagues."""
    from rescue.publishing import published_stages

    shown = {league.pk: [] for league in leagues}
    rescue = [league for league in leagues if league.league_type == League.Type.RESCUE]
    shown.update(published_stages(rescue))
    soccer = [league.pk for league in leagues if league.league_type != League.Type.RESCUE]
    if soccer:
        reported = Match.objects.filter(
            stage=OuterRef("pk"), is_bye=False, status__in=Match.REPORTED_STATUSES
        )
        for stage in (
            Stage.objects.filter(league__in=soccer).filter(Exists(reported)).order_by("order")
        ):
            shown[stage.league_id].append(stage)
    return shown


class LeaguePage:
    """What the cards of one page share: the league's stages and their rankings, each loaded and
    worked out once."""

    def __init__(self, league, caps):
        self.league, self.caps = league, caps
        self.stages = list(league.stages.select_related("soccer_config").order_by("order"))
        self.rankings = Rankings()

    def card(self, stage) -> dict:
        stage = next(s for s in self.stages if s.pk == stage.pk)
        context = _standings_context(self.league, stage, self.caps, self)
        return {"league": self.league, "caps": self.caps, **context}


def _standings_context(league, stage, caps, page):
    """Page context of one stage's table."""
    context = {"stage": stage, "ranking": None}
    context.update(final_ranking_context(league, caps))
    context.update(
        counted_note_context(
            league.goal_diff_cap if league.league_type == "soccer" else None, league
        )
    )
    state = run_state.get_stage_run_state(stage, stages=page.stages, rankings=page.rankings)
    context["run_state"] = state
    context["has_results"] = any(state.by_status.get(s) for s in Match.REPORTED_STATUSES)
    matches = Match.objects.filter(stage=stage)
    context["last_updated_at"] = matches.aggregate(m=Max("updated_at"))["m"]
    # The league's last stage, once it is played out: its table is the final ranking (W-32).
    last = page.stages[-1]
    context["final_ready"] = last.pk == stage.pk and final_ranking_ready(league)
    # The wording "Final ranking" is the declaration: published by hand (D-V4-14); a points
    # table itself stays public as the live standings.
    context["is_final_table"] = context["final_ready"] and context["final_visible"]
    # Organizer overrides of the shown places (computed outcomes stay as they are).
    shown = place_overrides.shown_for(stage, caps)
    context["private_places"] = bool(
        shown and last and last.pk == stage.pk and league.final_ranking_published_at is None
    )
    context["overall_rows"] = place_overrides.apply_to_standings(state.standings_overall, shown)
    context["can_override"] = Cap.SCHEDULE_EDIT in caps and not league.tournament.is_archived
    # Read before the marks shown below: a save in between makes the token old, never too new.
    marks = place_overrides.qualify_current(stage) if context["can_override"] and state.cut else {}
    context["overall_rows"], context["qual_ids"] = place_overrides.apply_qualification(
        context["overall_rows"], state.cut, caps, stage
    )
    context["qualify_url"] = (
        reverse(
            "soccer:qualify_override",
            kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev, "pk": stage.pk},
        )
        if state.cut is not None
        else ""
    )
    # A knockout's ranking stays internal until the final ranking is published (S08b); the
    # hosts and staff who may publish it see it, marked internal (ranking_internal).
    context["ranking_hidden"] = state.final_ranking is not None and not context["final_visible"]
    context["ranking_internal"] = state.final_ranking is not None and not context["final_published"]
    if state.final_ranking is not None and not context["ranking_hidden"]:
        context["ranking"] = place_overrides.apply_to_ranking(state.final_ranking, shown)
    if context["can_override"]:
        rows = context["ranking"].rows if context["ranking"] else context["overall_rows"]
        teams = [row.team for row in rows]
        context["place_tokens"] = {
            team.pk: place_overrides.place_token(team, shown.get(team.pk)) for team in teams
        }
        context["qualify_tokens"] = {
            team.pk: place_overrides.qualify_token(team, marks.get(team.pk)) for team in teams
        }
    context["override_url"] = reverse(
        "soccer:place_override",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev, "pk": stage.pk},
    )
    context["unpublished_ranking_change"] = Cap.SCHEDULE_EDIT in caps and (
        place_overrides.unpublished_change(
            league, stage.pk if place_overrides.is_final_stage(stage) else None
        )
    )
    return context


def _league_cards(league, caps):
    page = LeaguePage(league, caps)
    cards = [page.card(stage) for stage in shown_stages([league])[league.pk]]
    return sorted(cards, key=lambda card: not card["is_final_table"])


class LeagueStandingsView(PublicOrMemberMixin, LeagueScopedMixin, TemplateView):
    """The league's standings, one card per stage in stage order: a soccer stage with results (the
    final ranking, once it is one, comes first instead of in its place), or a rescue stage with a
    published round, under the league's Overall ranking once the committee publishes it."""

    template_name = "soccer/standings/full.html"

    def get_context_data(self, **kwargs):
        league = self.league
        if league.league_type == League.Type.RESCUE:
            from rescue.publishing import public_overall, round_tables

            return super().get_context_data(
                cards=round_tables(league), overall_rows=public_overall(league), **kwargs
            )
        return super().get_context_data(
            cards=_league_cards(league, self.staff.caps(league)), **kwargs
        )


class StageStandingsView(PublicOrMemberMixin, SoccerStageMixin, StageScopedMixin, TemplateView):
    """One soccer stage's table."""

    template_name = "soccer/standings/host.html"

    def get_context_data(self, **kwargs):
        card = LeaguePage(self.league, self.staff.caps(self.league)).card(self.stage)
        return super().get_context_data(card=card, **kwargs)


def _place(row):
    if row.place is None:
        return "—"
    return f"{row.place}=" if row.shared else str(row.place)


def _points_table(title, rows, qualifying=None):
    headers = ["Rank", "Team", "P", "W", "D", "L", "GF", "GA", "GD", "Pts"]
    if qualifying is not None:
        headers.append("Qualified")
    body = []
    for row in rows:
        cells = [
            _place(row),
            row.team.name,
            str(row.played),
            str(row.won),
            str(row.drawn),
            str(row.lost),
            str(row.goals_for),
            str(row.goals_against),
            str(row.goal_diff),
            str(row.points),
        ]
        if qualifying is not None:
            cells.append("Yes" if row.team.pk in qualifying else "No")
        body.append(cells)
    return Table(title, headers, body)


def _award_value(row, key):
    """What a criterion adds: the hand-entered score, else (interview) the computed points."""
    saved = row.hand_saved[key]
    if saved is None and key == AwardScore.Criterion.INTERVIEW:
        saved = row.computed_interview
    return saved or 0


def _award_table(league):
    """The scores that count toward the Overall total, including computed interview points."""
    ranking = award_ranking(league)
    return Table(
        f"{league.name} · Overall ranking · Internal",
        [
            "Rank",
            "Team",
            "Gameplay",
            "Documents",
            *(AwardScore.Criterion(key).label for key in ranking.criteria),
            "Total",
        ],
        [
            [
                str(row.rank or "—"),
                row.team.name,
                "—" if row.gameplay is None else floatformat(row.gameplay, -2),
                "—" if row.document_points is None else floatformat(row.document_points, -2),
                *(floatformat(_award_value(row, key), -2) for key in ranking.criteria),
                ("—" if row.total is None else floatformat(row.total, -2))
                + (" (incomplete)" if row.incomplete else ""),
            ]
            for row in ranking.rows
        ],
    )


def pdf_tables(league, stage, caps, *, overall):
    """Render the same cards as the page, preserving displayed places and qualification marks."""
    if overall:
        yield _award_table(league)
        return
    cards = [LeaguePage(league, caps).card(stage)] if stage else _league_cards(league, caps)
    for card in cards:
        state = card["run_state"]
        if not state.total:
            continue
        title = f"{league.name} · {card['stage'].name}"
        if card["is_final_table"]:
            title += " · Final ranking"
        if (
            card["private_places"]
            or card["unpublished_ranking_change"]
            or card["ranking_internal"]
            or (card["is_final_table"] and not card["final_published"])
        ):
            title += " · Internal"
        if card["ranking"] and card["has_results"]:
            yield Table(
                title,
                ["Rank", "Team", "Decided by"],
                [[_place(r), r.team.name, r.how] for r in card["ranking"].rows],
            )
            continue
        for group, rows in state.standings_by_group.items():
            yield _points_table(f"{title} · Group {group}", rows)
        if state.standings_by_group:
            title += " · Overall"
        yield _points_table(title, card["overall_rows"], card["qual_ids"] if state.cut else None)
