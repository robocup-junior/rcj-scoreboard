"""The live list of the audience tree (P-C20): GET with the ticked values, JSON back."""

from django.http import JsonResponse
from django.views import View

from core import audience_choices
from core.mixins import CapabilityRequiredMixin
from core.roles import Cap


class AudiencePreviewView(CapabilityRequiredMixin, View):
    """``?audience=<value>&audience=<value>...`` (the encoding of ``core.audience``) answers
    ``{"lines": ["12 teams (23 members, 12 mentors)", ...], "included": ["r:5", "u:7"]}``: the
    "This will notify" lines and the people the ticked groups already reach. Writes nothing."""

    http_method_names = ["get", "options"]
    required_caps = Cap.SCHEDULE_VIEW

    def get(self, request, *args, **kwargs):
        values = request.GET.getlist("audience")[:2000]
        return JsonResponse(audience_choices.preview(self.tournament, values))
