"""The Interviewers tab: who interviews which team. "Assign" fills every team up to
*interviewers per team* (``interviews.assign``); single assignments are added and removed by
hand, a conflict of interest only with a ticked confirmation (logged)."""

from django.contrib import messages
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect
from django.utils.translation import gettext as _
from django.utils.translation import ngettext
from django.views.generic import TemplateView

from core.activity.audit import audit_context
from core.ids import parse_pk
from core.mixins import TournamentLockedPostMixin
from documents.conflicts import conflict_reasons
from interviews.assign import apply_proposal, build_proposal, interviewer_users
from interviews.forms import AssignForm
from interviews.hub import InterviewsTabMixin, LeagueFilterMixin, interview_slots
from interviews.models import InterviewAssignment
from interviews.nav import ASSIGNMENTS_LIST


def _name(user) -> str:
    return user.get_full_name() or user.email


def short_text(count: int, need: int) -> str:
    """How many teams have fewer than ``need`` interviewers: a plural for each number."""
    if need == 1:
        return ngettext(
            "%(count)s team has fewer than %(need)s interviewer: %(teams)s. Give more people "
            "the Interviewer role, or assign by hand.",
            "%(count)s teams have fewer than %(need)s interviewer: %(teams)s. Give more people "
            "the Interviewer role, or assign by hand.",
            count,
        )
    return ngettext(
        "%(count)s team has fewer than %(need)s interviewers: %(teams)s. Give more people "
        "the Interviewer role, or assign by hand.",
        "%(count)s teams have fewer than %(need)s interviewers: %(teams)s. Give more people "
        "the Interviewer role, or assign by hand.",
        count,
    )


class AssignmentsView(
    LeagueFilterMixin, TournamentLockedPostMixin, InterviewsTabMixin, TemplateView
):
    template_name = "interviews/assignments.html"
    active_tab = "assignments"
    list_key = ASSIGNMENTS_LIST
    interview_filter = True

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        leagues, shown, spec, state = self.filtered()
        cards, total, count = [], 0, 0
        for league, interview in interview_slots(leagues):
            teams = list(league.teams.order_by("name")) if interview else []
            total += len(teams)
            if not self.card_shown(state, shown, league, interview):
                continue
            count += len(teams)
            card = {"league": league, "interview": interview}
            if interview is not None:
                assigned: dict[int, list] = {}
                for row in (
                    InterviewAssignment.objects.filter(interview=interview)
                    .select_related("interviewer")
                    .order_by("interviewer__first_name", "interviewer__last_name")
                ):
                    assigned.setdefault(row.team_id, []).append(row)
                by_hand = interviewer_users(league, by_hand=True)
                interviewers = interviewer_users(league)
                holders = {user.pk for user in by_hand}  # the committee may score too
                for rows in assigned.values():
                    for row in rows:
                        row.lapsed = row.interviewer_id not in holders
                card.update(
                    rows=[
                        {
                            "team": team,
                            "assignments": assigned.get(team.pk, []),
                            "short": len(assigned.get(team.pk, []))
                            < interview.interviewers_per_team,
                        }
                        for team in teams
                    ],
                    interviewers=interviewers,
                    by_hand=by_hand,
                    form=AssignForm(
                        league=league, interviewers=by_hand, auto_id=f"a{interview.pk}-%s"
                    ),
                )
            cards.append(card)
        ctx.update(
            cards=cards,
            hub_url=self.url("interviews:hub"),
            **self.filter_context(leagues, spec, state, shown=count, total=total),
        )
        return ctx

    def back(self, interview):
        return redirect(self.url("interviews:assignments") + f"#interview-{interview.pk}")

    def locked_post(self, request, *args, **kwargs):
        handler = {"assign": self._assign, "add": self._add, "remove": self._remove}.get(
            request.POST.get("action")
        )
        if handler is None:
            raise Http404
        return handler(request, self.interview(parse_pk(request.POST.get("interview", "")) or 0))

    def _assign(self, request, interview):
        proposal = build_proposal(interview)
        created = apply_proposal(interview, proposal)
        abbrev = interview.league.abbrev
        messages.success(
            request,
            ngettext(
                "Assigned %(count)s interviewer in %(league)s.",
                "Assigned %(count)s interviewers in %(league)s.",
                created,
            )
            % {"count": created, "league": abbrev},
        )
        if proposal.short:
            need = interview.interviewers_per_team
            names = ", ".join(team.name for team in proposal.short)
            messages.warning(
                request,
                short_text(len(proposal.short), need)
                % {"count": len(proposal.short), "need": need, "teams": names},
            )
        return self.back(interview)

    def _add(self, request, interview):
        league = interview.league
        form = AssignForm(
            request.POST,
            league=league,
            interviewers=interviewer_users(league, by_hand=True),
        )
        if not form.is_valid():
            messages.error(request, "; ".join(e for errs in form.errors.values() for e in errs))
            return self.back(interview)
        users, teams = form.cleaned_data["interviewer"], list(form.cleaned_data["team"])
        confirm = request.POST.get("confirm_conflict") == "1"
        conflicts = {user.pk: conflict_reasons(user, league, teams) for user in users}
        unconfirmed = [
            _("%(person)s has a conflict of interest with %(team)s (%(reasons)s)")
            % {
                "person": _name(user),
                "team": team.name,
                "reasons": "; ".join(str(reason) for reason in reasons),
            }
            for user in users
            for team in teams
            if (reasons := conflicts[user.pk].get(team.pk))
        ]
        if unconfirmed and not confirm:
            messages.warning(
                request,
                _(
                    "%(conflicts)s. Nothing was assigned. Tick the confirmation to assign them "
                    "anyway."
                )
                % {"conflicts": "; ".join(unconfirmed)},
            )
            return self.back(interview)
        created = 0
        with transaction.atomic():
            for user in users:
                for team in teams:
                    confirmed = team.pk in conflicts[user.pk]
                    with audit_context(
                        additional_data={"conflict_confirmed": {"interviewer": user.email}}
                        if confirmed
                        else None
                    ):
                        row, new = InterviewAssignment.objects.get_or_create(
                            interview=interview,
                            team=team,
                            interviewer=user,
                            defaults={"conflict_confirmed": confirmed},
                        )
                        if confirmed and not row.conflict_confirmed:
                            row.conflict_confirmed = True
                            row.save(update_fields=["conflict_confirmed"])
                    created += new
        messages.success(
            request,
            ngettext(
                "Added %(count)s assignment in %(league)s.",
                "Added %(count)s assignments in %(league)s.",
                created,
            )
            % {"count": created, "league": league.abbrev},
        )
        return self.back(interview)

    def _remove(self, request, interview):
        row = get_object_or_404(
            InterviewAssignment.objects.select_related("interviewer", "team"),
            pk=parse_pk(request.POST.get("assignment", "")) or 0,
            interview=interview,
        )
        row.delete()
        messages.success(
            request,
            _(
                "%(person)s no longer interviews %(team)s. A score they gave stays stored but no "
                "longer counts."
            )
            % {"person": _name(row.interviewer), "team": row.team.name},
        )
        return self.back(interview)
