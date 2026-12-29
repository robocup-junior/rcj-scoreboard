"""The PDFs behind the badge previews on Teams and Everyone: the badges a POST picks from the same
rows the preview lists (its query). They write nothing, so they work on an archived tournament."""

from django.core.exceptions import PermissionDenied

from core.people.role_tokens import attach_role_summaries
from core.roles import Cap
from core.views.badges import badge_pdf, people_list_badges
from core.views.people import PeopleListView
from core.views.team import TournamentTeamListView


class TeamBadgesPdfView(TournamentTeamListView):
    """Only the leagues where the user reads contacts (``teams.pii.view``) are on it."""

    http_method_names = ["post"]
    allow_when_archived = True

    def wants_badges(self) -> bool:
        return True

    def check_write_permission(self):
        if Cap.TEAMS_PII_VIEW not in self.staff.caps():
            raise PermissionDenied

    def post(self, request, *args, **kwargs):
        ctx = self.get_context_data(**kwargs)
        return badge_pdf(request, self.tournament, ctx["badges"])


class PeopleBadgesPdfView(PeopleListView):
    """For the sport (``?sport=``) and filters of the preview."""

    required_caps = Cap.VOLUNTEERS_MANAGE
    http_method_names = ["post"]
    allow_when_archived = True

    def post(self, request, *args, **kwargs):
        people = list(self.get_queryset())
        attach_role_summaries(people, self.options)
        return badge_pdf(request, self.tournament, people_list_badges(self, people))
