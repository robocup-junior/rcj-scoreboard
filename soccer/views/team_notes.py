"""Committee review of a soccer result comment, one decision per team
(``inspection.team_notes``)."""

from django.views.generic import View

from core.archive_views import TournamentLockedPostMixin
from core.mixins import CapabilityRequiredMixin
from core.roles import Cap
from inspection.team_notes import NoteReviewMixin
from soccer.inspection_gate import KIND
from soccer.views.match_edit import MatchMixin


class MatchNoteReviewView(
    NoteReviewMixin, TournamentLockedPostMixin, MatchMixin, CapabilityRequiredMixin, View
):
    required_caps = Cap.RESULTS_CORRECT
    match_select_related = ("stage__league__tournament", "home_team", "away_team", "field")
    kind = KIND
    template_name = "soccer/match_note_review.html"
    readers = "referees"

    def capability_league(self):
        return self.get_match().stage.league

    def get_occasion(self):
        return self.get_match()

    def review_teams(self, match):
        return (match.home_team, match.away_team)

    def is_reviewable(self, match):
        return match.is_reopenable

    def marked_teams(self, match):
        return {
            team_id
            for team_id, marked in (
                (match.home_team_id, match.comment_about_home),
                (match.away_team_id, match.comment_about_away),
            )
            if marked
        }

    def nothing_to_review(self, match):
        return self.dashboard("There is no result comment to review for this match.")

    def occasion_label(self, match):
        return match.label

    def done_url(self, match):
        return self.edit_url(match)

    def review_context(self, match, **context):
        return self.get_context_data(match=match, **context)
