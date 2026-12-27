"""``/volunteer/``: the tournaments someone can volunteer at, and the join code entry."""

from datetime import UTC, datetime, timedelta

from django.db.models import Q
from django.shortcuts import redirect
from django.views.generic import TemplateView

from core.models import Tournament
from core.people.applications import applications_closed
from core.people.models import Person
from core.people.slot_manager import slot_manager_url
from core.scopes import linked_tournaments, tournaments_editable_by
from core.views.join import JoinCodeForm
from core.web.current_things import application_state, todo_badge, volunteer_page_url
from core.web.landing import is_over


class VolunteerListView(TemplateView):
    """Every tournament that is not over: the public ones, and the private ones the caller is
    linked to. ``?code=…`` hops to ``/join/<code>/``, or shows what is wrong with the code."""

    template_name = "people/volunteer_list.html"

    def get(self, request, *args, **kwargs):
        form = JoinCodeForm(request.GET) if "code" in request.GET else JoinCodeForm()
        if form.is_bound and form.is_valid():
            return redirect("core:join_code", code=form.cleaned_data["code"])
        return self.render_to_response(self.get_context_data(form=form))

    def get_context_data(self, **kwargs):
        user = self.request.user
        # Every zone's today lies within a day of UTC's; ``is_over`` is the exact check.
        nearby = Tournament.objects.filter(
            Q(is_public=True) | Q(pk__in=linked_tournaments(user, self.request)),
            is_archived=False,
            end_date__gte=datetime.now(UTC).date() - timedelta(days=1),
        ).order_by("start_date", "name")
        tournaments = [tournament for tournament in nearby if not is_over(tournament)]
        people, organized = {}, set()
        if user.is_authenticated:
            # Applied or added by hand: the volunteer page is the same for both.
            records = user.person_records.filter(tournament__in=tournaments)
            people = {p.tournament_id: p for p in records.select_related("tournament")}
            organized = set(tournaments_editable_by(user).values_list("pk", flat=True))
        rows = [
            self._row(tournament, people.get(tournament.pk), tournament.pk in organized)
            for tournament in tournaments
        ]
        return super().get_context_data(rows=rows, **kwargs)

    def _row(self, tournament, person, organizes) -> dict:
        """The row says what the volunteer page would: it takes no application from someone
        declined, nor from a host or admin."""
        row = {"tournament": tournament, "url": volunteer_page_url(tournament)}
        if person is not None and person.status == Person.Status.DECLINED:
            return row | {"declined": True}
        if person is not None:
            return row | {"state": application_state(person), "badge": todo_badge(person)}
        if organizes:
            return row | {"organizes": True}
        return row | {
            # The slot manager's tournaments: the volunteer page leads there, once it has a link.
            "open": tournament.accepts_volunteer_requests
            or (tournament.uses_slot_manager and tournament.is_public and bool(slot_manager_url())),
            "close_on": None
            if tournament.uses_slot_manager
            else tournament.volunteer_applications_close_on,
            "late": applications_closed(tournament),
        }
