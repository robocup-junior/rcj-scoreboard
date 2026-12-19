"""The What's new page: the current changelog from ``CHANGELOG.md``."""

from django.contrib.auth.mixins import LoginRequiredMixin
from django.views.generic import TemplateView

from core.changelog.loader import get_releases


class WhatsNewView(LoginRequiredMixin, TemplateView):
    template_name = "changelog/index.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["releases"] = get_releases()
        return ctx
