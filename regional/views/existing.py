"""Adding a region that already has a committee, for site admins."""

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect
from django.views.generic.edit import FormView

from regional.forms.existing import ExistingRegionForm


class AddRegionView(LoginRequiredMixin, FormView):
    template_name = "regional/add.html"
    form_class = ExistingRegionForm

    def dispatch(self, request, *args, **kwargs):
        # A 403 as on the scoreboard's other pages for site admins: the page is no region's,
        # so the answer confirms nothing about one.
        if request.user.is_authenticated and not request.user.is_superuser:
            raise PermissionDenied
        return super().dispatch(request, *args, **kwargs)

    def form_valid(self, form):
        region = form.save(self.request.user)
        if region is None:
            return self.form_invalid(form)
        messages.success(self.request, f"{region.name} was added. An invitation went to the chair.")
        return redirect("regional:region", slug=region.slug)
