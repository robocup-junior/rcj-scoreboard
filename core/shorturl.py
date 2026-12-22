"""Short URL redirect service -- a global (not tournament-scoped)
superuser-only admin utility.

Source: ``rcj-rescue-cms-1/models/shortURL.js`` (43 lines) -- a
``shortURL`` schema of ``name``/``shorted``/``transfer``, with a
``pre('save', ...)`` hook that rejects a duplicate ``shorted`` value on
insert (models/shortURL.js:15-33). ``rcj-rescue-cms-1/routes/shortURL.js``
(42 lines) mounts a public ``GET /:name`` -> ``res.redirect(data.transfer)``
or a 404 view on miss (app.js:215 mounts it at ``/s``). Admin CRUD lives
in ``rcj-rescue-cms-1/routes/api/shortURL.js`` (102 lines), mounted at
``/api/short`` behind ``pass.ensureSuperApi`` (app.js:191) -- the site's
top-level ``superDuperAdmin`` flag (config/pass.js:110-115), i.e. no
per-tournament role applies; this maps 1:1 to Django's
``request.user.is_superuser``.

Model + views are co-located here (not split into ``core/models/`` +
a separate views module) per the file-layout convention this codebase's
per-feature slices use (``core/mail/models.py`` beside its view modules,
split for a *large* feature; ``documents/cabinet.py`` etc. combine model +
views + forms in one file -- short links are the
latter). Only a bare bottom-import lands in ``core/models/__init__.py`` so
Django's migration autodetector sees ``ShortLink``.

**Improvement over the source**: ``click_count`` tracks redirect hits.
The source stores no usage stats for a short link at all.
"""

import segno
from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin
from django.contrib.messages.views import SuccessMessageMixin
from django.core.validators import validate_slug
from django.db import models, transaction
from django.db.models import F
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse, reverse_lazy
from django.views.generic import CreateView, ListView, UpdateView, View

from core.concurrency import ModelForm
from core.mixins import SiteAdminDenied
from core.web.crud import FailedSaveStatusMixin


class ShortLink(models.Model):
    """One redirect rule: ``/s/<code>/`` -> ``target_url``.

    Field-for-field mirror of the source's ``shortURL`` schema
    (``name``/``shorted``/``transfer`` -> ``name``/``code``/``target_url``),
    plus bookkeeping the source lacks (``created_by``, ``created_at``,
    ``click_count``). Global uniqueness of ``code`` was enforced in the
    source with a pre-save existence query (models/shortURL.js:15-33,
    itself racy under concurrent inserts); Django's ``unique=True``
    enforces it at the DB level instead, and ``unique=True`` already
    gets ShortLink.objects a covering index on ``code`` -- no separate
    ``db_index=True`` needed.

    There is no "disabled"/soft-delete flag, matching the source (a row
    either exists and redirects, or does not exist and 404s) -- deleting
    a ``ShortLink`` is the only way to retire a code.
    """

    name = models.CharField(max_length=200, help_text="Internal label -- never shown to visitors.")
    code = models.CharField(
        max_length=64,
        unique=True,
        validators=[validate_slug],
        help_text="Letters, numbers, hyphens and underscores only. Public URL will be /s/<code>/.",
    )
    target_url = models.URLField(max_length=2000)
    created_by = models.ForeignKey(
        "core.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    click_count = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["name", "id"]

    def __str__(self):
        return f"{self.name} (/s/{self.code}/)"


class ShortLinkForm(ModelForm):
    """Create/edit form. Uniqueness of ``code`` is validated the normal
    ModelForm way (``instance.validate_unique()`` inside ``full_clean()``
    during ``is_valid()``) -- a duplicate surfaces as a field error on
    re-render, never a raw ``IntegrityError``/500."""

    class Meta:
        model = ShortLink
        fields = ["name", "code", "target_url"]


class SiteAdminRequiredMixin(LoginRequiredMixin, UserPassesTestMixin):
    """Login + ``request.user.is_superuser``, the Django equivalent of
    the source's ``ensureSuperApi``/``ensureAdmin`` gate (config/pass.js:
    83-118). This is a site-wide tool with no tournament in scope, so
    none of ``core.mixins``' tournament-scoped mixins
    (``TournamentScopedMixin``/``CapabilityRequiredMixin``/...) apply, and
    ``TournamentMembership.Role`` (HOST only) is irrelevant here.

    MRO note: ``LoginRequiredMixin`` runs first (anonymous -> redirect
    to login), then ``UserPassesTestMixin.test_func`` (authenticated
    non-superuser -> ``PermissionDenied``/403) -- both inherit the same
    ``AccessMixin.handle_no_permission`` dispatch-on-auth-state logic,
    so this composition alone yields the anon-redirect / non-admin-403
    split without any custom dispatch override.
    """

    denied_message = "Only site admins can manage short links."

    def test_func(self):
        return self.request.user.is_superuser

    def handle_no_permission(self):
        if self.request.user.is_authenticated:
            raise SiteAdminDenied(self.denied_message)
        return super().handle_no_permission()


# ---------------------------------------------------------------------------
# Admin CRUD (superuser-only)
# ---------------------------------------------------------------------------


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


class _ShortLinkFormMixin(SiteAdminRequiredMixin, FailedSaveStatusMixin, SuccessMessageMixin):
    form_class = ShortLinkForm
    template_name = "shorturl/form.html"
    context_object_name = "short_link"
    success_url = reverse_lazy("core:shortlink_list")
    # CreateView/UpdateView also accept PUT; keep these pages GET/POST only.
    http_method_names = ["get", "post", "head", "options"]


class ShortLinkCreateView(_ShortLinkFormMixin, CreateView):
    success_message = "Short link created."

    def form_valid(self, form):
        form.instance.created_by = self.request.user
        return super().form_valid(form)


class ShortLinkEditView(_ShortLinkFormMixin, UpdateView):
    model = ShortLink
    success_message = "Short link saved."

    @transaction.atomic
    def post(self, request, *args, **kwargs):
        return super().post(request, *args, **kwargs)


class ShortLinkDeleteView(SiteAdminRequiredMixin, View):
    """POST-only one-click delete (mirrors ``MailTemplateDeleteView``'s
    action-button shape)."""

    http_method_names = ["post", "options"]

    def post(self, request, *args, **kwargs):
        link = get_object_or_404(ShortLink, pk=kwargs["pk"])
        link.delete()
        messages.success(request, "Short link deleted.")
        return redirect("core:shortlink_list")


# ---------------------------------------------------------------------------
# Public: redirect (unauthenticated -- matches the source's public router)
# ---------------------------------------------------------------------------


class ShortLinkRedirectView(View):
    """``GET /s/<code>/`` -> 302 to ``target_url``, or 404 if ``code``
    is unknown. No auth required -- source parity with
    ``rcj-rescue-cms-1/routes/shortURL.js``'s public router.

    ``click_count`` is bumped with a single atomic ``UPDATE ... SET
    click_count = click_count + 1`` (an ``F()`` expression, not a
    read-modify-write on the fetched instance) so concurrent redirects
    of the same code never lose a count to a race -- the source tracks
    no click stats at all, so there is no prior behaviour to match here.
    """

    def get(self, request, code, *args, **kwargs):
        link = get_object_or_404(ShortLink, code=code)
        ShortLink.objects.filter(pk=link.pk).update(click_count=F("click_count") + 1)
        return redirect(link.target_url)
