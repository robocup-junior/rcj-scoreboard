"""Host mail template manager: list, create, edit, delete and save-as views."""

from django.contrib import messages
from django.db.models import Q
from django.http import Http404, JsonResponse
from django.shortcuts import redirect, render
from django.utils.functional import cached_property
from django.views.generic import TemplateView, View

from core.forms.mail import MailTemplateForm
from core.mail.template_access import VOLUNTEER_TOPICS, TemplateAccess, topic_of
from core.mail.texts import ensure_mail_texts
from core.mail.volunteer_texts import PURPOSES, ensure_volunteer_texts
from core.mixins import (
    CapabilityRequiredMixin,
    RoleRequiredMixin,
    TournamentLockedPostMixin,
)
from core.models import MailTemplate
from core.people.models import Role
from core.richtext import sanitize_host_html
from core.roles import Cap

VOLUNTEER_PURPOSES = frozenset(PURPOSES)


class _MailTemplatesMixin(RoleRequiredMixin):
    """The organizers, the league committees and the LOC. Each group keeps its own templates
    beside the organizers' (``core.mail.template_access``)."""

    required_role = "the organizers, the league committees and the LOC"

    @cached_property
    def access(self) -> TemplateAccess:
        return TemplateAccess(self.request.user, self.tournament, self.staff)

    def has_required_role(self, user, tournament) -> bool:
        return Cap.MAIL_TEMPLATES_MANAGE in self.staff.caps() or self.access.loc


class _OwnTemplateMixin(_MailTemplatesMixin):
    """The pages that change one template: a 404 for one the user does not see, a 403 for one
    they may only use."""

    @cached_property
    def template(self) -> MailTemplate:
        pk = self.kwargs["pk"]
        template = next((row for row in self.access.visible() if row.pk == pk), None)
        if template is None:
            raise Http404
        return template

    def has_required_role(self, user, tournament) -> bool:
        return super().has_required_role(user, tournament) and self.access.may_change(self.template)

    def permission_denied_message(self) -> str:
        return "Only the group a template belongs to and the organizers may change it."


class MailTemplateListView(_MailTemplatesMixin, TemplateView):
    template_name = "mail/template_list.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        if not self.tournament.is_archived:
            # The volunteer texts are listed before the first mail of each goes out.
            ensure_volunteer_texts(self.tournament)
        access = self.access
        order = {purpose: i for i, purpose in enumerate(MailTemplate.Purpose.values)}
        rows = access.visible()
        for template in rows:
            # A volunteer text is sent by the application flow, never composed by hand.
            template.volunteer_text = template.purpose in VOLUNTEER_PURPOSES
            template.editable = access.may_change(template)
            template.to_volunteers = topic_of(template) in VOLUNTEER_TOPICS
            template.owner_words = access.owner_label(template)
        # The ones to send by hand first, then what the app sends by itself, in its order.
        rows.sort(key=lambda t: (t.volunteer_text, order.get(t.purpose, -1), t.name.casefold()))
        ctx["groups"] = [
            {"key": key, "label": label, "templates": [t for t in rows if topic_of(t) == key]}
            for key, label in access.topics
        ]
        return ctx


class MailTemplateCreateView(_MailTemplatesMixin, TournamentLockedPostMixin, View):
    template_name = "mail/template_form.html"

    def _context(self, form):
        return {"tournament": self.tournament, "form": form, "mail_template": None}

    def get(self, request, *args, **kwargs):
        topics = self.access.topics
        asked = request.GET.get("topic")
        first = asked if asked in dict(topics) else topics[0][0]
        form = MailTemplateForm(topics=topics, initial={"topic": first})
        return render(request, self.template_name, self._context(form))

    def post(self, request, *args, **kwargs):
        form = MailTemplateForm(request.POST, topics=self.access.topics)
        if form.is_valid():
            template = form.save(commit=False)
            template.tournament = self.tournament
            template.is_system = False
            template.owner, template.created_by = self.access.owner, request.user
            template.save()
            messages.success(request, "Template created.")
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
        topic = request.POST.get("topic") or MailTemplate.Topic.TEAMS
        wants_json = "application/json" in request.headers.get("Accept", "")
        if not name or not subject or topic not in dict(self.access.topics):
            error = "Give the template a name, a subject and a purpose."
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
            topic=topic,
            owner=self.access.owner,
            is_system=False,
            created_by=request.user if request.user.is_authenticated else None,
        )
        if wants_json:
            return JsonResponse({"id": template.pk, "name": template.name}, status=201)
        messages.success(request, f"Saved the template {template.name}.")
        return redirect("tournament:mail_template_list", slug=self.tournament.slug)


class SaveAsSavedTextView(CapabilityRequiredMixin, TournamentLockedPostMixin, View):
    """POST subject + body for one purpose: writes the tournament's saved text back
    (the "Save to" button on the compose screen). Answers JSON."""

    required_caps = Cap.MAIL_TEMPLATES_MANAGE
    http_method_names = ["post", "options"]

    def post(self, request, *args, **kwargs):
        text = ensure_mail_texts(self.tournament).get(request.POST.get("purpose"))
        subject = (request.POST.get("subject") or "").strip()
        if text is None or not subject:
            return JsonResponse(
                {"error": "Pick a message template and give it a subject."}, status=400
            )
        text.subject = subject[:255]
        text.html_body = sanitize_host_html(request.POST.get("html_body") or "")
        text.save(update_fields=["subject", "html_body"])
        return JsonResponse({"name": text.name})


class MailTemplateEditView(_OwnTemplateMixin, TournamentLockedPostMixin, View):
    """Edit a tournament-scoped template. System templates
    (``is_system=True``) are read-only by deliberate choice (see module
    docstring / ``core.mail.models.MailTemplate``) — no in-place edit, no
    per-tournament fork; reachable here (via the pooled queryset that also
    contains system rows, same as the picker) purely so the 403 is
    explicit and intentional rather than an incidental 404 from a
    narrower queryset.
    """

    template_name = "mail/template_form.html"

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
        template = self.template
        form = MailTemplateForm(
            instance=template, translated=self._translated(template), topics=self.access.topics
        )
        return render(request, self.template_name, self._context(template, form))

    def post(self, request, *args, **kwargs):
        template = self.template
        form = MailTemplateForm(
            request.POST,
            instance=template,
            translated=self._translated(template),
            topics=self.access.topics,
        )
        if form.is_valid():
            form.save()
            messages.success(request, "Template saved.")
            return redirect("tournament:mail_template_list", slug=self.tournament.slug)
        return render(
            request, self.template_name, self._context(template, form), status=form.invalid_status
        )


class MailTemplateDeleteView(_OwnTemplateMixin, TournamentLockedPostMixin, View):
    """POST-only one-click delete (mirrors ``StageEntryWithdrawView``'s
    action-button shape). System templates can never be deleted."""

    http_method_names = ["post", "options"]

    def post(self, request, *args, **kwargs):
        self.template.delete()
        messages.success(request, "Template deleted.")
        return redirect("tournament:mail_template_list", slug=self.tournament.slug)
