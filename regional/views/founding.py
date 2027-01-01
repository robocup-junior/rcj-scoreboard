"""The founder path: the list of regions, starting one, its hub page, and the people in it."""

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect
from django.views import View
from django.views.generic import TemplateView
from django.views.generic.edit import FormView

from regional import access, board, founding, institutions, profiles
from regional.forms.founding import JoinForm, ProfileForm, RegionForm, StartForm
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
        for name in founding.ANSWER_FIELDS
    ]


class IndexView(TemplateView):
    """The list of regions. Everybody sees the accredited ones; signed in, also the regions
    being founded and one's own."""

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


class StartView(AtomicPostMixin, LoginRequiredMixin, FormView):
    template_name = "regional/start.html"
    form_class = StartForm

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "user": self.request.user}

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["steps"] = founding.steps_ahead()
        data = ctx["form"].data
        if data:
            # Looked up from the posted values, so the tick box stays while other fields fail.
            ctx["similar"] = founding.similar_regions(
                data.get("name", ""), data.getlist("countries")
            )
        return ctx

    def form_valid(self, form):
        region = form.save()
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
            # The public page: the board and the closed votes. The five answers, the
            # institutions and their letters, the founders and the people who asked to join
            # them stay with the region's own people.
            ctx["seats"] = board.current_seats(region)
            ctx["elections"] = region.elections.filter(state=Election.State.CLOSED)
            return ctx
        ctx["guide"] = founding.guide(region, standing)
        own = institutions.institutions_of(region, user)
        shown = institutions.with_admins(region.institutions.select_related("letter_signed_by"))
        teams = region.teams.select_related("institution", "mentor")
        if standing.insider:
            ctx["insider"] = True
        if standing.insider and founding.founded_here(region):
            members = region.members.select_related("user__regional_profile")
            ctx["founded_here"] = True
            ctx["founders"] = founding.with_backing(
                region, members.filter(founder=Member.Founder.YES)
            )
            ctx["asked"] = with_tokens(
                founding.with_backing(region, members.filter(founder=Member.Founder.ASKED))
            )
            ctx["answers"] = answers(region)
        if not standing.insider:
            shown = shown.filter(pk__in=own)
            ctx["to_confirm"] = with_confirm(
                teams.filter(institution__in=own, confirmed_at__isnull=True), user
            )
            teams = teams.filter(mentor=user)
        ctx["institutions"] = with_admins(shown, user)
        ctx["teams"] = with_confirm(teams, user)
        ctx["elections"] = region.elections.all()
        if standing.member:
            ctx["you"] = with_tokens([standing.member])[0]
        return ctx


class RegionEditView(AtomicPostMixin, RegionMixin, FormView):
    need = access.MANAGER
    template_name = "regional/edit.html"
    form_class = RegionForm

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "instance": self.region, "user": self.request.user}

    def form_valid(self, form):
        form.save()
        messages.success(self.request, f"Saved {self.region.name}.")
        return redirect("regional:region", slug=self.region.slug)


class JoinView(AtomicPostMixin, OpenRegionMixin, FormView):
    template_name = "regional/join.html"
    form_class = JoinForm

    def get_form_kwargs(self):
        # Before the form is built, so neither the page nor a post gets further: a region
        # added with its committee has no founders to join; its board invites.
        if not founding.founded_here(self.region):
            raise Http404
        member = self.standing.member or Member(region=self.region, user=self.request.user)
        return {**super().get_form_kwargs(), "instance": member}

    def form_valid(self, form):
        # The member's own copy of the account, so the name the founders are told is the new one.
        profiles.save_person(form.instance.user, form.cleaned_data)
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


class ContactPublicView(RegionMixin, View):
    """Whether this region's public page shows the person's contact line: the one thing about
    a person that differs from region to region."""

    need = access.PARTICIPANT
    http_method_names = ["post"]

    def post(self, request, *args, **kwargs):
        member = self.standing.member
        if member is None:
            raise Http404
        shown = "contact_public" in request.POST

        def change(row):
            row.contact_public = shown
            row.save(update_fields=["contact_public", "updated_at"])

        if write_if_current(request, member, change):
            messages.success(
                request,
                "Your contact line is shown on the public page."
                if shown
                else "Your contact line is not shown on the public page.",
            )
        return redirect("regional:region", slug=self.region.slug)


class ProfileView(AtomicPostMixin, LoginRequiredMixin, FormView):
    """The account's one profile, whatever regions the person has a part in."""

    template_name = "regional/profile.html"
    form_class = ProfileForm

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "user": self.request.user}

    def form_valid(self, form):
        form.save()
        messages.success(self.request, "Profile saved.")
        return redirect("regional:profile")


def _picture_response(picture) -> FileResponse:
    response = FileResponse(
        picture.open("rb"),
        as_attachment=False,
        content_type=profiles.picture_content_type(picture),
    )
    response["X-Content-Type-Options"] = "nosniff"
    return response


class _OwnPictureMixin:
    """Loads ``self.picture``; a person without one has nothing at this address."""

    def dispatch(self, request, *args, **kwargs):
        profile = profiles.of(request.user)
        if profile is None or not profile.picture:
            raise Http404
        self.picture = profile.picture
        return super().dispatch(request, *args, **kwargs)


class ProfilePictureView(LoginRequiredMixin, _OwnPictureMixin, View):
    """The signed-in person's own picture, for their profile page."""

    http_method_names = ["get"]

    def get(self, request, *args, **kwargs):
        return _picture_response(self.picture)


class MemberPictureView(RegionMixin, View):
    """A person's picture as the region shows it; the file has no other address a page links
    to. People of the region see everybody's; the public sees those of people who sit or sat
    on the board or stand in an election."""

    need = access.PUBLIC
    http_method_names = ["get"]

    def get(self, request, *args, **kwargs):
        member = get_object_or_404(
            self.region.members.select_related("user__regional_profile"), pk=kwargs["pk"]
        )
        shown = self.standing.participant or member.seats.exists() or member.candidacies.exists()
        if not shown or not member.picture:
            raise Http404
        return _picture_response(member.picture)
