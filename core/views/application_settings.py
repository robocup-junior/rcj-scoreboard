"""The changes the Settings tab of Volunteer applications posts: the decision rules, the
response times of the volunteer to-dos, the groups, approvers or junior execs, the privacy
notice and the mail about its change (organizers), and the draft reminder (anyone who manages
volunteers). Each change runs under the tournament lock and an archived tournament refuses it."""

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.db import transaction
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.views.generic import TemplateView, View

from core.archive import lock_tournament
from core.forms.application_settings import ApplicationRulesForm, ResponseTimesForm
from core.forms.join import JoinSettingsForm
from core.forms.notice import NoticeForm
from core.ids import parse_pk
from core.mixins import CapabilityRequiredMixin
from core.people.approval_models import ApprovalGroup, ApprovalGroupMember, Side
from core.people.approvers import may_join_group
from core.people.consent import (
    NOTICE_TOO_LONG,
    current_notice,
    mail_notice_change,
    notice_mail_recipients,
)
from core.people.drafts import remind_drafts, unsent_drafts
from core.roles import Cap
from core.views.applications import application_tabs
from core.web.nav import safe_next_url

GROUP_NAME_MAX = 60


def group_purposes() -> list[tuple[str, str]]:
    """What a new group is for, as the create form picks it: approving for a side (the side's
    value), or junior execs."""
    return [
        *((side.value, f"Approves for the {side.label.lower()} side") for side in Side),
        (
            ApprovalGroup.Kind.JUNIOR_EXECS.value,
            "Junior execs: approve for the international side and edit role descriptions",
        ),
    ]


class ApplicationSettingsView(CapabilityRequiredMixin, TemplateView):
    """The Settings tab of Volunteer applications (organizers)."""

    template_name = "people/applications_settings.html"
    required_caps = Cap.TOURNAMENT_VOLUNTEERS_MANAGE

    def get_context_data(self, **kwargs):
        organizer = self.holds(Cap.TOURNAMENT_SETTINGS)
        return super().get_context_data(
            decision_switch=JoinSettingsForm(
                instance=self.tournament, fields=["volunteers_may_decide_requests"]
            ),
            tabs=application_tabs(self, "settings"),
            volunteer_events=self.tournament.volunteer_events.all(),
            is_organizer=organizer,
            rules_form=ApplicationRulesForm(instance=self.tournament) if organizer else None,
            times_form=ResponseTimesForm(instance=self.tournament) if organizer else None,
            notice_form=NoticeForm(tournament=self.tournament) if organizer else None,
            notice_shown=current_notice(self.tournament) if organizer else None,
            notice_mail_count=len(notice_mail_recipients(self.tournament)) if organizer else 0,
            approval_groups=self.tournament.approval_groups.prefetch_related("members__user"),
            draft_count=unsent_drafts(self.tournament).count(),
            group_purposes=group_purposes(),
            **kwargs,
        )


class _SettingsWrite(CapabilityRequiredMixin, View):
    """A change posted from the Settings tab: POST only, under the tournament lock."""

    http_method_names = ["post"]
    done = "tournament:applications_settings"

    def post(self, request, *args, **kwargs):
        with transaction.atomic():
            tournament = lock_tournament(self.tournament.pk)
            response = self._apply(request, tournament)
        if response is not None:
            return response
        return redirect(safe_next_url(request) or self.url(self.done))

    def _conflict(self, request, form):
        """The page for a ``form`` somebody else saved meanwhile."""
        latest_url = safe_next_url(request) or self.url(self.done)
        context = {"form": form, "latest_url": latest_url}
        return render(request, "crud/conflict.html", context, status=409)

    def _save_settings_form(self, request, form, *, success_msg, label_errors=False):
        if form.is_valid():
            form.save()
            messages.success(request, success_msg)
            return True, None
        if form.stale:
            return False, self._conflict(request, form)
        errors = [
            f"{form.fields[name].label}: {error}" if label_errors and name in form.fields else error
            for name, errs in form.errors.items()
            for error in errs
        ]
        messages.error(request, " ".join(errors))
        return False, None


class ApplicationRulesView(_SettingsWrite):
    """The volunteer application rules: approval mode, hold, dates and the draft reminder."""

    required_caps = Cap.TOURNAMENT_SETTINGS

    def _apply(self, request, tournament):
        form = ApplicationRulesForm(request.POST, instance=tournament)
        turned_off = form.is_valid() and form.peer_approval_turned_off
        saved, conflict = self._save_settings_form(
            request, form, success_msg="Saved the volunteer application rules."
        )
        if saved and turned_off:
            messages.info(
                request,
                "Peer approval is now off: in the international mode the two sides decide. "
                "You can turn it on again under Peer approval.",
            )
        return conflict


class ResponseTimesView(_SettingsWrite):
    """When the volunteer to-dos are due (``core.people.response_times``)."""

    required_caps = Cap.TOURNAMENT_SETTINGS

    def _apply(self, request, tournament):
        form = ResponseTimesForm(request.POST, instance=tournament)
        _saved, conflict = self._save_settings_form(
            request, form, success_msg="Saved the response times.", label_errors=True
        )
        return conflict


class ApplicationNoticeView(_SettingsWrite):
    """The tournament's own privacy notice (``core.people.consent``): the posted ``body`` becomes
    its newest text. A blank one shows the site's notice again. Earlier texts are kept."""

    required_caps = Cap.TOURNAMENT_SETTINGS

    def _apply(self, request, tournament):
        form = NoticeForm(request.POST, tournament=tournament)
        if form.stale:
            return self._conflict(request, form)
        if not form.is_valid():
            errors = [NOTICE_TOO_LONG] if "body" in form.errors else []
            messages.error(request, " ".join(errors + form.translation_errors()))
        elif not form.save(by=request.user):
            messages.info(request, "The privacy notice is unchanged.")
        elif form.cleaned_data["body"]:
            messages.success(request, "Saved the privacy notice.")
        else:
            messages.success(request, "This tournament shows the site's privacy notice again.")


class ApplicationNoticeMailView(_SettingsWrite):
    """Send the mail about the changed privacy notice (``core.people.consent``) to every
    volunteer who confirmed an older text and has not had it for this one."""

    required_caps = Cap.TOURNAMENT_SETTINGS

    def _apply(self, request, tournament):
        count = mail_notice_change(tournament, request.user)
        messages.success(
            request,
            f"Queued {count} e-mail{'' if count == 1 else 's'} about the changed privacy notice.",
        )


class ApplicationGroupsView(_SettingsWrite):
    """The groups, approvers or junior execs: ``create``, ``add`` a member by e-mail, ``remove``
    a member or ``delete`` a group. Only someone already in the tournament can join a group."""

    required_caps = Cap.TOURNAMENT_SETTINGS

    def _apply(self, request, tournament):
        handler = {
            "create": self._create,
            "add": self._add,
            "remove": self._remove,
            "delete": self._delete,
        }.get(request.POST.get("action"))
        if handler is None:
            return HttpResponseBadRequest("Unknown group action.")
        if any(
            parse_pk(request.POST[key]) is None
            for key in ("group", "member")
            if key in request.POST
        ):
            return HttpResponseBadRequest("Unknown group or member.")
        handler(request, tournament)
        return None

    def _create(self, request, tournament):
        name = " ".join((request.POST.get("name") or "").split())
        purpose = request.POST.get("purpose")
        if not 0 < len(name) <= GROUP_NAME_MAX:
            messages.error(request, f"A group needs a name of 1 to {GROUP_NAME_MAX} characters.")
        elif tournament.approval_groups.filter(name=name).exists():
            messages.error(request, f'There is already a group called "{name}".')
        elif purpose not in dict(group_purposes()):
            messages.error(request, "Pick what the group is for.")
        else:
            if purpose == ApprovalGroup.Kind.JUNIOR_EXECS:
                fields = {"kind": ApprovalGroup.Kind.JUNIOR_EXECS}
            else:
                fields = {"side": purpose}
            ApprovalGroup.objects.create(tournament=tournament, name=name, **fields)
            messages.success(request, f'Created the group "{name}".')

    def _add(self, request, tournament):
        group = get_object_or_404(tournament.approval_groups, pk=request.POST.get("group"))
        email = (request.POST.get("email") or "").strip()
        user = get_user_model().objects.filter(email__iexact=email).first() if email else None
        if user is None or not may_join_group(user, tournament):
            messages.error(request, "Only someone already in this tournament can join a group.")
            return
        _, created = ApprovalGroupMember.objects.get_or_create(group=group, user=user)
        if created:
            messages.success(request, f"Added {user.email} to {group.name}.")
        else:
            messages.info(request, f"{user.email} is already in {group.name}.")

    def _remove(self, request, tournament):
        member = get_object_or_404(
            ApprovalGroupMember, pk=request.POST.get("member"), group__tournament=tournament
        )
        member.delete()

    def _delete(self, request, tournament):
        group = get_object_or_404(tournament.approval_groups, pk=request.POST.get("group"))
        group.delete()
        messages.success(request, f'Deleted the group "{group.name}".')


class ApplicationRemindDraftsView(_SettingsWrite):
    """Remind volunteers with an unsent draft now (``core.people.drafts``): all of them, or the
    one posted as ``draft``. For anyone who manages volunteers, of any league or sport."""

    required_caps = Cap.VOLUNTEERS_MANAGE
    done = "tournament:applications_drafts"

    def _apply(self, request, tournament):
        posted = request.POST.get("draft")
        only = parse_pk(posted)
        if posted is not None and only is None:
            return HttpResponseBadRequest("Unknown draft.")
        count = remind_drafts(tournament, request.user, only=only)
        messages.success(request, f"Queued {count} draft reminder{'' if count == 1 else 's'}.")
        return None
