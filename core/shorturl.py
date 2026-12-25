"""Short links: ``/s/<code>/`` redirects anyone to a URL a site admin chose."""

import segno
from django.db.models import F
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.views.generic import ListView, View

from core.concurrency import ModelForm
from core.mixins import SiteAdminRequiredMixin
from core.models import ShortLink
from core.web.crud import RowDeleteView, RowEditView


class ShortLinkForm(ModelForm):
    class Meta:
        model = ShortLink
        fields = ["name", "code", "target_url"]


class ShortLinkListView(SiteAdminRequiredMixin, ListView):
    template_name = "shorturl/list.html"
    context_object_name = "links"
    queryset = ShortLink.objects.select_related("created_by")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        for link in context["links"]:
            link.short_url = self.request.build_absolute_uri(
                reverse("core:shortlink_redirect", args=[link.code])
            )
        return context


class ShortLinkQrView(SiteAdminRequiredMixin, View):
    """``GET /shortlinks/<pk>/qr.<png|svg>`` -- the link's QR code as a download, drawn like the
    join links' (segno, error level M, 4-module border, white background)."""

    def get(self, request, pk, fmt):
        link = get_object_or_404(ShortLink, pk=pk)
        qr = segno.make(
            request.build_absolute_uri(reverse("core:shortlink_redirect", args=[link.code])),
            error="m",
        )
        if fmt == "png":
            kind, kwargs = "image/png", {"scale": 10}
        elif fmt == "svg":
            kind, kwargs = "image/svg+xml", {"scale": 10}
        else:
            raise Http404
        response = HttpResponse(content_type=kind)
        qr.save(response, kind=fmt, border=4, light="#fff", **kwargs)
        response["Content-Disposition"] = f'attachment; filename="short-link-{link.code}.{fmt}"'
        return response


class _ShortLinkRow(SiteAdminRequiredMixin):
    tournament = None
    model = ShortLink
    noun = "short link"
    back = "core:shortlink_list"


class ShortLinkEditView(_ShortLinkRow, RowEditView):
    form_class = ShortLinkForm
    template_name = "shorturl/form.html"
    context_object_name = "short_link"
    integrity_error_field = "code"
    http_method_names = ["get", "post", "head", "options"]

    def save_row(self, form):
        if self.object is None:
            form.instance.created_by = self.request.user
        super().save_row(form)

    def saved_message(self, created):
        return "Short link created." if created else "Short link saved."


class ShortLinkDeleteView(_ShortLinkRow, RowDeleteView):
    """POST only: the list asks first."""

    http_method_names = ["post", "options"]

    def deleted_message(self):
        return "Short link deleted."


class ShortLinkRedirectView(View):
    """Public. The click is counted by one UPDATE, so concurrent clicks are never lost."""

    def get(self, request, code, *args, **kwargs):
        link = get_object_or_404(ShortLink, code=code)
        ShortLink.objects.filter(pk=link.pk).update(click_count=F("click_count") + 1)
        return redirect(link.target_url)
