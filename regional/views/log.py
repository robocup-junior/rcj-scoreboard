"""The log pages of a region and of an institution. Who reads them and what each line says is
``regional.log``'s to decide; these views only hand it the person who asks."""

from django.shortcuts import get_object_or_404
from django.views.generic import TemplateView

from regional import access
from regional.log import institution_log, region_log
from regional.views.base import OpenRegionMixin, RegionMixin


class RegionLogView(RegionMixin, TemplateView):
    need = access.INSIDER
    template_name = "regional/log.html"

    def get_context_data(self, **kwargs):
        log = region_log(self.region, self.request.user, self.standing)
        return super().get_context_data(log=log, **kwargs)


class InstitutionLogView(OpenRegionMixin, TemplateView):
    """Open to any signed-in person, as an institution admin need not have another part in
    the region; ``institution_log`` answers 404 to whoever may not read it."""

    template_name = "regional/institution_log.html"

    def get_context_data(self, **kwargs):
        institution = get_object_or_404(self.region.institutions, pk=kwargs["pk"])
        log = institution_log(institution, self.request.user, self.standing)
        return super().get_context_data(institution=institution, log=log, **kwargs)
