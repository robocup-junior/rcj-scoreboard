"""Set-up of the venue requirements, for the organizers: start a list or load a list file, say
who edits which part, and keep the item list.
"""

from django.contrib import messages
from django.db import transaction
from django.db.models import Count
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect
from django.views.generic import TemplateView
from django.views.generic.edit import CreateView, UpdateView

from core.ids import parse_pk
from core.locreq import listfile, totals
from core.locreq.forms import ReqItemForm, ReqItemTypeForm
from core.locreq.models import ReqEditor, ReqItem, ReqItemType, ReqNode
from core.mail.volunteer_texts import (
    Purpose,
    claim,
    compose,
    ensure_volunteer_texts,
    send_claimed,
)
from core.mixins import CapabilityRequiredMixin, TournamentLockedPostMixin
from core.roles import Cap
from core.views.auth import _get_or_create_user
from core.web.crud import FormPageMixin, UniqueRaceMixin


class _OrganizerMixin(CapabilityRequiredMixin):
    required_caps = Cap.TOURNAMENT_VOLUNTEERS_MANAGE

    def get_success_url(self):
        return self.url("tournament:locreq_setup")


def _tell(node: ReqNode, user) -> None:
    """Mail a new editor what they edit and where: the tournament's "role assigned" text, as a
    new organizer gets it. The mail is saved with the editor and goes out once that is stored; a
    failed send leaves its error on the mail in the organizers' outbox."""
    tournament = node.tournament
    text = ensure_volunteer_texts(tournament)[Purpose.ROLE_ASSIGNED]
    mail = compose(
        tournament,
        Purpose.ROLE_ASSIGNED,
        to=user.email,
        subject=text.subject,
        html=text.html_body,
        applicant=user,
        role_names=f"editor of the venue requirements of {node.name}",
        page="tournament:locreq",
    )
    if claim(mail):
        transaction.on_commit(lambda: send_claimed(mail))


class SetupView(_OrganizerMixin, TournamentLockedPostMixin, TemplateView):
    """One page, four things to post (``action``): ``start`` an empty list, ``load`` a list
    file, ``editor_add`` and ``editor_remove``."""

    template_name = "locreq/setup.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        tree = totals.load(self.tournament)
        editors: dict[int, list[ReqEditor]] = {}
        named = ReqEditor.objects.filter(node__tournament=self.tournament).select_related("user")
        for editor in named.order_by("user__email"):
            editors.setdefault(editor.node_id, []).append(editor)
        rows = [
            {"node": node, "depth": depth, "editors": editors.get(node.pk, [])}
            for node, depth in tree.walk()
            if not node.is_area
        ]
        items = ReqItem.objects.filter(tournament=self.tournament).select_related("type")
        ctx.update(
            has_list=tree.root is not None,
            rows=rows,
            node_choices=[(row["node"].pk, row["node"].name) for row in rows],
            types=ReqItemType.objects.filter(tournament=self.tournament).annotate(
                used=Count("items")
            ),
            items=items.annotate(used=Count("lines")).order_by(
                "type__position", "type__name", "name"
            ),
            can_edit=not self.tournament.is_archived,
            max_megabytes=listfile.MAX_BYTES // (1024 * 1024),
        )
        return ctx

    def refuse(self, message: str):
        ctx = self.get_context_data(summary_errors=[message])
        return self.render_to_response(ctx, status=400)

    def locked_post(self, request, *args, **kwargs):
        handler = {
            "start": self.start,
            "load": self.load,
            "editor_add": self.editor_add,
            "editor_remove": self.editor_remove,
        }.get(request.POST.get("action"))
        if handler is None:
            return HttpResponseBadRequest("Unknown action.")
        return handler(request)

    def start(self, request):
        if listfile.has_list(self.tournament):
            return self.refuse("This tournament already has a list.")
        listfile.start_empty(self.tournament)
        messages.success(request, "Started an empty list. Add the levels and leagues next.")
        return redirect(self.url("tournament:locreq"))

    def load(self, request):
        upload = request.FILES.get("list_file")
        if upload is None:
            return self.refuse("Choose a list file.")
        if listfile.has_list(self.tournament):
            return self.refuse(
                "This tournament already has a list. To load a file, delete the whole list "
                "first: open its top level and choose Delete the whole list."
            )
        try:
            # One byte past the limit is enough for parse() to refuse the file.
            data = listfile.parse(upload.read(listfile.MAX_BYTES + 1))
            counts = listfile.load_file(self.tournament, data, request.user)
        except listfile.ListFileError as exc:
            return self.refuse(str(exc))
        messages.success(
            request,
            f"Loaded {counts['nodes']} levels, leagues and competition areas with "
            f"{counts['lines']} lines and {counts['items']} items.",
        )
        return redirect(self.url("tournament:locreq"))

    def editor_add(self, request):
        node = ReqNode.objects.filter(
            pk=parse_pk(request.POST.get("node")), tournament=self.tournament
        ).first()
        if node is None or node.is_area:
            return self.refuse("Pick the level or league the person edits.")
        user = _get_or_create_user(request.POST.get("email", ""))
        if user is None:
            return self.refuse("Enter a valid e-mail address.")
        if not user.is_active:
            return self.refuse(f"{user.email} is deactivated. Pick an active account.")
        _editor, created = ReqEditor.objects.get_or_create(
            node=node, user=user, defaults={"added_by": request.user}
        )
        if created:
            _tell(node, user)
            messages.success(request, f"{user.email} now edits {node.name}. They get an e-mail.")
        else:
            messages.info(request, f"{user.email} already edits {node.name}.")
        return redirect(self.get_success_url() + "#editors")

    def editor_remove(self, request):
        editor = get_object_or_404(
            ReqEditor.objects.select_related("user", "node"),
            pk=parse_pk(request.POST.get("editor")),
            node__tournament=self.tournament,
        )
        editor.delete()
        messages.success(request, f"{editor.user.email} no longer edits {editor.node.name}.")
        return redirect(self.get_success_url() + "#editors")


class _ItemFormMixin(FormPageMixin, UniqueRaceMixin, TournamentLockedPostMixin, _OrganizerMixin):
    integrity_error_field = "name"
    integrity_error_message = "This name is already taken."

    def get_object(self, queryset=None):
        return get_object_or_404(self.model, pk=self.kwargs["pk"], tournament=self.tournament)

    def get_form_kwargs(self):
        if not listfile.has_list(self.tournament):  # the set-up page offers no item without one
            raise Http404
        return {**super().get_form_kwargs(), "owner": self.tournament}

    def get_success_url(self):
        return super().get_success_url() + "#items"

    def form_valid(self, form):
        response = super().form_valid(form)
        messages.success(self.request, f"Saved {self.object.name}.")
        return response


class ItemCreateView(_ItemFormMixin, CreateView):
    model = ReqItem
    form_class = ReqItemForm
    submit_label = "Create"

    def get_form_title(self):
        return "Add an item"


class ItemUpdateView(_ItemFormMixin, UpdateView):
    model = ReqItem
    form_class = ReqItemForm

    def get_form_title(self):
        return f"Edit {self.object.name}"


class ItemTypeCreateView(_ItemFormMixin, CreateView):
    model = ReqItemType
    form_class = ReqItemTypeForm
    submit_label = "Create"

    def get_form_title(self):
        return "Add an item type"


class ItemTypeUpdateView(_ItemFormMixin, UpdateView):
    model = ReqItemType
    form_class = ReqItemTypeForm

    def get_form_title(self):
        return f"Edit the item type {self.object.name}"
