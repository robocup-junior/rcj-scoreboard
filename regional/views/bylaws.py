"""A region's bylaws: the text in force, its history, and proposing a change to the board."""

from django.contrib import messages
from django.http import Http404
from django.shortcuts import redirect
from django.views.generic import TemplateView
from django.views.generic.edit import FormView

from regional import access
from regional.bylaws import template
from regional.forms.bylaws import BylawsProposalForm
from regional.models import BylawsVersion
from regional.views.base import RegionMixin


class BylawsView(RegionMixin, TemplateView):
    need = access.PUBLIC
    template_name = "regional/bylaws.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        region = self.region
        settings, version = template.in_force(region)
        versions = list(region.bylaws.select_related("proposed_by", "motion"))
        names = {member.user_id: member.name for member in region.members.select_related("user")}
        for row in versions:
            # Only a site admin proposes without a profile here; the page is public, so it
            # never shows the account's e-mail.
            row.proposer_name = names.get(row.proposed_by_id) or "A site admin"
        ctx["version"] = version
        ctx["text"] = (
            template.text_in_force(version) if version else template.render(region, settings)
        )
        ctx["settings"] = template.described(region, settings)
        ctx["versions"] = versions
        ctx["can_propose"] = (
            self.standing.insider
            and region.may_hold_elections
            and not any(row.state == BylawsVersion.State.PROPOSED for row in versions)
        )
        return ctx


class ProposeView(RegionMixin, FormView):
    """Proposes new settings and calls the motion that decides them. Nothing else changes the
    bylaws: an adopted version is never edited."""

    need = access.INSIDER
    template_name = "regional/bylaws_propose.html"
    form_class = BylawsProposalForm

    def get_form_kwargs(self):
        # Every request builds the form, so this is where a region not yet checked is turned away.
        if not self.region.may_hold_elections:
            raise Http404
        return {**super().get_form_kwargs(), "region": self.region}

    def form_valid(self, form):
        motion = form.save(self.request.user)
        if motion is None:
            return self.form_invalid(form)
        messages.success(
            self.request,
            "Change proposed. The bylaws stay as they are until the Board has voted "
            "and the motion has passed.",
        )
        return redirect("regional:election", slug=self.region.slug, pk=motion.pk)
