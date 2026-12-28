"""A region's board, the Major members entered by hand, and the application to the Federation."""

import datetime

from django.contrib import messages
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.views import View
from django.views.generic import TemplateView
from django.views.generic.edit import FormView

from regional import access, board, leagues
from regional.bylaws import template
from regional.forms.committee import SeatByHandForm
from regional.models import INSTITUTIONS_NEEDED, Member, Region, Seat
from regional.views.base import RegionMixin

FEDERATION_EMAIL = "office@robocup.org"


def _by_branch(seats) -> list[tuple[str, list[Seat]]]:
    return [
        (name, found)
        for branch, name in leagues.BRANCH_NAMES.items()
        if (found := [seat for seat in seats if seat.branch == branch])
    ]


def _founders(region: Region) -> list[Member]:
    return list(region.members.filter(founder=Member.Founder.YES).select_related("user"))


class CommitteeView(RegionMixin, TemplateView):
    need = access.PUBLIC
    template_name = "regional/committee.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        today = timezone.localdate()
        seats = list(self.region.seats.select_related("member__user", "election"))
        current = [seat for seat in seats if seat.is_current(today)]
        ctx["branches"] = _by_branch(current)
        ctx["upcoming"] = [seat for seat in seats if seat.starts_on > today]
        ctx["ended"] = [seat for seat in seats if seat.last_day < today]
        ctx["has_seats"] = bool(seats)
        # Before the first seat the founders act as the board; only people of the region see it.
        ctx["founders"] = _founders(self.region) if not seats and self.standing.participant else []
        ctx["show_contact"] = self.standing.insider
        return ctx


class SeatAddView(RegionMixin, FormView):
    need = access.MANAGER
    template_name = "regional/seat_form.html"
    form_class = SeatByHandForm

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "region": self.region}

    def get_context_data(self, **kwargs):
        settings, _ = template.in_force(self.region)
        return super().get_context_data(rep_term_years=settings["rep_term_years"], **kwargs)

    def form_valid(self, form):
        seat = form.save()
        messages.success(self.request, f"Added {seat.member.name} to the board: {seat.title}.")
        return redirect("regional:committee", slug=self.region.slug)


class SeatEndView(RegionMixin, View):
    """Ends the term of a board member entered by hand: yesterday was its last day, so the
    person is off the board at once. A term that has not started is removed, so it never
    starts. Elected seats end with their term or with the next election, never here.

    The form says which of the two the manager confirmed (``action``). A term can start
    between drawing the page and the click, and "Remove" must not then end a running term."""

    need = access.MANAGER
    http_method_names = ["post"]

    def post(self, request, *args, **kwargs):
        seat = get_object_or_404(
            Seat.objects.select_related("member"), pk=kwargs["pk"], region=self.region
        )
        if not seat.by_hand:
            raise Http404
        action = request.POST.get("action")
        today = timezone.localdate()
        name = seat.member.name
        if action == "remove" and seat.starts_on > today:
            seat.delete()
            messages.success(
                request, f"Removed the term of {name} ({seat.title}) before it started."
            )
        elif action == "remove":
            messages.error(
                request,
                f"The term of {name} has started, so it was not removed. End the term instead.",
            )
        elif action == "end" and seat.is_current(today):
            seat.left_on = today - datetime.timedelta(days=1)
            seat.save(update_fields=["left_on"])
            messages.success(request, f"Ended the term of {name} ({seat.title}).")
        else:
            messages.info(request, f"The term of {name} is not running. Nothing was changed.")
        return redirect("regional:committee", slug=self.region.slug)


def _checklist(region: Region, seats: list[Seat], institutions) -> list[dict]:
    """What the Federation's procedure (v1.2) asks for, and whether the region has it."""

    def missing_reps(branch):
        held = {seat.league for seat in seats if seat.role == Seat.Role.LEAGUE_REP}
        return [
            leagues.league_name(key)
            for key in region.leagues
            if leagues.branch_of(key) == branch and key not in held
        ]

    def item(label, ok, detail=""):
        return {"label": label, "ok": ok, "detail": detail}

    with_letter = sum(1 for institution in institutions if institution.has_letter)
    items = [
        item(
            f"At least {INSTITUTIONS_NEEDED} institutions with a letter of intent",
            with_letter >= INSTITUTIONS_NEEDED,
            f"{with_letter} so far",
        )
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
        ctx = super().get_context_data(**kwargs)
        region = self.region
        seats = board.current_seats(region)
        institutions = list(region.institutions.all())
        reps = [seat for seat in seats if seat.role == Seat.Role.LEAGUE_REP]
        teams: dict[str, list] = {}
        for team in region.teams.filter(confirmed_at__isnull=False).select_related("institution"):
            teams.setdefault(team.league_name, []).append(team)
        _, version = template.in_force(region)
        # Outside the region nobody can open the bylaws page before the accreditation, so until
        # then the bylaws travel as a PDF and no address is given.
        bylaws_url = (
            self.request.build_absolute_uri(
                reverse("regional:bylaws", kwargs={"slug": region.slug})
            )
            if region.is_public
            else ""
        )
        chairs = [seat.member.name for seat in seats if seat.role == Seat.Role.CHAIR]
        ctx.update(
            checklist=_checklist(region, seats, institutions),
            seats=seats,
            founders=[] if seats else _founders(region),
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
            today=timezone.localdate(),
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
