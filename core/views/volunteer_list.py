"""``/volunteer/``: the tournaments someone can volunteer at, and the join code entry."""

from django.db.models import Q
from django.shortcuts import redirect
from django.views.generic import TemplateView

from core.models import Tournament
from core.people.applications import applications_closed
from core.scopes import linked_tournaments
from core.views.join import JoinCodeForm
from core.web.current_things import (
    application_state,
    current_applications,
    is_over,
    todo_badge,
    volunteer_page_url,
)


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
        applications = {thing.tournament.pk: thing for thing in current_applications(user)}
        tournaments = Tournament.objects.filter(
            Q(is_public=True) | Q(pk__in=linked_tournaments(user, self.request)),
            is_archived=False,
        ).order_by("start_date", "name")
        rows = [
            self._row(tournament, applications.get(tournament.pk))
            for tournament in tournaments
            if not is_over(tournament)
        ]
        return super().get_context_data(rows=rows, **kwargs)

    def _row(self, tournament, application) -> dict:
        row = {"tournament": tournament, "url": volunteer_page_url(tournament)}
        if application is not None:
            return row | {
                "state": application_state(application.person),
                "badge": todo_badge(application, self.request.user),
            }
        return row | {
            # The slot manager's tournaments: the volunteer page leads there.
            "open": tournament.accepts_volunteer_requests
            or (tournament.uses_slot_manager and tournament.is_public),
            "close_on": None
            if tournament.uses_slot_manager
            else tournament.volunteer_applications_close_on,
            "late": applications_closed(tournament),
        }
