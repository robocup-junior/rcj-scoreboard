"""Committee review of a result comment, one decision per team."""

from django import forms
from django.contrib import messages
from django.shortcuts import redirect, render
from django.views.generic import View

from core.archive_views import TournamentLockedPostMixin
from core.mixins import CapabilityRequiredMixin
from core.roles import Cap
from soccer.models import MatchNoteReview
from soccer.results.team_notes import next_conditions
from soccer.services.match_writes import parse_version
from soccer.views.match_edit import MatchMixin


class TeamDecision(forms.Form):
    decision = forms.ChoiceField(widget=forms.RadioSelect, label="What carries forward?")
    note = forms.CharField(
        label="Note for referees",
        widget=forms.Textarea(attrs={"rows": 3, "class": "form-control"}),
        required=False,
        max_length=2000,
    )

    def __init__(self, data, *, team, conditions, review):
        super().__init__(data, prefix=str(team.pk))
        self.team = team
        self.review = review
        self.fields["decision"].choices = [
            ("none", "Nothing from this match"),
            ("note", "Show a note to referees"),
            *conditions,
        ]
        if review:
            self.initial["note"] = review.note
            if review.condition_id:
                self.initial["decision"] = str(review.condition_id)
            else:
                self.initial["decision"] = "note" if review.note else "none"

    def clean(self):
        data = super().clean()
        if data.get("decision") == "note" and "note" in data and not data["note"]:
            self.add_error("note", "Write the note the next referees should see.")
        return data

    def save(self, match, user):
        choice = self.cleaned_data["decision"]
        MatchNoteReview.objects.update_or_create(
            match=match,
            team=self.team,
            defaults={
                "reviewed_comment": match.comment,
                "reviewed_by": user,
                "note": self.cleaned_data["note"] if choice == "note" else "",
                "condition_id": int(choice) if choice.isdigit() else None,
            },
        )


class MatchNoteReviewView(TournamentLockedPostMixin, MatchMixin, CapabilityRequiredMixin, View):
    required_caps = Cap.RESULTS_CORRECT
    match_select_related = ("stage__league__tournament", "home_team", "away_team", "field")

    def capability_league(self):
        return self.get_match().stage.league

    def get(self, request, **kwargs):
        return self.review(request)

    def locked_post(self, request, **kwargs):
        return self.review(request, request.POST)

    def review(self, request, data=None):
        match = self.get_match()
        if data is not None:
            match.refresh_from_db()
        reviewable = (
            match.is_reopenable
            and match.comment.strip()
            and match.home_team_id
            and match.away_team_id
        )
        if not reviewable and data is None:
            return self.dashboard("There is no result comment to review for this match.")

        teams = (match.home_team, match.away_team)
        reviews = {
            r.team_id: r for r in match.note_reviews.select_related("reviewed_by", "condition")
        }
        # Reviewing a comment leaves the score's version alone. Check both team
        # decisions under the tournament lock because the form replaces both.
        revision = "|".join(
            reviews[team.pk].reviewed_at.isoformat()
            for team in teams
            if team and team.pk in reviews
        )
        setup = getattr(match.stage.league, "inspection_setup", None)
        conditions = next_conditions(teams) if setup and reviewable else {}
        if data is not None and (
            not reviewable
            or parse_version(data) != match.version
            or data.get("review_revision", "") != revision
            or any(
                (choice := data.get(f"{team.pk}-decision", "")).isdigit()
                and all(pk != choice for pk, _ in conditions.get(team.pk, ()))
                for team in teams
            )
        ):
            # A team may have left the draw. Keep its draft without looking up
            # arbitrary team or condition IDs supplied by the browser.
            drafts = []
            for key in data:
                prefix, _, field = key.partition("-")
                if field != "decision" and not (
                    field == "note" and data[key] and f"{prefix}-decision" not in data
                ):
                    continue
                team = next((t for t in teams if t and str(t.pk) == prefix), None)
                drafts.append(
                    {
                        "team": team.name if team else f"Former participant #{prefix}",
                        "decision": data.get(f"{prefix}-decision"),
                        "note": data.get(f"{prefix}-note"),
                        "saved": reviews.get(team.pk) if team else None,
                    }
                )
            return render(
                request,
                "soccer/match_note_review.html",
                self.get_context_data(
                    match=match, conflict=True, drafts=drafts, reviewable=reviewable
                ),
                status=409,
            )

        forms = [
            TeamDecision(
                data,
                team=team,
                conditions=conditions.get(team.pk, []),
                review=reviews.get(team.pk),
            )
            for team in teams
        ]
        if data is not None and all([form.is_valid() for form in forms]):
            for form in forms:
                form.save(match, request.user)
            messages.success(request, f"Review confirmed for {match.label}.")
            return redirect(self.edit_url(match))

        return render(
            request,
            "soccer/match_note_review.html",
            self.get_context_data(
                match=match,
                decisions=forms,
                inspection_setup=setup,
                review_revision=revision,
            ),
        )
