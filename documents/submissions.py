"""The hand-in filter page (P-M7, MAT-10 a, MAT-11 a): one row per team and document, missing
ones included, with status chips, filters and a way to mail the ticked teams. Nothing is sent
from the page: "Mail the selected teams" opens the mail compose page with those teams ticked."""

from dataclasses import dataclass

from django.views.generic import TemplateView

from core.mixins import CapabilityRequiredMixin
from core.models import League, Team
from core.picklists import league_filter_groups
from core.roles import Cap
from documents.models import Document, Review, Submission
from documents.review import review_path
from documents.scope import leagues_for

STATUSES = (
    ("missing", "Missing"),
    ("submitted", "Handed in"),
    ("late", "Handed in late"),
    ("reviewed", "Reviewed"),
)


@dataclass
class SubmissionRow:
    team: Team
    config: Document
    status: str
    deadline: object
    handed_in_at: object
    review_url: str | None = None


def teams_of_item(config, teams_by_league, all_teams):
    """The teams that hand ``config`` in: its league's, or (a row with no league) every team of
    its sport, or every team for a document for everyone (P-M3)."""
    if config.league_id:
        return teams_by_league.get(config.league_id, [])
    return [t for t in all_teams if not config.sport or t.league.league_type == config.sport]


def submission_rows(tournament) -> list[SubmissionRow]:
    """Every (team, document) pair of the tournament for documents that are on: handed in,
    late, or missing. Documents with no league reach every team of their sport."""
    from django.db.models import F

    configs = list(
        Document.objects.on()
        .filter(tournament=tournament)
        .select_related("league")
        .order_by(F("league__order").asc(nulls_first=True), "league__name", "order", "id")
    )
    teams = {}
    all_teams = []
    for team in (
        Team.objects.filter(league__tournament=tournament).select_related("league").order_by("name")
    ):
        teams.setdefault(team.league_id, []).append(team)
        all_teams.append(team)
    documents = {
        (d.document_id, d.portal.team_id): d
        for d in Submission.objects.filter(document__in=configs).select_related("portal")
    }
    # "Reviewed": at least one reviewer has submitted their review of the hand-in.
    reviewed = set(
        Review.objects.filter(submission__document__in=configs, submitted_at__isnull=False)
        .values_list("submission_id", flat=True)
        .distinct()
    )
    rows = []
    for config in configs:
        for team in teams_of_item(config, teams, all_teams):
            document = documents.get((config.pk, team.pk))
            if document is not None and document.submitted_at:
                status = (
                    "reviewed"
                    if document.pk in reviewed
                    else "late"
                    if document.late
                    else "submitted"
                )
            else:
                status = "missing"
            rows.append(
                SubmissionRow(
                    team=team,
                    config=config,
                    status=status,
                    deadline=(document.deadline if document else None) or config.default_deadline,
                    handed_in_at=document.submitted_at if document else None,
                    review_url=review_path("status", tournament, config.league, item=config.pk)
                    if config.league_id
                    else None,
                )
            )
    return rows


def missing_items_by_team(tournament, names=None) -> dict[int, list[str]]:
    """``{team pk: [document names]}`` of the documents each team still has to hand in, for
    documents that are on. ``names`` narrows it to those names (blank: every document). A team
    that has handed in everything is a key with an empty list, so the caller can tell
    "complete" from "has no documents". Reads the same rows as the hand-in filter page."""
    wanted = set(names or ())
    out: dict[int, list[str]] = {}
    for row in submission_rows(tournament):
        missing = out.setdefault(row.team.pk, [])
        if row.status == "missing" and (not wanted or row.config.name in wanted):
            missing.append(row.config.name)
    return out


def handin_mail_status(league) -> dict:
    """What the hub says about a league's hand-in link mail, derived from the mails sent
    (``OutboundEmail`` of type hand-in link): when, to how many teams, and which teams were
    added since (they have no such mail yet)."""
    from core.mail_models import OutboundEmail

    rows = OutboundEmail.objects.filter(
        tournament_id=league.tournament_id,
        kind=OutboundEmail.Kind.HANDIN_LINK,
        team__league=league,
    ).exclude(status=OutboundEmail.Status.ERROR)
    sent_to = set(rows.values_list("team_id", flat=True))
    last = rows.order_by("-created_at").first()
    new = [
        pk for pk in league.teams.order_by("name").values_list("pk", flat=True) if pk not in sent_to
    ]
    return {
        "sent": bool(sent_to),
        "sent_at": last.created_at if last else None,
        "sent_count": len(sent_to),
        "new_teams": new,
    }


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
    template_name = "documents/submissions.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        get = self.request.GET
        sport = get.get("sport") if get.get("sport") in League.Type.values else ""
        mine = set(
            leagues_for(
                self.request.user, self.tournament, Cap.DOCS_CONFIGURE, sport or None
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
        leagues = list(
            leagues_for(
                self.request.user, self.tournament, Cap.DOCS_CONFIGURE, sport or None
            ).order_by("order", "name")
        )
        from documents.hub import documents_tabs

        ctx.update(
            {
                "tournament": self.tournament,
                "tabs": documents_tabs(self.tournament, "submissions", sport),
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
                "league_groups": league_filter_groups(leagues),
                "selected_leagues": sorted(league_ids & mine),
                "item_names": sorted({r.config.name for r in rows}),
                "item": item or "",
                "required": bool(get.get("required")),
                "q": get.get("q", ""),
            }
        )
        return ctx
