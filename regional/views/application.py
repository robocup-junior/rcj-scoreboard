"""The application to the Federation: what the procedure asks for, and the page to print.

The one page that waits for a site admin's check: until the region is checked it shows the
list of what is asked for and nothing of the application itself.
"""

from django.http import Http404
from django.urls import reverse
from django.utils import timezone
from django.views.generic import TemplateView

from regional import access, board, founding, leagues
from regional.bylaws import template
from regional.models import INSTITUTIONS_NEEDED, Region, Seat
from regional.views.base import RegionMixin
from regional.views.committee import founders

FEDERATION_EMAIL = "office@robocup.org"


def _checklist(region: Region, seats: list[Seat], institutions) -> list[dict]:
    """What the Federation's procedure (v1.2) asks for and whether the region has it, after
    the one thing this site asks first: the check by a site admin."""

    def missing_reps(branch):
        return [
            leagues.league_name(key) for key in founding.leagues_without_rep(region, seats, branch)
        ]

    def item(label, ok, detail=""):
        return {"label": label, "ok": ok, "detail": detail}

    with_letter = sum(1 for institution in institutions if institution.has_letter)
    items = [
        item(
            "Check by a site admin",
            region.is_checked,
            "A site admin checks the region before it can send its application. Elections do "
            "not wait for the check.",
        ),
        item(
            f"At least {INSTITUTIONS_NEEDED} institutions with a letter of intent",
            with_letter >= INSTITUTIONS_NEEDED,
            f"{with_letter} so far",
        ),
    ]
    found = board.branches(region)
    for branch, label in (
        (leagues.JUNIOR, "One representative for each Junior league the region runs"),
        (leagues.MAJOR, "At least one representative for each Major league the region runs"),
    ):
        if branch in found:
            missing = missing_reps(branch)
            items.append(item(label, not missing, "Missing: " + ", ".join(missing)))
    chairs = {seat.branch for seat in seats if seat.role == Seat.Role.CHAIR}
    for branch in found:
        name = leagues.BRANCH_NAMES[branch]
        items.append(item(f"A chair for {name}", branch in chairs, "Not elected yet"))
    items.append(item("A link to the region's website", bool(region.website), "Not entered yet"))
    return items


class ApplicationView(RegionMixin, TemplateView):
    """The application to the RoboCup Federation, to print and send by the chair's own mail.
    Nothing is sent from here."""

    need = access.INSIDER
    template_name = "regional/application.html"

    def get_context_data(self, **kwargs):
        # A region added with its committee is accredited already and applies for nothing.
        if not founding.founded_here(self.region):
            raise Http404
        ctx = super().get_context_data(**kwargs)
        region = self.region
        seats = board.current_seats(region)
        institutions = list(region.institutions.all())
        ctx.update(
            checklist=_checklist(region, seats, institutions),
            may_apply=region.is_checked,
            today=timezone.localdate(),
        )
        if not region.is_checked:
            return ctx
        reps = [seat for seat in seats if seat.role == Seat.Role.LEAGUE_REP]
        teams: dict[str, list] = {}
        for team in region.teams.filter(confirmed_at__isnull=False).select_related("institution"):
            teams.setdefault(team.league_name, []).append(team)
        _, version = template.in_force(region)
        # The bylaws page is public for a checked region, so the application gives its address.
        bylaws_url = self.request.build_absolute_uri(
            reverse("regional:bylaws", kwargs={"slug": region.slug})
        )
        chairs = [seat.member.name for seat in seats if seat.role == Seat.Role.CHAIR]
        ctx.update(
            seats=seats,
            founders=[] if seats else founders(region),
            junior_reps=[seat for seat in reps if seat.branch == leagues.JUNIOR],
            major_seats=[
                seat
                for seat in seats
                if seat.branch == leagues.MAJOR and seat.role != Seat.Role.CHAIR
            ],
            branch_names=[leagues.BRANCH_NAMES[branch] for branch in board.branches(region)],
            institutions=institutions,
            teams=list(teams.items()),
            answers=[
                ("Previous contact with RoboCup", region.previous_contact),
                ("Motivation", region.motivation),
                ("Organizational affiliation", region.organizational_affiliation),
                ("Institutional support", region.institutional_support),
                ("Participants", region.participants),
            ],
            bylaws_version=version,
            bylaws_url=bylaws_url,
            email_to=FEDERATION_EMAIL,
            email_subjects=[
                (f"[Regional Committee] Application {region.name}", "as robocup.org asks"),
                (f"Accreditation request: {region.name}", "as the procedure v1.2 asks"),
            ],
            email_body=_email_body(region, bylaws_url, chairs),
        )
        return ctx


def _email_body(region: Region, bylaws_url: str, chairs: list[str]) -> str:
    countries = ", ".join(region.country_names)
    lines = [
        "Dear RoboCup Federation,",
        "",
        f"we ask for the accreditation of a Regional Committee for {region.name} ({countries}).",
        "",
        "The application and our bylaws are attached as PDFs. The application names the Board "
        "and the league representatives, the institutions that support the region with their "
        "letters of intent, the active teams, and our answers to the questions of the "
        "procedure.",
    ]
    if bylaws_url or region.website:
        lines.append("")
    if bylaws_url:
        lines.append(f"Bylaws: {bylaws_url}")
    if region.website:
        lines.append(f"Website: {region.website}")
    lines += ["", "Kind regards,", " and ".join(chairs) or "[name of the chair]"]
    return "\n".join(lines)
