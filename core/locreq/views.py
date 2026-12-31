"""The pages of the venue requirements (``t/<slug>/venue/``): the levels, a node's lists, last
year's list and the order list. The set-up pages are in ``core.locreq.setup_views``.

Everyone who may open the pages reads all of them. ``may_write`` of a view says who may use it
to change something (see ``core.locreq.access``).
"""

from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Q
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect
from django.template.defaultfilters import pluralize
from django.utils import timezone
from django.utils.functional import cached_property
from django.utils.text import get_text_list
from django.views.generic import TemplateView
from django.views.generic.edit import CreateView, UpdateView

from core.concurrency import Stale, check_token
from core.ids import parse_pk
from core.locreq import access, due, mail, moves, order, page, totals
from core.locreq.forms import ReqLineForm, ReqNodeForm, ReqTeamEstimateForm
from core.locreq.models import (
    ReqDifference,
    ReqEditor,
    ReqItem,
    ReqItemType,
    ReqLine,
    ReqNode,
    ReqOrderStatus,
    ReqSnapshot,
    ReqTeamEstimate,
)
from core.locreq.text import amount
from core.mixins import RoleRequiredMixin, TournamentLockedPostMixin
from core.web.crud import ConfirmDeleteView, FormPageMixin, UniqueRaceMixin


class _WriteGate:
    """Refuses a caller who reads the pages but may not use this one (``may_write``).

    Listed after ``RoleRequiredMixin``, so its ``dispatch`` is the next in line: it runs after
    the role check and the archive lock, and an archived tournament answers 423 first.
    """

    write_denied = "Only the requirements editors of this list change it."

    def dispatch(self, request, *args, **kwargs):
        if not self.may_write():
            raise PermissionDenied(self.write_denied)
        return super().dispatch(request, *args, **kwargs)


class VenueMixin(RoleRequiredMixin, _WriteGate):
    """Opens for the organizers and for every editor of a node of the tournament."""

    required_role = "organizers and requirements editors"

    @cached_property
    def organizer(self) -> bool:
        return access.is_organizer(self.staff)

    @cached_property
    def editor_ids(self) -> frozenset[int]:
        return access.editor_node_ids(self.request.user, self.tournament)

    @cached_property
    def tree(self) -> totals.Tree:
        return totals.load(self.tournament)

    def reload(self) -> None:
        """Drop what was read before the tournament lock was taken."""
        for name in ("tree", "node"):
            self.__dict__.pop(name, None)

    def node_or_404(self, pk) -> ReqNode:
        node = self.tree.nodes.get(pk)
        if node is None:
            raise Http404
        return node

    def can_change(self, node: ReqNode) -> bool:
        """The caller edits the lines, areas and team numbers of ``node``."""
        return access.may_edit(self.tree, node, self.editor_ids)

    def can_build(self, node: ReqNode) -> bool:
        """The caller changes ``node`` itself: the organizers build the levels and the leagues,
        the editors the competition areas."""
        return self.can_change(node) if node.is_area else self.organizer

    def may_write(self) -> bool:
        return True

    def has_required_role(self, user, tournament) -> bool:
        return self.organizer or bool(self.editor_ids)

    def node_url(self, node: ReqNode | None, anchor: str = "") -> str:
        if node is None:
            return self.url("tournament:locreq")
        return self.url("tournament:locreq_node", pk=node.pk) + anchor

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["organizer"] = self.organizer
        ctx["open_for_changes"] = not self.tournament.is_archived
        return ctx


class NodeMixin(VenueMixin):
    """A page of the node the URL names."""

    @cached_property
    def node(self) -> ReqNode:
        return self.node_or_404(self.kwargs["pk"])


# --- reading ---------------------------------------------------------------------------------


class OverviewView(VenueMixin, TemplateView):
    template_name = "locreq/overview.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        tree = self.tree
        editors: dict[int, list[str]] = {}
        named = ReqEditor.objects.filter(node__tournament=self.tournament).select_related("user")
        for editor in named.order_by("user__email"):
            # Everyone on these pages is an organizer or an editor, and they write to each other.
            user = editor.user
            name = user.get_full_name()
            editors.setdefault(editor.node_id, []).append(
                f"{name} ({user.email})" if name else user.email
            )
        ctx["rows"] = [
            {
                "node": node,
                "depth": depth,
                "lines": sum(1 for line in tree.lines_of(node) if not line.parent_id),
                "areas": tree.fields(node),
                "teams": tree.teams(node),
                "editors": editors.get(node.pk, []),
                "editor_kind": node.editor_kind,
                "mine": self.can_change(node),
            }
            for node, depth in tree.walk()
        ]
        ctx["days"] = tree.days
        ctx["due"] = due.Due.of(tree)
        return ctx


class NodeView(NodeMixin, TemplateView):
    template_name = "locreq/node.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        tree, node = self.tree, self.node
        league = tree.league_of(node)
        holder = tree.holder(node)  # the copy is kept per league or level
        kept = ReqSnapshot.objects.filter(node=holder, kind=ReqSnapshot.Kind.LAST_YEAR)
        can_change = ctx["open_for_changes"] and self.can_change(node)
        below = [
            {"node": child, "depth": depth, "areas": tree.fields(child), "teams": tree.teams(child)}
            for top in tree.children(node)
            for child, depth in tree.walk(top)
            if depth == 0 or (child.is_area and node.kind == ReqNode.Kind.LEAGUE)
        ]
        ctx.update(
            node=node,
            path=list(reversed(tree.ancestors(node))),
            league=league,
            is_variant=tree.is_variant(node),
            groups=page.own_groups(tree, node),
            received=tree.received(node),
            passing=page.passing(tree, node),
            single_numbers=node.is_area and node.count > 1,
            below=below,
            estimates=tree.estimates.get(node.pk, []),
            divisions=tree.tagged.get(node.pk, []),
            teams=tree.teams(node),
            members=tree.members(node),
            areas=tree.fields(node),
            can_change=can_change,
            can_build=ctx["open_for_changes"] and self.can_build(node),
            can_add_levels=ctx["open_for_changes"] and self.organizer,
            last_year_of=holder if kept.exists() else None,
            due=due.Due.of(tree),
            can_mark=ctx["open_for_changes"]
            and node.kind == ReqNode.Kind.LEAGUE
            and (self.organizer or self.can_change(node)),
        )
        return ctx


class CompleteView(TournamentLockedPostMixin, NodeView):
    """A league's mark that its list is complete, and taking it away again (``done`` 1 or 0).

    The league's requirements editors and the organizers set it. It changes nothing else: the
    list stays open, and the mark stays when the list changes.
    """

    http_method_names = ["post"]
    write_denied = (
        "Only the requirements editors of this league and the organizers mark its list as complete."
    )

    def may_write(self) -> bool:
        return self.organizer or self.can_change(self.node)

    def locked_post(self, request, *args, **kwargs):
        self.reload()
        node = self.node
        if node.kind != ReqNode.Kind.LEAGUE:
            raise Http404
        try:
            check_token(node, request.POST.get("token"))
        except Stale as exc:
            ctx = self.get_context_data(
                summary_errors=[str(exc)], stale=True, latest_url=self.node_url(node)
            )
            return self.render_to_response(ctx, status=409)
        done = request.POST.get("done") == "1"
        node.complete_at = timezone.now() if done else None
        node.complete_by = request.user if done else None
        node.save(update_fields=["complete_at", "complete_by", "updated_at"])
        messages.success(
            request,
            f"The list of {node.name} is marked complete. It can still be changed."
            if done
            else f"The list of {node.name} is open again.",
        )
        return redirect(self.node_url(node))


class LastYearView(NodeMixin, TemplateView):
    """What a league or level asked for last year, as it was loaded: it never changes."""

    template_name = "locreq/last_year.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        snapshot = ReqSnapshot.objects.filter(
            node=self.node, kind=ReqSnapshot.Kind.LAST_YEAR
        ).first()
        if snapshot is None:
            raise Http404
        ctx.update(node=self.node, snapshot=snapshot, data=snapshot.data)
        return ctx


# --- differences -----------------------------------------------------------------------------


class DifferenceView(TournamentLockedPostMixin, NodeView):
    """A node's own number for a line from above, or for one of its competition areas.

    Posts ``line``, ``field_no`` (0: every area of the node), ``action`` (``set`` with
    ``quantity``, ``not_needed``, or ``clear``: as the line says again) and the ``token`` of the
    difference the page showed.
    """

    http_method_names = ["post"]

    def may_write(self) -> bool:
        return self.can_change(self.node)

    def refuse(self, line: ReqLine, message: str, status: int = 400):
        """The node's page again, with what was typed in the form it was typed in."""
        self.reload()  # the page shows what is stored, not the number that was refused
        post = self.request.POST
        pick = bool(post.get("pick"))
        field_no = 0 if pick else parse_pk(post.get("field_no")) or 0
        if field_no and (line.pk, self.node.pk, field_no) not in self.tree.differences:
            # The form of that area went with its number: the form that picks an area holds it.
            pick, field_no = True, 0
        draft = {
            "line": line.pk,
            "pick": pick,
            "field_no": field_no,
            "number": post.get("field_no", ""),
            "quantity": post.get("quantity", ""),
            # With the token it came with: saving it again is checked against what was seen.
            "token": post.get("token", ""),
        }
        ctx = self.get_context_data(
            summary_errors=[message],
            stale=status == 409,
            draft=draft,
            latest_url=self.node_url(self.node, f"#line-{line.pk}"),
        )
        return self.render_to_response(ctx, status=status)

    def locked_post(self, request, *args, **kwargs):
        self.reload()
        tree, node, post = self.tree, self.node, request.POST
        line = tree.lines_by_pk.get(parse_pk(post.get("line")))
        field_no = parse_pk(post.get("field_no") or "0")
        if line is None:
            raise Http404
        if post.get("pick") and not 1 <= (field_no or 0) <= node.count:
            return self.refuse(
                line,
                f"Enter the number of the competition area that differs, from 1 to {node.count}.",
            )
        if field_no is None:
            raise Http404
        if not tree.can_differ(line, node, field_no):
            raise Http404
        action = post.get("action")
        if action not in ("set", "not_needed", "clear"):
            return HttpResponseBadRequest("Unknown action.")
        current = tree.differences.get((line.pk, node.pk, field_no))
        if current is not None:
            if field_no and not post.get("token"):
                # The form that picks a number carries no token: it adds, it never overwrites.
                return self.refuse(
                    line,
                    f"No. {field_no} of {node.name} already has its own number for "
                    f"{line.item.name}. Change it there.",
                )
            try:
                check_token(current, post.get("token"))
            except Stale as exc:
                return self.refuse(line, str(exc), status=409)
        elif post.get("token"):
            # The page showed a number of its own that someone took away since.
            return self.refuse(
                line,
                f"Someone took the own number of {node.name} for {line.item.name} away since "
                "you opened this page. Check the line and enter the number again.",
                status=409,
            )
        if action == "clear":
            if current is not None:
                current.delete()
        else:
            difference = current or ReqDifference(line=line, node=node, field_no=field_no)
            difference.updated_by = request.user
            difference.not_needed = action == "not_needed"
            difference.quantity = None
            if action == "set":
                try:
                    difference.quantity = Decimal((post.get("quantity") or "").replace(",", "."))
                except InvalidOperation:
                    return self.refuse(line, f"Enter a number for {line.item.name}.")
            try:
                difference.full_clean()
            except ValidationError as exc:
                return self.refuse(line, f"{line.item.name}: {' '.join(exc.messages)}")
            difference.save()
        messages.success(request, f"Saved {line.item.name} for {node.name}.")
        return redirect(self.node_url(node, f"#line-{line.pk}"))


# --- lines -----------------------------------------------------------------------------------


class _LineMixin(VenueMixin):
    model = ReqLine

    @cached_property
    def line(self) -> ReqLine:
        lines = ReqLine.objects.select_related("item", "parent__item", "node__tournament")
        return get_object_or_404(lines, pk=self.kwargs["pk"], node__tournament=self.tournament)

    @cached_property
    def node(self) -> ReqNode:
        return self.node_or_404(self.line.node_id)

    def get_object(self, queryset=None):
        return self.line

    def may_write(self) -> bool:
        return self.can_change(self.node)

    def get_success_url(self):
        return self.node_url(self.node)


class LineCreateView(FormPageMixin, TournamentLockedPostMixin, _LineMixin, CreateView):
    """A new line of the node the URL names; ``?part_of=`` makes it a part of a line there."""

    form_class = ReqLineForm
    submit_label = "Create"

    @cached_property
    def node(self) -> ReqNode:
        return self.node_or_404(self.kwargs["pk"])

    @cached_property
    def part_of(self) -> ReqLine | None:
        pk = parse_pk(self.request.GET.get("part_of"))
        if pk is None:
            return None
        lines = ReqLine.objects.select_related("item")
        return get_object_or_404(lines, pk=pk, node=self.node, parent__isnull=True)

    def get_initial(self):
        asked = self.request.GET
        return {name: asked[name] for name in ("reach", "place") if asked.get(name)}

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs.update(node=self.node, part_of=self.part_of, user=self.request.user)
        return kwargs

    def get_form_title(self):
        if self.part_of:
            return f"Add a part to {self.part_of.item.name} ({self.node.name})"
        return f"Add a line to {self.node.name}"

    def form_valid(self, form):
        response = super().form_valid(form)
        messages.success(self.request, f"Added {self.object.item.name} to {self.node.name}.")
        return response


class LineUpdateView(FormPageMixin, TournamentLockedPostMixin, _LineMixin, UpdateView):
    """The edit form of a line. A change that leaves own numbers behind (``moves``) is saved
    only once the form has listed them and came back with a note for the people who edit the
    lists they are from. The numbers are then deleted and those people get the note."""

    form_class = ReqLineForm
    template_name = "locreq/line_form.html"
    NOTE_LENGTH = 2000

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "node": self.node}

    def get_form_title(self):
        return f"Edit {self.line.item.name} ({self.node.name})"

    def form_valid(self, form):
        request = self.request
        self.reload()
        lost = moves.lost_numbers(self.tree, form.instance)
        told = moves.told(self.tree, lost, request.user) if lost else {}
        # The numbers as the page listed them: a list that differs is asked about again.
        key = moves.key(lost)
        note = request.POST.get("lost_note", "").strip()[: self.NOTE_LENGTH]
        confirmed = request.POST.get("lost") == key
        if lost and (not confirmed or (told and not note)):
            self.submit_label = "Save and delete these numbers"
            ctx = self.get_context_data(
                form=form,
                lost=lost,
                lost_key=key,
                lost_note=note,
                told=[user.email for user in told],
                note_length=self.NOTE_LENGTH,
                note_missing=confirmed,
            )
            return self.render_to_response(ctx)
        stored = self.tree.lines_by_pk[form.instance.pk]
        was = f"{stored.reach_label}, {stored.counting}"
        response = super().form_valid(form)
        said = f"Saved {self.object.item.name}."
        if lost:
            ReqDifference.objects.filter(pk__in=[one.difference.pk for one in lost]).delete()
            mail.numbers_deleted(self.object, was, told, note, request.user)
            people = ", ".join(user.email for user in told)
            said += f" Deleted {len(lost)} own number{'s' if len(lost) > 1 else ''}: "
            said += "; ".join(one.text for one in lost) + "."
            said += f" {people} got your note." if told else " Nobody else edits those lists."
        messages.success(request, said)
        return response


class LineDeleteView(_LineMixin, ConfirmDeleteView):
    def get_confirm_heading(self):
        return f"Delete {self.line.item.name} from {self.node.name}?"

    def get_confirm_warning(self):
        return "Its parts go with it, and so does every number a league or area gave for it."


# --- the tree --------------------------------------------------------------------------------


class _NodeFormMixin(NodeMixin):
    model = ReqNode
    write_denied = (
        "The organizers change levels and leagues. A league's requirements editors change its "
        "competition areas."
    )
    integrity_error_field = "name"
    integrity_error_message = "There is already one with this name here."

    def get_object(self, queryset=None):
        return get_object_or_404(ReqNode, pk=self.node.pk)

    def get_success_url(self):
        return self.node_url(self.node)


class NodeCreateView(
    FormPageMixin, UniqueRaceMixin, TournamentLockedPostMixin, _NodeFormMixin, CreateView
):
    """What goes below the node the URL names: a level takes levels and (``?kind=league``)
    leagues, a league its competition areas, an area the same areas built another way."""

    form_class = ReqNodeForm
    submit_label = "Create"

    @cached_property
    def kind(self) -> str:
        node = self.node
        if node.kind == ReqNode.Kind.LEVEL:
            asked = self.request.GET.get("kind")
            return ReqNode.Kind.LEAGUE if asked == ReqNode.Kind.LEAGUE else ReqNode.Kind.LEVEL
        if self.tree.is_variant(node):
            raise Http404
        return ReqNode.Kind.AREA

    def may_write(self) -> bool:
        if self.kind == ReqNode.Kind.AREA:
            return self.can_change(self.node)
        return self.organizer

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs.update(
            owner=self.node,
            kind=self.kind,
            tournament=self.tournament,
            league=self.tree.league_of(self.node),
        )
        return kwargs

    def get_form_title(self):
        if self.node.is_area:
            return f"Add another use of {self.node.name}"
        what = {"level": "a level", "league": "a league", "area": "a competition area"}
        return f"Add {what[self.kind]} below {self.node.name}"

    def form_valid(self, form):
        response = super().form_valid(form)
        messages.success(self.request, f"Added {self.object.name}.")
        return response

    def get_success_url(self):
        return self.node_url(getattr(self, "object", None) or self.node)


class NodeUpdateView(
    FormPageMixin, UniqueRaceMixin, TournamentLockedPostMixin, _NodeFormMixin, UpdateView
):
    form_class = ReqNodeForm

    def may_write(self) -> bool:
        return self.can_build(self.node)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs.update(owner=None, league=self.tree.league_of(self.node))
        return kwargs

    def get_form_title(self):
        return f"Edit {self.node.name}"

    def form_valid(self, form):
        response = super().form_valid(form)
        messages.success(self.request, f"Saved {self.object.name}.")
        return response


class NodeDeleteView(_NodeFormMixin, ConfirmDeleteView):
    """Deletes the node with everything on it and below it; the name is typed when there is
    anything to lose."""

    def may_write(self) -> bool:
        return self.can_build(self.node)

    @property
    def confirm_field(self) -> str | None:
        return "confirm_name" if self._lost else None

    @cached_property
    def _lost(self) -> list[str]:
        """What goes with the node, for the warning; empty when there is nothing to lose."""
        tree, node = self.tree, self.node
        below = sum(1 for _ in tree.walk(node)) - 1
        lines = sum(not line.parent_id for n, _ in tree.walk(node) for line in tree.lines_of(n))
        lost = []
        if below or lines:
            lost.append(
                f"{lines} line{pluralize(lines)} and {below} entr{pluralize(below, 'y,ies')} "
                "below it"
            )
        if tree.estimates.get(node.pk):
            lost.append("its team numbers")
        if any(node_pk == node.pk for _line, node_pk, _no in tree.differences):
            lost.append("the numbers it has of its own")
        if ReqEditor.objects.filter(node=node).exists():
            lost.append("its requirements editors")
        if ReqSnapshot.objects.filter(node=node).exists():
            lost.append("its copy of last year's list")
        ticked = Q(acquired_at__isnull=False) | Q(set_up_at__isnull=False)
        if ReqOrderStatus.objects.filter(ticked, node=node).exists():
            lost.append("its ticks on the order list")
        if not node.parent_id:
            lost.append("the items and item types of this list")
        return lost

    def get_confirm_value(self):
        return self.node.name

    def check_deletable(self) -> str | None:
        # Asked again under the lock: the node may hold something since this request looked.
        self.reload()
        self.__dict__.pop("_lost", None)
        typed = self.normalize_confirm(self.request.POST.get("confirm_name", ""))
        if self._lost and typed != self.get_confirm_value():
            return f"Type '{self.get_confirm_value()}' exactly to confirm."
        return None

    def get_confirm_heading(self):
        return f"Delete {self.node.name}?"

    def get_confirm_warning(self):
        if not self._lost:
            return ""
        gone = get_text_list(self._lost, "and")
        return f"{gone[0].upper()}{gone[1:]} are deleted with it."

    def form_valid(self, form):
        response = super().form_valid(form)
        if not self.node.parent_id:
            # The whole list went: a list file loaded next brings its own items and types.
            ReqItem.objects.filter(tournament=self.tournament).delete()
            ReqItemType.objects.filter(tournament=self.tournament).delete()
        return response

    def get_success_url(self):
        parent = self.tree.parent(self.node)
        return self.node_url(parent) if parent else self.url("tournament:locreq_setup")


# --- team numbers ----------------------------------------------------------------------------


class _TeamsMixin(VenueMixin):
    model = ReqTeamEstimate
    integrity_error_field = "label"
    integrity_error_message = "This league already has a row with this name."

    @cached_property
    def estimate(self) -> ReqTeamEstimate:
        return get_object_or_404(
            ReqTeamEstimate, pk=self.kwargs["pk"], node__tournament=self.tournament
        )

    @cached_property
    def node(self) -> ReqNode:
        return self.node_or_404(self.estimate.node_id)

    def get_object(self, queryset=None):
        return self.estimate

    def may_write(self) -> bool:
        return self.can_change(self.node)

    def get_success_url(self):
        return self.node_url(self.node, "#teams")


class _TeamsFormMixin(FormPageMixin, UniqueRaceMixin, TournamentLockedPostMixin, _TeamsMixin):
    form_class = ReqTeamEstimateForm

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "owner": self.node}


class TeamsCreateView(_TeamsFormMixin, CreateView):
    submit_label = "Create"

    @cached_property
    def node(self) -> ReqNode:
        node = self.node_or_404(self.kwargs["pk"])
        if node.kind != ReqNode.Kind.LEAGUE:
            raise Http404
        return node

    def get_form_title(self):
        return f"Add team numbers to {self.node.name}"


class TeamsUpdateView(_TeamsFormMixin, UpdateView):
    def get_form_title(self):
        return f"Edit the team numbers of {self.estimate.label} ({self.node.name})"


class TeamsDeleteView(_TeamsMixin, ConfirmDeleteView):
    def get_confirm_heading(self):
        return f"Delete the team numbers of {self.estimate.label} ({self.node.name})?"

    def get_confirm_warning(self):
        warning = "Lines counted per team or per team member count fewer afterwards."
        alone = [
            self.tree.nodes[pk].name
            for pk, tagged in self.tree.tagged.items()
            if [e.pk for e in tagged] == [self.estimate.pk]
        ]
        if alone:
            warning += (
                f" Tagged for these teams alone: {', '.join(alone)}."
                " Such an area counts every team of the league afterwards."
            )
        return warning


# --- the order list --------------------------------------------------------------------------


def _number(raw) -> Decimal | None:
    """The total a tick form showed; None when it sent no number a total can be."""
    try:
        number = Decimal(raw or "")
    except InvalidOperation:
        return None
    return number if number.is_finite() and abs(number.adjusted()) < 40 else None


class OrderView(VenueMixin, TournamentLockedPostMixin, TemplateView):
    """Everything the organizers provide, added up by item and size. The organizers tick what
    they have acquired and what is set up; everyone else reads the ticks."""

    template_name = "locreq/order.html"
    write_denied = "Only the organizers tick the order list."
    STEPS = ("acquired", "set_up")

    def may_write(self) -> bool:
        return self.request.method != "POST" or self.organizer

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        tree = self.tree
        rows = order.order_rows(tree)
        for row in rows:
            row.share_list = [(tree.nodes[pk], amount) for pk, amount in row.shares.items()]
        ctx.update(
            rows=rows,
            acquired=sum(1 for r in rows if r.status and r.status.acquired_at),
            set_up=sum(1 for r in rows if r.status and r.status.set_up_at),
            grown=sum(1 for r in rows if r.acquired_more or r.set_up_more),
            can_tick=ctx["open_for_changes"] and self.organizer,
        )
        return ctx

    def refused(self, message: str, **more):
        """The list as it is now, with why the tick was not taken."""
        ctx = self.get_context_data(summary_errors=[message], **more)
        return self.render_to_response(ctx, status=409)

    def locked_post(self, request, *args, **kwargs):
        self.reload()
        step = request.POST.get("step")
        rows = {row.key: row for row in order.order_rows(self.tree)}
        row = rows.get(request.POST.get("key"))
        if row is None or step not in self.STEPS:
            raise Http404
        status = row.status or ReqOrderStatus(
            item=row.item, unit=row.unit, kind=row.kind, node=row.node
        )
        if row.status is not None:
            try:
                check_token(status, request.POST.get("token"))
            except Stale as exc:
                latest = self.url("tournament:locreq_order") + f"#order-{row.key}"
                return self.refused(str(exc), stale=True, latest_url=latest)
        done = request.POST.get("done") == "1"
        if done and (shown := _number(request.POST.get("total"))) != row.total:
            # A list changed after the page was shown: the tick was not given for this total.
            was = "" if shown is None else f", not {amount(shown, row.unit)}"
            now = amount(row.total, row.unit)
            return self.refused(f"{row.title} asks for {now} now{was}. Tick it if you have {now}.")
        setattr(status, f"{step}_at", timezone.now() if done else None)
        setattr(status, f"{step}_by", request.user if done else None)
        # The total the tick was given for: the list says when the row has grown since.
        setattr(status, f"{step}_total", row.total if done else None)
        status.save()
        return redirect(self.url("tournament:locreq_order") + f"#order-{row.key}")
