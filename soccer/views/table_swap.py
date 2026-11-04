"""Host action: move the remaining matches of a broken table to another one (R12).

``schedule.edit``. GET shows the form; POST ``preview`` judges every match with the real
checks (and rolls back), listing clashes: hard ones refuse that match, soft ones are ticked
per match; POST ``apply`` does it under the tournament lock. See ``soccer.table_swap``.
"""

import zoneinfo

from django.contrib import messages
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views import View

from core.mixins import CapabilityRequiredMixin
from core.roles import Cap, Sport
from soccer.schedule_forms import TableSwapForm
from soccer.table_swap import (
    NEEDS_CONFIRM,
    REFUSED,
    TableSwapError,
    run_swap,
)


class TableSwapView(CapabilityRequiredMixin, View):
    required_caps = Cap.SCHEDULE_EDIT
    capability_sport = Sport.SOCCER
    template_name = "soccer/table_swap.html"

    def _form(self, data=None, initial=None):
        return TableSwapForm(data, initial=initial, tournament=self.tournament)

    def _render(self, form, plan=None, confirmed=(), status=200):
        return render(
            self.request,
            self.template_name,
            {
                "tournament": self.tournament,
                "form": form,
                "plan": plan,
                "confirmed": {str(pk) for pk in confirmed},
                "tz_name": self.tournament.timezone,
                "needs_confirm": NEEDS_CONFIRM,
                "refused": REFUSED,
                "caps": self.staff.caps(sport=Sport.SOCCER),
            },
            status=status,
        )

    def get(self, request, *args, **kwargs):
        tz = zoneinfo.ZoneInfo(self.tournament.timezone)
        now = timezone.now().astimezone(tz).replace(second=0, microsecond=0)
        initial = {"since": now, "availability": "move"}
        if request.GET.get("source", "").isdigit():
            initial["source"] = int(request.GET["source"])
        return self._render(self._form(initial=initial))

    def _allowed(self):
        staff = self.staff
        return lambda match: Cap.SCHEDULE_EDIT in staff.caps(match.stage.league)

    def _may_change_availability(self, *tables):
        from core.views.calendar import may_write_field

        return all(may_write_field(self.staff, table, self.tournament) for table in tables)

    def post(self, request, *args, **kwargs):
        form = self._form(request.POST)
        if not form.is_valid():
            return self._render(form, status=400)
        data = form.cleaned_data
        apply = request.POST.get("action") == "apply"
        confirm = [int(pk) for pk in request.POST.getlist("confirm") if pk.isdigit()]
        source, target = data["source"], data["target"]
        try:
            plan = run_swap(
                self.tournament,
                source,
                target,
                data["since"],
                mode=data["availability"],
                confirm_pks=confirm,
                actor=request.user,
                apply=apply,
                allowed=self._allowed(),
                may_change_availability=self._may_change_availability(source, target),
            )
        except TableSwapError as exc:
            messages.error(request, str(exc))
            return self._render(form, status=400)
        if not apply:
            return self._render(form, plan, confirm)
        moved = len(plan.moved)
        left = len(plan.rows) - moved
        text = (
            f"Moved {moved} match{'es' if moved != 1 else ''} from {source.name} to {target.name}."
        )
        if left:
            codes = ", ".join(row.match.code for row in plan.rows if row.status != "moved")
            messages.warning(
                request,
                f"{text} {left} stayed on {source.name} and need a decision: {codes}.",
            )
        else:
            messages.success(request, text)
        if left:
            return redirect(
                f"{reverse('soccer:table_swap', kwargs={'slug': self.tournament.slug})}"
                f"?source={source.pk}"
            )
        return redirect("tournament:calendar", slug=self.tournament.slug)
