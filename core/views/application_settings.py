"""The changes the Settings tab of Volunteer applications posts: the decision rules, the
response times of the volunteer to-dos, the LOC of an international event, the privacy
notice and the mail about its change (organizers), and the draft reminder (anyone who manages
volunteers). Each change runs under the tournament lock and an archived tournament refuses it."""

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.html import format_html_join
from django.views.generic import TemplateView, View

from core.archive import lock_tournament
from core.forms.application_settings import ApplicationRulesForm, ResponseTimesForm
from core.forms.notice import NoticeForm
from core.ids import parse_pk
from core.mixins import CapabilityRequiredMixin
from core.people.approval_models import ApprovalGroup, ApprovalGroupMember, ApprovalMode
from core.people.approvers import has_loc, may_join_group
from core.people.consent import NOTICE_TOO_LONG, mail_notice_change
from core.people.drafts import remind_drafts, unsent_drafts
from core.regions import region_choices
from core.roles import Cap
from core.scopes import staff_snapshot
from core.views.applications import application_tabs
from core.web.nav import safe_next_url

GROUP_NAME_MAX = 60
Kind = ApprovalGroup.Kind
#: What a LOC group without a host region does (``ApprovalGroup``).
NO_REGION = "None: only notes, beds and messages"


class ApplicationSettingsView(CapabilityRequiredMixin, TemplateView):
    """The Settings tab of Volunteer applications (organizers)."""

    template_name = "people/applications_settings.html"
    required_caps = Cap.TOURNAMENT_VOLUNTEERS_MANAGE

    def get_context_data(self, **kwargs):
        organizer = self.holds(Cap.TOURNAMENT_SETTINGS)
        return super().get_context_data(
            tabs=application_tabs(self, "settings"),
            is_organizer=organizer,
            rules_form=ApplicationRulesForm(instance=self.tournament) if organizer else None,
            times_form=ResponseTimesForm(instance=self.tournament) if organizer else None,
            loc_groups=self._groups(Kind.LOC),
            junior_groups=self._groups(Kind.JUNIOR_EXECS),
            draft_count=unsent_drafts(self.tournament).count(),
            international=self.tournament.approval_mode == ApprovalMode.INTERNATIONAL,
            has_loc=has_loc(self.tournament),
            no_region=NO_REGION,
            regions=[("", NO_REGION), *region_choices()],
            **kwargs,
        )

    def _groups(self, kind):
        return self.tournament.approval_groups.filter(kind=kind).prefetch_related("members__user")


class _SettingsWrite(CapabilityRequiredMixin, View):
    """A change posted from the Settings tab: POST only, under the tournament lock."""

    http_method_names = ["post"]
    done = "tournament:applications_settings"

    def post(self, request, *args, **kwargs):
        with transaction.atomic():
            tournament = lock_tournament(self.tournament.pk)
            # The check before the lock read the caller's roles as they were then.
            staff = staff_snapshot(request.user, tournament)
            if self.required_cap("POST") not in staff.caps():
                raise PermissionDenied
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
            (f"{form.fields[name].label}: " if label_errors and name in form.fields else "", error)
            for name, errs in form.errors.items()
            for error in errs
        ]
        messages.error(request, format_html_join(" ", "{}{}", errors))  # an error may hold a link
        return False, None


class ApplicationRulesView(_SettingsWrite):
    """The volunteer rules (``core.forms.application_settings.ApplicationRulesForm``)."""

    required_caps = Cap.TOURNAMENT_SETTINGS

    def _apply(self, request, tournament):
        form = ApplicationRulesForm(request.POST, instance=tournament)
        _saved, conflict = self._save_settings_form(
            request, form, success_msg="Saved the volunteer rules.", label_errors=True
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

    done = "tournament:applications_form"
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

    done = "tournament:applications_form"
    required_caps = Cap.TOURNAMENT_SETTINGS

    def _apply(self, request, tournament):
        count = mail_notice_change(tournament, request.user)
        messages.success(
            request,
            f"Queued {count} email{'' if count == 1 else 's'} about the changed privacy notice.",
        )


class ApplicationGroupsView(_SettingsWrite):
    """The LOC, one group per host region, and the junior execs of an international event:
    ``create``, ``region``,
    ``add`` a member by e-mail, ``remove`` a member or ``delete`` a group. Only someone already in
    the tournament can join."""

    required_caps = Cap.TOURNAMENT_SETTINGS

    def _apply(self, request, tournament):
        handler = {
            "create": self._create,
            "region": self._region,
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
        junior = request.POST.get("kind") == Kind.JUNIOR_EXECS
        region = "" if junior else request.POST.get("region") or ""
        if junior and tournament.approval_mode != ApprovalMode.INTERNATIONAL:
            messages.error(request, "Only an international tournament has junior execs.")
        elif not junior and not has_loc(tournament):
            messages.error(
                request, "This tournament has no LOC: switch its approval step on first."
            )
        elif not 0 < len(name) <= GROUP_NAME_MAX:
            messages.error(request, f"A group needs a name of 1 to {GROUP_NAME_MAX} characters.")
        elif tournament.approval_groups.filter(name=name).exists():
            messages.error(request, f'There is already a group called "{name}".')
        elif region and region not in dict(region_choices()):
            messages.error(request, "Pick the host region.")
        else:
            ApprovalGroup.objects.create(
                tournament=tournament,
                name=name,
                region=region,
                kind=Kind.JUNIOR_EXECS if junior else Kind.LOC,
            )
            messages.success(request, f'Created the group "{name}".')

    def _region(self, request, tournament):
        group = get_object_or_404(
            tournament.approval_groups, pk=request.POST.get("group"), kind=Kind.LOC
        )
        region = request.POST.get("region") or ""
        if region and region not in dict(region_choices()):
            messages.error(request, "Pick the host region.")
            return
        group.region = region
        group.save(update_fields=["region"])
        messages.success(request, f"Saved the region of {group.name}.")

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
    one posted as ``draft``. For the organizers, who alone see the drafts."""

    required_caps = Cap.TOURNAMENT_VOLUNTEERS_MANAGE
    done = "tournament:applications_drafts"

    def _apply(self, request, tournament):
        posted = request.POST.get("draft")
        only = parse_pk(posted)
        if posted is not None and only is None:
            return HttpResponseBadRequest("Unknown draft.")
        count = remind_drafts(tournament, request.user, only=only)
        messages.success(request, f"Queued {count} draft reminder{'' if count == 1 else 's'}.")
        return None
