"""What the buttons of a volunteer application post, on any page that shows one: the decision
(``core.people.decisions``), a comment (``core.people.comments``) and the rejection e-mail of a veto
(``core.people.rejection_notice``)."""

from functools import cached_property
from urllib.parse import urlencode

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect
from django.views.generic import TemplateView, View

from core.archive import lock_tournament
from core.mail.volunteer_texts import address, rejection_text
from core.mixins import RoleRequiredMixin
from core.people.approval import STEPS, A, Refused, rights_changed_message
from core.people.approval_models import PersonComment
from core.people.approvers import Approver, notice_handlers
from core.people.comments import add_comment
from core.people.decisions import take_decision
from core.people.models import Person
from core.people.rejection_notice import (
    NoticeNotSent,
    open_rejection_notices,
    send_rejection_notice,
    skip_rejection_notice,
)
from core.people.slot_manager import SlotManagerNoticeMixin
from core.roles import Cap
from core.web.nav import safe_next_url


class _ApplicationDeciderMixin(RoleRequiredMixin):
    """Who may decide an application: organizers, the committees of the wished leagues' sports,
    the members of an approval group and, if the tournament allows it, its volunteers holding a
    role of a wished sport (``core.people.approvers.Approver.kind``)."""

    @cached_property
    def target(self) -> Person:
        # Scoped to the URL tournament so a foreign pk 404s.
        return get_object_or_404(self.tournament.people, pk=self.kwargs["pk"])

    @cached_property
    def approver(self) -> Approver:
        return Approver(self.request.user, self.tournament, self.staff)

    def has_required_role(self) -> bool:
        return self.approver.kind(self.target) is not None

    def permission_denied_message(self) -> str:
        return (
            "Only the tournament's organizers, the committee of the wished league's sport and "
            "(if the organizers allow it) its other volunteers can decide a volunteer application."
        )

    def _home(self, tab="applications") -> str:
        """Where to go when the posting page sent no ``next``: the applications ``tab`` for those
        who see Volunteer applications, else the dashboard (a group member or a peer)."""
        name = tab if Cap.STAFF_GRANT in self.staff.caps() else "dashboard"
        return self.url(f"tournament:{name}")

    def _back(self):
        """Back to the page that posted, if its ``next`` is safe; else :meth:`_home`."""
        return redirect(safe_next_url(self.request) or self._home())


class _ApplicationApproverMixin(_ApplicationDeciderMixin):
    """Only an approver of the application (``core.people.approvers``): a volunteer who decides
    as a peer approves and does nothing else."""

    def has_required_role(self) -> bool:
        return bool(self.approver.sides(self.target))

    def permission_denied_message(self) -> str:
        return (
            "Only the approvers of a volunteer application can comment on it or handle its "
            "rejection notice."
        )


class ApplicationDecideView(_ApplicationDeciderMixin, SlotManagerNoticeMixin, View):
    """POST ``decision=approve|hold|confirm|decline|lift`` and ``seen`` on one application the
    caller may decide (``core.people.decisions.take_decision``); with an approval, ``roles`` (role
    ids; ``roles_shown`` says the picker was posted) and ``accommodation_block``."""

    http_method_names = ["post"]

    def post(self, request, *args, **kwargs):
        post = request.POST
        if post.get("decision") not in STEPS:
            return self._back()
        try:
            outcome = take_decision(
                request.user,
                self.target,
                post["decision"],
                seen=post.get("seen"),
                picked=post.getlist("roles") if post.get("roles_shown") else None,
                block=post.get("accommodation_block"),
            )
        except Refused as exc:
            messages.info(request, str(exc))
            return self._back()
        person = outcome.person
        if outcome.decision.action == A.VETO:
            messages.info(request, f"Vetoed the application from {person.full_name}.")
            return self._to_rejection(person)
        if outcome.decision.action == A.LIFT_VETO:
            messages.info(request, f"Lifted the veto on the application from {person.full_name}.")
        elif outcome.accepted:
            messages.success(
                request,
                f"Approved {person.full_name}: now a volunteer"
                + (" and a referee." if outcome.referee else "."),
            )
        else:
            messages.info(
                request,
                f"Approved {person.full_name} for now. A volunteer of the other side has "
                f"{person.tournament.approval_hold_hours} hours to confirm it; otherwise it is "
                "accepted with the roles you ticked when the hold runs out.",
            )
        for text in outcome.warnings:
            messages.warning(request, text)
        return self._back()

    def _to_rejection(self, person):
        """On to the rejection e-mail of the veto just made, which an approver sends or skips;
        it returns to the page the veto came from."""
        url = self.url("tournament:application_rejection", pk=person.pk)
        back = safe_next_url(self.request)
        return redirect(f"{url}?{urlencode({'next': back})}" if back else url)


class ApplicationCommentView(_ApplicationApproverMixin, View):
    """POST ``body`` and ``visibility`` to comment on one application the caller approves
    (``core.people.comments``)."""

    http_method_names = ["post"]
    MAX_LENGTH = 2000

    def post(self, request, *args, **kwargs):
        body = (request.POST.get("body") or "").strip()
        visibility = request.POST.get("visibility") or PersonComment.Visibility.SHARED
        if not 0 < len(body) <= self.MAX_LENGTH or visibility not in PersonComment.Visibility:
            messages.error(request, "A comment needs 1 to 2000 characters and a valid visibility.")
            return self._back()
        try:
            with transaction.atomic():
                tournament = lock_tournament(self.tournament.pk)
                # The application and the caller's rights as they are now: the check before
                # the lock read their groups and roles as they were then.
                person = tournament.people.filter(pk=self.target.pk).first()
                if person is None:
                    raise PermissionDenied(
                        f"The application from {self.target.full_name} was deleted."
                    )
                add_comment(Approver(request.user, tournament), person, body, visibility)
        except PermissionDenied as exc:
            messages.error(request, str(exc))
        return self._back()


class ApplicationRejectionView(_ApplicationApproverMixin, TemplateView):
    """The rejection e-mail of one declined application (``core.mail.volunteer_texts``). GET
    shows its text for editing. POST ``action=send`` sends the approver's ``subject`` and
    ``body``; ``action=skip`` keeps it as a to-do, with the ``skip_note`` why and, in
    ``skip_asked``, another approver asked to look. Both post the ``notice`` the editor showed:
    once another one waits (the veto was lifted and the applicant vetoed again), nothing is
    done. Nothing reaches the applicant until an approver sends it, and a notice whose mail did
    not go out stays open."""

    template_name = "people/application_rejection.html"
    http_method_names = ["get", "post"]

    def _notice(self):
        return open_rejection_notices(self.tournament).filter(person=self.target).first()

    def _handlers(self) -> list:
        """Whom a skip may ask to look: the others who may act on this notice."""
        mine = self.request.user.pk
        return [user for user in notice_handlers(self.tournament, self.target) if user.pk != mine]

    def _editor(self, notice, subject, body, *, note: str, asked: str):
        return self.render_to_response(
            self.get_context_data(
                person=self.target,
                notice=notice,
                to=address(self.target),
                subject=subject,
                body=body,
                note=note,
                asked=asked,
                handlers=[(str(u.pk), u.get_full_name() or u.email) for u in self._handlers()],
                back=safe_next_url(self.request) or self._home("applications_declined"),
            )
        )

    def get(self, request, *args, **kwargs):
        notice = self._notice()
        if notice is None:
            messages.info(request, "No rejection notice is waiting for this applicant.")
            return self._back()
        text = rejection_text(self.tournament)
        asked = str(notice.skip_asked_id or "")
        return self._editor(
            notice, text.subject, text.html_body, note=notice.skip_note, asked=asked
        )

    def post(self, request, *args, **kwargs):
        action = request.POST.get("action")
        note = (request.POST.get("skip_note") or "").strip()[:500]
        picked = request.POST.get("skip_asked") or ""
        asked = None
        if action == "skip" and picked:
            asked = next((u for u in self._handlers() if str(u.pk) == picked), None)
            if asked is None:
                messages.error(request, "Choose someone who handles this rejection notice.")
                return self._editor(
                    self._notice(),
                    request.POST.get("subject", ""),
                    request.POST.get("body", ""),
                    note=note,
                    asked="",
                )
        skipped = False
        with transaction.atomic():
            tournament = lock_tournament(self.tournament.pk)
            decision = self._notice()
            if decision is not None and not Approver(request.user, tournament).sides(
                decision.person
            ):
                messages.error(request, rights_changed_message(decision.person))
                return self._back()
            shown = decision is not None and str(decision.pk) == request.POST.get("notice")
            if shown and action == "skip":
                skipped = skip_rejection_notice(decision, by=request.user, note=note, asked=asked)
        if decision is None:
            messages.error(request, "No rejection notice is waiting for this applicant.")
        elif not shown:
            messages.error(
                request,
                f"The rejection notice for {self.target.full_name} changed while your page was "
                "open, so nothing was done. Look at it again.",
            )
        elif action == "skip":
            if skipped:
                messages.success(request, "Skipped the rejection notice.")
        elif action == "send":
            # Sent once the tournament lock is let go, so a slow mail server holds up only a
            # lift of this veto or an archive, which wait for the notice's row lock. It lets
            # only one of two approvers send it.
            if not self._send(request, decision):  # keep what was typed
                return self._editor(
                    decision,
                    request.POST.get("subject", ""),
                    request.POST.get("body", ""),
                    note=note,
                    asked=picked,
                )
        else:
            messages.error(request, "Choose send or skip.")
        return self._back()

    def _send(self, request, decision) -> bool:
        """Whether the notice is settled. False leaves the editor open: a text is missing, or
        the mail did not go out and the notice stays open."""
        subject = " ".join((request.POST.get("subject") or "").split())
        body = (request.POST.get("body") or "").strip()
        if not subject or not body:
            messages.error(request, "A rejection notice needs a subject and a body.")
            return False
        try:
            if send_rejection_notice(decision, subject, body, by=request.user):
                messages.success(request, "Sent the rejection notice.")
            else:
                messages.warning(
                    request,
                    f"The rejection e-mail for {self.target.full_name} was not sent: it went "
                    "out already, or the veto was lifted, or the tournament was archived.",
                )
        except NoticeNotSent:
            messages.error(
                request,
                "The rejection e-mail could not be sent. The notice stays open: try again, or "
                "skip it for now.",
            )
            return False
        return True
