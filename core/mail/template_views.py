"""Host mail template manager: list, create, edit, delete and save-as views."""

from django.contrib import messages
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.generic import TemplateView, View

from core.concurrency import Stale, posted_token_matches
from core.forms.mail import MailTemplateForm
from core.mail.texts import (
    DEFAULTS,
    VOLUNTEER_DEFAULTS,
    ensure_texts,
    saved_text_token,
    template_groups,
    template_pool,
)
from core.mixins import CapabilityRequiredMixin, NotGrantableDenied
from core.models import MailTemplate
from core.richtext import sanitize_host_html
from core.roles import Cap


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
        if purpose in VOLUNTEER_DEFAULTS and not self.edits_volunteer_texts:
            raise NotGrantableDenied("Only organizers and volunteer managers may edit these texts.")


class MailTemplateListView(_MailTemplatesMixin, TemplateView):
    template_name = "mail/template_list.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        # The volunteer texts are listed before the first mail of each goes out.
        ensure_texts(self.tournament, VOLUNTEER_DEFAULTS)
        ctx["groups"] = template_groups(self.tournament)
        ctx["templates"] = [t for g in ctx["groups"] for t in g["templates"]]
        for template in ctx["templates"]:
            # A volunteer text is sent by the application flow, never composed by hand.
            template.volunteer_text = template.purpose in VOLUNTEER_DEFAULTS
            template.editable = not template.is_system and (
                not template.volunteer_text or self.edits_volunteer_texts
            )
        return ctx


class MailTemplateCreateView(_MailTemplatesMixin, View):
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
            messages.success(request, "Template created.")
            return redirect("tournament:mail_template_list", slug=self.tournament.slug)
        return render(request, self.template_name, self._context(form), status=400)


class SaveAsTemplateView(_MailTemplatesMixin, View):
    """POST name + subject + body: a new template owned by the tournament, for the compose
    screen's "Save as template…". Answers JSON (``id``, ``name``) when the caller asks
    for it, otherwise goes back to the template list. A name already used gets a number."""

    http_method_names = ["post", "options"]

    def post(self, request, *args, **kwargs):
        name = " ".join((request.POST.get("name") or "").split())[:120]
        subject = (request.POST.get("subject") or "").strip()[:255]
        wants_json = "application/json" in request.headers.get("Accept", "")
        if not name or not subject:
            error = "Give the template a name and a subject."
            if wants_json:
                return JsonResponse({"error": error}, status=400)
            messages.error(request, error)
            return redirect("tournament:mail_template_list", slug=self.tournament.slug)
        taken = set(template_pool(self.tournament).values_list("name", flat=True))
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
        messages.success(request, f"Saved the template {template.name}.")
        return redirect("tournament:mail_template_list", slug=self.tournament.slug)


class SaveAsSavedTextView(_MailTemplatesMixin, View):
    """POST subject + body for one purpose: writes the tournament's saved text back
    (the "Save to" button on the compose screen). Answers JSON: a 409 when someone else changed
    the text since the page was opened, else the new ``token`` for the next save."""

    http_method_names = ["post", "options"]

    @transaction.atomic
    def post(self, request, *args, **kwargs):
        text = ensure_texts(self.tournament, DEFAULTS).get(request.POST.get("purpose"))
        subject = (request.POST.get("subject") or "").strip()
        if text is None or not subject:
            return JsonResponse(
                {"error": "Pick a message template and give it a subject."}, status=400
            )
        text = MailTemplate.objects.select_for_update().get(pk=text.pk)
        if not posted_token_matches(saved_text_token(text), request.POST):
            return JsonResponse({"error": str(Stale(text))}, status=409)
        text.subject = subject[:255]
        text.html_body = sanitize_host_html(request.POST.get("html_body") or "")
        text.save(update_fields=["subject", "html_body"])
        return JsonResponse({"name": text.name, "token": saved_text_token(text)})


class MailTemplateEditView(_MailTemplatesMixin, View):
    """Edit a template of the tournament. Built-in ones are read-only: they answer 403."""

    template_name = "mail/template_form.html"

    def _template(self):
        template = get_object_or_404(template_pool(self.tournament), pk=self.kwargs["pk"])
        if template.is_system:
            raise NotGrantableDenied("System templates are read-only.")
        self.guard_volunteer_text(template.purpose)
        return template

    def _context(self, template, form):
        return {"tournament": self.tournament, "form": form, "mail_template": template}

    def get(self, request, *args, **kwargs):
        template = self._template()
        form = MailTemplateForm(instance=template)
        return render(request, self.template_name, self._context(template, form))

    @transaction.atomic
    def post(self, request, *args, **kwargs):
        template = self._template()
        form = MailTemplateForm(request.POST, instance=template)
        if form.is_valid():
            form.save()
            messages.success(request, "Template saved.")
            return redirect("tournament:mail_template_list", slug=self.tournament.slug)
        return render(
            request, self.template_name, self._context(template, form), status=form.invalid_status
        )


class MailTemplateDeleteView(_MailTemplatesMixin, View):
    """POST only. Built-in templates cannot be deleted."""

    http_method_names = ["post", "options"]

    def post(self, request, *args, **kwargs):
        template = get_object_or_404(template_pool(self.tournament), pk=self.kwargs["pk"])
        if template.is_system:
            raise NotGrantableDenied("System templates cannot be deleted.")
        self.guard_volunteer_text(template.purpose)
        template.delete()
        messages.success(request, "Template deleted.")
        return redirect("tournament:mail_template_list", slug=self.tournament.slug)
