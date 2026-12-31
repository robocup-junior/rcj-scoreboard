"""A region's bylaws: the text in force, its history, the draft, and proposing it to the board."""

from django.contrib import messages
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect
from django.utils import timezone
from django.views.generic import TemplateView, View
from django.views.generic.edit import FormView

from core.concurrency import Stale, check_token, token_for
from regional import access
from regional.ballot import service
from regional.bylaws import drafts, template
from regional.forms.bylaws import BylawsDraftForm
from regional.models import BylawsVersion
from regional.views.base import AtomicPostMixin, RegionMixin


class BylawsView(RegionMixin, TemplateView):
    """The bylaws in force; with ``?draft=1`` the draft's text alone, to print it."""

    need = access.PUBLIC
    template_name = "regional/bylaws.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        region = self.region
        settings, version = template.in_force(region)
        may_draft = self.standing.insider and region.may_hold_elections
        rows = region.bylaws.select_related("proposed_by", "motion")
        if not may_draft:
            rows = rows.exclude(state=BylawsVersion.State.DRAFT)
        versions = list(rows)
        names = {member.user_id: member.name for member in region.members.select_related("user")}
        for row in versions:
            # Only a site admin proposes without a profile here; the page is public, so it
            # never shows the account's e-mail.
            row.proposer_name = names.get(row.proposed_by_id) or "A site admin"
        states = {row.state: row for row in versions}
        draft = states.get(BylawsVersion.State.DRAFT)
        if draft:
            draft.token = token_for(draft)
            ctx["draft_changes"] = drafts.changes(draft)
        ctx["draft"] = draft
        ctx["draft_only"] = bool(draft) and "draft" in self.request.GET
        ctx["version"] = version
        ctx["text"] = (
            template.text_in_force(version) if version else template.render(region, settings)
        )
        ctx["settings"] = template.described(region, settings)
        ctx["versions"] = versions
        ctx["can_start"] = may_draft and not draft and BylawsVersion.State.PROPOSED not in states
        return ctx


class MayDraftMixin(RegionMixin):
    """For people who may propose a change: insiders of a region that may hold votes."""

    need = access.INSIDER

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated:
            region, _standing = access.region_for(request.user, kwargs["slug"], self.need)
            if not region.may_hold_elections:
                raise Http404
        return super().dispatch(request, *args, **kwargs)


class DraftView(MayDraftMixin, AtomicPostMixin, FormView):
    """Starts the region's draft or opens the one there is, saves it, and proposes it. Nothing
    else changes the bylaws: an adopted version is never edited."""

    template_name = "regional/bylaws_propose.html"
    form_class = BylawsDraftForm

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "region": self.region, "user": self.request.user}

    def get_context_data(self, **kwargs):
        return super().get_context_data(generated=template.GENERATED_ARTICLES, **kwargs)

    def form_valid(self, form):
        draft = form.save_draft()
        if draft is None:
            return self.form_invalid(form)
        if form.action == "propose":
            return _called(self.request, drafts.propose(draft, self.request.user))
        messages.success(self.request, "Draft saved. It is not in force.")
        if form.action == "generated":
            return redirect("regional:bylaws_propose", slug=self.region.slug)
        return redirect("regional:bylaws", slug=self.region.slug)


def _called(request, motion):
    messages.success(
        request,
        "Change proposed. The bylaws stay as they are until the Board has voted "
        "and the motion has passed.",
    )
    return redirect("regional:election", slug=motion.region.slug, pk=motion.pk)


class DraftActionView(MayDraftMixin, View):
    """A button on the draft: ``act`` runs on the locked draft, if it is as the page showed it."""

    http_method_names = ["post"]

    def post(self, request, *args, **kwargs):
        self.response = redirect("regional:bylaws", slug=self.region.slug)
        try:
            with transaction.atomic():
                draft = drafts.draft_of(self.region, lock=True)
                if draft is None:
                    raise Http404
                check_token(draft, request.POST.get("token"))
                self.act(draft)
        except Stale as stale:
            messages.error(request, str(stale))
        except service.Refused as refusal:
            messages.error(request, refusal.message)
        return self.response


class SentView(DraftActionView):
    def act(self, draft):
        draft.feedback_sent_on = timezone.localdate()
        draft.save()


class CallView(DraftActionView):
    def act(self, draft):
        self.response = _called(self.request, drafts.propose(draft, self.request.user))


class DiscardView(DraftActionView):
    def act(self, draft):
        draft.delete()
        messages.success(self.request, "Draft discarded.")
