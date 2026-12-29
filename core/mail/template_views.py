"""Host mail template manager: list, create, edit, delete and save-as views."""

from django.contrib import messages
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext as _
from django.views.generic import TemplateView, View

from core.forms.mail import MailTemplateForm
from core.mail.texts import ensure_mail_texts
from core.mail.views import _template_pool, template_groups
from core.mail.volunteer_texts import PURPOSES, ensure_volunteer_texts
from core.mixins import CapabilityRequiredMixin, NotGrantableDenied, TournamentLockedPostMixin
from core.models import MailTemplate
from core.people.models import Role
from core.richtext import sanitize_host_html
from core.roles import Cap

VOLUNTEER_PURPOSES = frozenset(PURPOSES)


class _MailTemplatesMixin(CapabilityRequiredMixin):
    """Templates carry no sport: any committee may use and manage every one of them."""

    required_caps = Cap.MAIL_TEMPLATES_MANAGE

    @property
    def edits_volunteer_texts(self) -> bool:
        """The volunteer application texts are for organizers and volunteer managers of the
        whole tournament to change; other template managers only read them."""
        caps = self.staff.caps()
        return Cap.TOURNAMENT_SETTINGS in caps or Cap.VOLUNTEERS_MANAGE in caps

    def guard_volunteer_text(self, purpose) -> None:
        if purpose in VOLUNTEER_PURPOSES and not self.edits_volunteer_texts:
            raise NotGrantableDenied(
                _("Only organizers and volunteer managers may edit these texts.")
            )


class MailTemplateListView(_MailTemplatesMixin, TemplateView):
    template_name = "mail/template_list.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        if not self.tournament.is_archived:
            # The volunteer texts are listed before the first mail of each goes out.
            ensure_volunteer_texts(self.tournament)
        ctx["groups"] = template_groups(self.tournament)
        ctx["templates"] = [t for g in ctx["groups"] for t in g["templates"]]
        for template in ctx["templates"]:
            # A volunteer text is sent by the application flow, never composed by hand.
            template.volunteer_text = template.purpose in VOLUNTEER_PURPOSES
            template.editable = not template.is_system and (
                not template.volunteer_text or self.edits_volunteer_texts
            )
        return ctx


class MailTemplateCreateView(_MailTemplatesMixin, TournamentLockedPostMixin, View):
    template_name = "mail/template_form.html"

    def _context(self, form):
        return {"tournament": self.tournament, "form": form, "mail_template": None}

    def get(self, request, *args, **kwargs):
        return render(request, self.template_name, self._context(MailTemplateForm()))

    def post(self, request, *args, **kwargs):
        form = MailTemplateForm(request.POST)
        if form.is_valid():
            template = form.save(commit=False)
            template.tournament = self.tournament
            template.is_system = False
            template.save()
            messages.success(request, _("Template created."))
            return redirect("tournament:mail_template_list", slug=self.tournament.slug)
        return render(request, self.template_name, self._context(form), status=400)


class SaveAsTemplateView(_MailTemplatesMixin, TournamentLockedPostMixin, View):
    """POST name + subject + body: a new template owned by the tournament, for the compose
    screen's "Save as template…" (P-M14b). Answers JSON (``id``, ``name``) when the caller asks
    for it, otherwise goes back to the template list. A name already used gets a number."""

    http_method_names = ["post", "options"]

    def post(self, request, *args, **kwargs):
        name = " ".join((request.POST.get("name") or "").split())[:120]
        subject = (request.POST.get("subject") or "").strip()[:255]
        wants_json = "application/json" in request.headers.get("Accept", "")  # not translated
        if not name or not subject:
            error = _("Give the template a name and a subject.")
            if wants_json:
                return JsonResponse({"error": error}, status=400)
            messages.error(request, error)
            return redirect("tournament:mail_template_list", slug=self.tournament.slug)
        taken = set(
            MailTemplate.objects.filter(
                Q(tournament=self.tournament) | Q(tournament__isnull=True)
            ).values_list("name", flat=True)
        )
        unique, n = name, 1
        while unique in taken:
            n += 1
            suffix = f" ({n})"
            unique = f"{name[: 120 - len(suffix)]}{suffix}"
        template = MailTemplate.objects.create(
            tournament=self.tournament,
            name=unique,
            subject=subject,
            html_body=sanitize_host_html(request.POST.get("html_body") or ""),
            is_system=False,
            created_by=request.user if request.user.is_authenticated else None,
        )
        if wants_json:
            return JsonResponse({"id": template.pk, "name": template.name}, status=201)
        messages.success(request, _("Saved the template %(name)s.") % {"name": template.name})
        return redirect("tournament:mail_template_list", slug=self.tournament.slug)


class SaveAsSavedTextView(_MailTemplatesMixin, TournamentLockedPostMixin, View):
    """POST subject + body for one purpose: writes the tournament's saved text back
    (the "Save to" button on the compose screen). Answers JSON."""

    http_method_names = ["post", "options"]

    def post(self, request, *args, **kwargs):
        text = ensure_mail_texts(self.tournament).get(request.POST.get("purpose"))
        subject = (request.POST.get("subject") or "").strip()
        if text is None or not subject:
            return JsonResponse(
                {"error": _("Pick a message template and give it a subject.")}, status=400
            )
        text.subject = subject[:255]
        text.html_body = sanitize_host_html(request.POST.get("html_body") or "")
        text.save(update_fields=["subject", "html_body"])
        return JsonResponse({"name": text.name})


class MailTemplateEditView(_MailTemplatesMixin, TournamentLockedPostMixin, View):
    """Edit a tournament-scoped template. System templates
    (``is_system=True``) are read-only by deliberate choice (see module
    docstring / ``core.mail.models.MailTemplate``) — no in-place edit, no
    per-tournament fork; reachable here (via the pooled queryset that also
    contains system rows, same as the picker) purely so the 403 is
    explicit and intentional rather than an incidental 404 from a
    narrower queryset.
    """

    template_name = "mail/template_form.html"

    def _template(self):
        template = get_object_or_404(_template_pool(self.tournament), pk=self.kwargs["pk"])
        if template.is_system:
            raise NotGrantableDenied(_("System templates are read-only."))
        self.guard_volunteer_text(template.purpose)
        return template

    @staticmethod
    def _translated(template) -> bool:
        """Whether volunteers get this text: one of the volunteer flow, or a role's own."""
        return (
            template.purpose in VOLUNTEER_PURPOSES
            or Role.objects.filter(acceptance_template=template).exists()
        )

    def _context(self, template, form):
        return {"tournament": self.tournament, "form": form, "mail_template": template}

    def get(self, request, *args, **kwargs):
        template = self._template()
        form = MailTemplateForm(instance=template, translated=self._translated(template))
        return render(request, self.template_name, self._context(template, form))

    def post(self, request, *args, **kwargs):
        template = self._template()
        form = MailTemplateForm(
            request.POST, instance=template, translated=self._translated(template)
        )
        if form.is_valid():
            form.save()
            messages.success(request, _("Template saved."))
            return redirect("tournament:mail_template_list", slug=self.tournament.slug)
        return render(
            request, self.template_name, self._context(template, form), status=form.invalid_status
        )


class MailTemplateDeleteView(_MailTemplatesMixin, TournamentLockedPostMixin, View):
    """POST-only one-click delete (mirrors ``StageEntryWithdrawView``'s
    action-button shape). System templates can never be deleted."""

    http_method_names = ["post", "options"]

    def post(self, request, *args, **kwargs):
        template = get_object_or_404(_template_pool(self.tournament), pk=self.kwargs["pk"])
        if template.is_system:
            raise NotGrantableDenied(_("System templates cannot be deleted."))
        self.guard_volunteer_text(template.purpose)
        template.delete()
        messages.success(request, _("Template deleted."))
        return redirect("tournament:mail_template_list", slug=self.tournament.slug)
