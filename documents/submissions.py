"""The hand-in filter page (P-M7, MAT-10 a, MAT-11 a): one row per team and item, missing ones
included, with status chips, filters and a way to mail the ticked teams. Nothing is sent from
the page: "Mail the selected teams" opens the mail compose page with those teams ticked."""

from dataclasses import dataclass

from django.views.generic import TemplateView

from core.mixins import CapabilityRequiredMixin
from core.models import League, Team
from core.roles import Cap, Sport
from documents.models import Document, Submission
from documents.scope import leagues_for

STATUSES = (
    ("missing", "Missing"),
    ("submitted", "Handed in"),
    ("late", "Handed in late"),
)


@dataclass
class SubmissionRow:
    team: Team
    config: Document
    status: str
    deadline: object
    handed_in_at: object


def teams_of_item(config, teams_by_league, soccer_teams):
    """The soccer teams that hand ``config`` in: its league's, or (a row with no league) every
    soccer team of its sport, or every soccer team for an item for everyone (P-M3)."""
    if config.league_id:
        return teams_by_league.get(config.league_id, [])
    return soccer_teams


def submission_rows(tournament) -> list[SubmissionRow]:
    """Every (team, item) pair of the tournament's soccer teams for items that are on:
    handed in, late, or missing. Items with no league reach every soccer team."""
    from django.db.models import F, Q

    configs = list(
        Document.objects.filter(
            Q(league__league_type=League.Type.SOCCER)
            | Q(league__isnull=True, sport__in=["", League.Type.SOCCER]),
            tournament=tournament,
            enabled=True,
        )
        .exclude(kind=Document.Kind.DOCUMENT)
        .exclude(requirement=Document.Requirement.OFF)
        .select_related("league")
        .order_by(F("league__order").asc(nulls_first=True), "league__name", "order", "id")
    )
    teams = {}
    soccer_teams = []
    for team in (
        Team.objects.filter(league__tournament=tournament, league__league_type=League.Type.SOCCER)
        .select_related("league")
        .order_by("name")
    ):
        teams.setdefault(team.league_id, []).append(team)
        soccer_teams.append(team)
    documents = {
        (d.document_id, d.portal.team_id): d
        for d in Submission.objects.filter(document__in=configs).select_related("portal")
    }
    rows = []
    for config in configs:
        for team in teams_of_item(config, teams, soccer_teams):
            document = documents.get((config.pk, team.pk))
            if document is not None and document.submitted_at:
                status = "late" if document.late else "submitted"
            else:
                status = "missing"
            rows.append(
                SubmissionRow(
                    team=team,
                    config=config,
                    status=status,
                    deadline=(document.deadline if document else None) or config.default_deadline,
                    handed_in_at=document.submitted_at if document else None,
                )
            )
    return rows


def filter_rows(rows, *, leagues=(), item=None, required_only=False, query="", status=None):
    """The rows left by the page's filters (the status chip is applied last, so the chip counts
    show what each status would leave of the other filters)."""
    query = (query or "").strip().lower()
    out = [
        r
        for r in rows
        if (not leagues or r.team.league_id in leagues)
        and (item is None or r.config.name == item)
        and (not required_only or r.config.requirement == Document.Requirement.REQUIRED)
        and (not query or query in r.team.name.lower())
    ]
    return out, ([r for r in out if r.status == status] if status else out)


class SubmissionsView(CapabilityRequiredMixin, TemplateView):
    required_caps = Cap.DOCS_CONFIGURE
    capability_sport = Sport.SOCCER
    template_name = "documents/submissions.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        get = self.request.GET
        mine = set(
            leagues_for(
                self.request.user, self.tournament, Cap.DOCS_CONFIGURE, League.Type.SOCCER
            ).values_list("pk", flat=True)
        )
        rows = [r for r in submission_rows(self.tournament) if r.team.league_id in mine]
        league_ids = {int(v) for v in get.getlist("league") if v.isdigit()}
        status = get.get("status") if get.get("status") in dict(STATUSES) else None
        item = get.get("item") or None
        base, shown = filter_rows(
            rows,
            leagues=league_ids,
            item=item,
            required_only=bool(get.get("required")),
            query=get.get("q", ""),
            status=status,
        )
        leagues = sorted({r.team.league for r in rows}, key=lambda lg: (lg.order, lg.name))
        from documents.hub import materials_tabs

        ctx.update(
            {
                "tournament": self.tournament,
                "tabs": materials_tabs(self.tournament, "submissions"),
                "rows": shown,
                "chips": [
                    {
                        "key": key,
                        "label": label,
                        "count": sum(1 for r in base if r.status == key),
                        "on": status == key,
                    }
                    for key, label in STATUSES
                ],
                "total": len(base),
                "status": status or "",
                "leagues": leagues,
                "selected_leagues": league_ids,
                "item_names": sorted({r.config.name for r in rows}),
                "item": item or "",
                "required": bool(get.get("required")),
                "q": get.get("q", ""),
            }
        )
        return ctx
