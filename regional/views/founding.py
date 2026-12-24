"""The founder path: the list of regions, starting one, its hub page, and what people add to it
(profiles, institutions, letters of intent, teams)."""

from functools import cached_property
from pathlib import PurePath

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib.auth.views import redirect_to_login
from django.db import transaction
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect
from django.views import View
from django.views.generic import TemplateView
from django.views.generic.edit import FormView

from core.concurrency import Stale, check_token, token_for
from core.storage import delete_storage_file_on_commit
from regional import access, board, founding
from regional.forms.founding import (
    SCAN_TYPES,
    InstitutionForm,
    LetterForm,
    ProfileForm,
    RegionForm,
    ScanForm,
    StartForm,
    TeamForm,
    profile_values,
)
from regional.models import Election, Institution, Member, Region, StandInTeam
from regional.views.base import RegionMixin


def answers(region: Region) -> list[tuple[str, str]]:
    """The founders' five answers, each under the question as the form asks it."""
    return [
        (RegionForm.base_fields[name].label, getattr(region, name))
        for name in founding.REGION_FIELDS[4:]
    ]


def with_tokens(rows) -> list:
    """The rows, each carrying the ``token`` its action buttons post back."""
    rows = list(rows)
    for row in rows:
        row.token = token_for(row)
    return rows


def write_if_current(request, obj, change) -> bool:
    """Run ``change`` on the locked row unless it was saved since the page was shown; the
    person is then told and nothing is written."""
    try:
        with transaction.atomic():
            current = type(obj).objects.select_for_update().get(pk=obj.pk)
            check_token(current, request.POST.get("token"))
            change(current)
    except Stale as exc:
        messages.error(request, str(exc))
        return False
    return True


class _AtomicPostMixin:
    """Validates and saves in one transaction, so a form's token is checked under a lock."""

    def post(self, request, *args, **kwargs):
        with transaction.atomic():
            return super().post(request, *args, **kwargs)


class _OpenRegionMixin:
    """A page any signed-in person may use on a region that was not declined."""

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        self.region = get_object_or_404(
            Region.objects.exclude(state=Region.State.DECLINED), slug=kwargs["slug"]
        )
        self.standing = access.standing(self.region, request.user)
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        return super().get_context_data(region=self.region, standing=self.standing, **kwargs)


class IndexView(TemplateView):
    template_name = "regional/index.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        user = self.request.user
        ctx["accredited"] = Region.objects.filter(state=Region.State.ACCREDITED)
        if user.is_authenticated:
            mine = list(founding.regions_of(user))
            ctx["mine"] = mine
            ctx["forming"] = Region.objects.filter(state__in=founding.FORMING).exclude(
                pk__in=[region.pk for region in mine]
            )
        return ctx


class StartView(LoginRequiredMixin, FormView):
    template_name = "regional/start.html"
    form_class = StartForm

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        data = ctx["form"].data
        if data:
            # Looked up from the posted values, so the tick box stays while other fields fail.
            ctx["similar"] = founding.similar_regions(
                data.get("name", ""), data.getlist("countries")
            )
        return ctx

    def form_valid(self, form):
        cleaned = form.cleaned_data
        if not cleaned["separate"] and founding.similar_regions(
            cleaned["name"], cleaned["countries"]
        ):
            form.add_error(
                None,
                "A region with this name or in one of these countries is already being "
                "founded. Ask to join it, or tick the box to start a separate region.",
            )
            return self.form_invalid(form)
        region = founding.start_region(
            self.request.user,
            region={name: cleaned[name] for name in founding.REGION_FIELDS},
            profile=profile_values(cleaned),
        )
        messages.success(
            self.request,
            f"{region.name} is started. Next, register the institutions that back it.",
        )
        return redirect("regional:region", slug=region.slug)


class RegionView(RegionMixin, TemplateView):
    """The region's hub: the public page, a participant's own things, or the workspace."""

    need = access.PUBLIC
    template_name = "regional/region.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        region, standing, user = self.region, self.standing, self.request.user
        if not standing.participant:
            ctx["seats"] = board.current_seats(region)
            ctx["elections"] = region.elections.filter(state=Election.State.CLOSED)
            return ctx
        institutions = region.institutions.select_related("account", "letter_signed_by")
        teams = region.teams.select_related("institution", "mentor")
        if standing.insider:
            members = region.members.select_related("user")
            ctx["insider"] = True
            ctx["missing"] = (
                region.missing_for_admission() if region.state == Region.State.FOUNDING else []
            )
            ctx["founders"] = members.filter(founder=Member.Founder.YES)
            ctx["asked"] = with_tokens(members.filter(founder=Member.Founder.ASKED))
            ctx["answers"] = answers(region)
        else:
            institutions = institutions.filter(account=user)
            ctx["to_confirm"] = teams.filter(institution__account=user, confirmed_at__isnull=True)
            teams = teams.filter(mentor=user)
        ctx["institutions"] = institutions
        ctx["teams"] = teams
        ctx["elections"] = region.elections.all()
        return ctx


class RegionEditView(_AtomicPostMixin, RegionMixin, FormView):
    need = access.MANAGER
    template_name = "regional/edit.html"
    form_class = RegionForm

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "instance": self.region}

    def form_valid(self, form):
        form.save()
        messages.success(self.request, f"Saved {self.region.name}.")
        return redirect("regional:region", slug=self.region.slug)


class JoinView(_AtomicPostMixin, _OpenRegionMixin, FormView):
    template_name = "regional/join.html"
    form_class = ProfileForm

    def get_form_kwargs(self):
        member = self.standing.member or Member(region=self.region, user=self.request.user)
        return {**super().get_form_kwargs(), "instance": member}

    def form_valid(self, form):
        if founding.ask_to_join(form.save(commit=False)):
            messages.success(
                self.request,
                f"The founders of {self.region.name} were asked. You are told here once one of "
                "them accepts.",
            )
        else:
            messages.success(self.request, "Profile saved. You are a founder already.")
        return redirect("regional:region", slug=self.region.slug)


class FounderAcceptView(RegionMixin, View):
    need = access.MANAGER
    http_method_names = ["post"]

    def post(self, request, *args, **kwargs):
        member = get_object_or_404(
            self.region.members, pk=kwargs["pk"], founder=Member.Founder.ASKED
        )
        if write_if_current(request, member, founding.accept_founder):
            messages.success(request, f"{member.name} is now a founder.")
        return redirect("regional:region", slug=self.region.slug)


class ProfileView(_AtomicPostMixin, RegionMixin, FormView):
    need = access.PARTICIPANT
    template_name = "regional/profile.html"
    form_class = ProfileForm

    def get_form_kwargs(self):
        if self.standing.member is None:
            raise Http404
        return {**super().get_form_kwargs(), "instance": self.standing.member}

    def form_valid(self, form):
        form.save()
        messages.success(self.request, "Profile saved.")
        return redirect("regional:region", slug=self.region.slug)


class InstitutionAddView(_OpenRegionMixin, FormView):
    template_name = "regional/institution_form.html"
    form_class = InstitutionForm

    def get_form_kwargs(self):
        return {
            **super().get_form_kwargs(),
            "region": self.region,
            "with_profile": self.standing.member is None,
        }

    def form_valid(self, form):
        user = self.request.user
        with transaction.atomic():
            institution = form.save(commit=False)
            institution.region = self.region
            institution.account = user
            institution.save()
            if self.standing.member is None:
                founding.ensure_member(self.region, user, profile_values(form.cleaned_data))
            founding.tell(
                founding.founder_users(self.region),
                f"{institution.name} was registered in {self.region.name}.",
                by=user,
            )
        messages.success(
            self.request,
            f"{institution.name} is registered. Sign its letter of intent now, or come back to "
            "it from the region's page.",
        )
        return redirect("regional:institution_letter", slug=self.region.slug, pk=institution.pk)


class LetterSignView(_AtomicPostMixin, FormView):
    """The letter of intent, signed in the tool by the institution's account and nobody else."""

    template_name = "regional/letter_form.html"
    form_class = LetterForm

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        self.institution = get_object_or_404(
            Institution.objects.select_related("region"),
            pk=kwargs["pk"],
            region__slug=kwargs["slug"],
            account=request.user,
        )
        return super().dispatch(request, *args, **kwargs)

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "instance": self.institution}

    def get_context_data(self, **kwargs):
        return super().get_context_data(
            region=self.institution.region, institution=self.institution, **kwargs
        )

    def form_valid(self, form):
        institution = form.save(commit=False)
        founding.sign_letter(institution, self.request.user)
        founding.tell(
            founding.founder_users(institution.region),
            f"{institution.name} signed its letter of intent.",
            by=self.request.user,
        )
        messages.success(self.request, f"The letter of {institution.name} is signed.")
        return redirect("regional:region", slug=institution.region.slug)


class _InstitutionMixin(RegionMixin):
    @cached_property
    def institution(self) -> Institution:
        return get_object_or_404(self.region.institutions, pk=self.kwargs["pk"])


class LetterScanUploadView(_InstitutionMixin, FormView):
    need = access.MANAGER
    template_name = "regional/letter_upload.html"
    form_class = ScanForm

    def get_initial(self):
        return {"token": token_for(self.institution)}

    def get_context_data(self, **kwargs):
        return super().get_context_data(institution=self.institution, **kwargs)

    def form_valid(self, form):
        try:
            with transaction.atomic():
                current = Institution.objects.select_for_update().get(pk=self.institution.pk)
                check_token(current, form.cleaned_data["token"])
                delete_storage_file_on_commit(current.letter_scan, "letter scan")
                current.letter_scan = form.cleaned_data["scan"]
                current.letter_scan_by = self.request.user
                current.save()
        except Stale as exc:
            form.add_error(None, str(exc))
            return self.form_invalid(form)
        messages.success(self.request, f"Uploaded the letter of {self.institution.name}.")
        return redirect("regional:region", slug=self.region.slug)


class LetterScanView(_InstitutionMixin, View):
    """Serves the scan to insiders and the institution's account; the file has no other
    address a page links to."""

    need = access.PARTICIPANT
    http_method_names = ["get"]

    def get(self, request, *args, **kwargs):
        institution = self.institution
        allowed = self.standing.insider or institution.account_id == request.user.pk
        if not allowed or not institution.letter_scan:
            raise Http404
        suffix = PurePath(institution.letter_scan.name).suffix.lower()
        response = FileResponse(
            institution.letter_scan.open("rb"),
            as_attachment=False,
            content_type=SCAN_TYPES.get(suffix, "application/octet-stream"),
        )
        response["X-Content-Type-Options"] = "nosniff"
        return response


class TeamAddView(_OpenRegionMixin, FormView):
    template_name = "regional/team_form.html"
    form_class = TeamForm

    def get_form_kwargs(self):
        return {
            **super().get_form_kwargs(),
            "region": self.region,
            "with_profile": self.standing.member is None,
        }

    def form_valid(self, form):
        user = self.request.user
        with transaction.atomic():
            team = form.save(commit=False)
            team.region = self.region
            team.mentor = user
            team.save()
            if self.standing.member is None:
                founding.ensure_member(self.region, user, profile_values(form.cleaned_data))
            founding.tell(
                [team.institution.account],
                f"{team.name} was registered as a team of {team.institution.name}. Confirm it "
                f"on the page of {self.region.name}.",
                by=user,
            )
        messages.success(
            self.request,
            f"{team.name} is registered. It counts once {team.institution.name} has confirmed it.",
        )
        return redirect("regional:region", slug=self.region.slug)


class TeamConfirmView(View):
    """The institution's account (or a site admin) says the team is theirs."""

    http_method_names = ["post"]

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        self.team = get_object_or_404(
            StandInTeam.objects.select_related("institution", "region", "mentor"),
            pk=kwargs["pk"],
            region__slug=kwargs["slug"],
        )
        if not founding.may_confirm_team(self.team, request.user):
            raise Http404
        return super().dispatch(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        team = self.team
        if not team.confirmed_at:
            founding.confirm_team(team, request.user)
            messages.success(request, f"Confirmed {team.name}.")
        return redirect("regional:region", slug=team.region.slug)
