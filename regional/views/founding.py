"""The founder path: the list of regions, starting one, its hub page, and the people in it."""

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect
from django.views import View
from django.views.generic import TemplateView
from django.views.generic.edit import FormView

from regional import access, board, founding, institutions
from regional.forms.founding import ProfileForm, RegionForm, StartForm, profile_values
from regional.models import Election, Member, Region
from regional.views.base import (
    AtomicPostMixin,
    OpenRegionMixin,
    RegionMixin,
    with_tokens,
    write_if_current,
)
from regional.views.institutions import with_admins
from regional.views.teams import with_confirm


def answers(region: Region) -> list[tuple[str, str]]:
    """The founders' five answers, each under the question as the form asks it."""
    return [
        (RegionForm.base_fields[name].label, getattr(region, name))
        for name in founding.REGION_FIELDS[4:]
    ]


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
        own = institutions.institutions_of(region, user)
        shown = institutions.with_admins(region.institutions.select_related("letter_signed_by"))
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
            shown = shown.filter(pk__in=own)
            ctx["to_confirm"] = with_confirm(
                teams.filter(institution__in=own, confirmed_at__isnull=True), user
            )
            teams = teams.filter(mentor=user)
        ctx["institutions"] = with_admins(shown, user)
        ctx["teams"] = with_confirm(teams, user)
        ctx["elections"] = region.elections.all()
        return ctx


class RegionEditView(AtomicPostMixin, RegionMixin, FormView):
    need = access.MANAGER
    template_name = "regional/edit.html"
    form_class = RegionForm

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "instance": self.region}

    def form_valid(self, form):
        form.save()
        messages.success(self.request, f"Saved {self.region.name}.")
        return redirect("regional:region", slug=self.region.slug)


class JoinView(AtomicPostMixin, OpenRegionMixin, FormView):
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


class ProfileView(AtomicPostMixin, RegionMixin, FormView):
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
