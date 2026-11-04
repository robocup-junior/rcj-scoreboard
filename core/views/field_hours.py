"""The bulk field-hours editor (W-11): ``fields/hours/``. The rules live in ``core.field_hours``."""

from django.contrib import messages
from django.shortcuts import redirect, render
from django.views.generic import TemplateView

from core import field_hours
from core.archive_views import TournamentLockedPostMixin
from core.mixins import CapabilityRequiredMixin
from core.models import Field
from core.numbering import natural_name_key
from core.roles import Cap
from core.views.calendar import may_write_field


class FieldHoursView(TournamentLockedPostMixin, CapabilityRequiredMixin, TemplateView):
    template_name = "field/hours.html"
    required_caps = Cap.TOURNAMENT_FIELDS_MANAGE

    def _rows(self):
        fields = sorted(
            Field.objects.filter(tournament=self.tournament).prefetch_related(
                "availability", "leagues"
            ),
            key=natural_name_key,
        )
        # Hosts see every table; anyone else only the ones the Fields pages let them change.
        fields = [f for f in fields if may_write_field(self.staff, f, self.tournament)]
        return field_hours.grid(fields, field_hours.days_of(self.tournament))

    def _render(self, rows, *, errors=(), post=None, status=200):
        return render(
            self.request,
            self.template_name,
            self.get_context_data(
                rows=rows,
                days=field_hours.days_of(self.tournament),
                errors=list(errors),
                posted=post,
            ),
            status=status,
        )

    def get(self, request, *args, **kwargs):
        return self._render(self._rows())

    def post(self, request, *args, **kwargs):
        rows = self._rows()
        days = field_hours.days_of(self.tournament)
        planned = field_hours.plan(request.POST, rows, days)
        if planned.errors:
            return self._render(rows, errors=planned.errors, post=request.POST, status=400)
        counts = field_hours.apply(planned.changes)
        if not planned.changes:
            messages.info(request, "Nothing changed: the hours were already like that.")
        else:
            parts = []
            if counts["set"]:
                parts.append(
                    f"hours set on {counts['set']} field-day{'s' if counts['set'] != 1 else ''}"
                )
            if counts["closed"]:
                parts.append(
                    f"{counts['closed']} field-day{'s' if counts['closed'] != 1 else ''} closed"
                )
            messages.success(request, "Saved: " + ", ".join(parts) + ".")
            stranded = field_hours.stranded_matches(
                self.tournament, {c[0].pk for c in planned.changes}
            )
            if stranded:
                messages.warning(
                    request,
                    f"{stranded} scheduled match{'es' if stranded != 1 else ''} now sit outside "
                    "their field's hours. They stay where they are; move them or open the field longer.",
                )
        return redirect("tournament:field_hours", slug=self.tournament.slug)
