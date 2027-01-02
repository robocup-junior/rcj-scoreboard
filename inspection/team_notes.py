"""Committee review of a result comment, one decision per team (#141), for every sport.

A sport's occasion (a soccer match, a Rescue run) has a ``comment``, a ``version`` and a
``note_reviews`` relation to its review model; the sport's view supplies which teams the
comment can be about and the pages around the review.
"""

from django import forms
from django.contrib import messages
from django.shortcuts import redirect, render
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from core.concurrency import Stale, check_token

NOTE_MAX = 2000


class TeamDecision(forms.Form):
    decision = forms.ChoiceField(
        widget=forms.RadioSelect, label=gettext_lazy("What carries forward?")
    )
    # Its length is checked only for a kept note: the field starts out as the whole comment,
    # which may be longer, and is not saved for any other decision.
    note = forms.CharField(
        widget=forms.Textarea(attrs={"rows": 3, "class": "form-control", "maxlength": NOTE_MAX}),
        required=False,
    )

    def __init__(self, data, *, team, conditions, review, words, marked=False, comment=""):
        super().__init__(data, prefix=str(team.pk))
        self.team = team
        self.review = review
        self.marked = marked
        self.words = words
        self.fields["note"].label = words["note_label"]
        self.fields["decision"].choices = [
            ("none", words["nothing"]),
            ("note", words["note"]),
            *conditions,
        ]
        if review:
            self.initial["note"] = review.note
            if review.condition_id:
                self.initial["decision"] = str(review.condition_id)
            else:
                self.initial["decision"] = "note" if review.note else "none"
        elif marked:
            # A starting point only: the committee still picks what carries forward.
            self.initial["note"] = comment

    def clean(self):
        data = super().clean()
        if data.get("decision") == "note" and "note" in data:
            if not data["note"]:
                self.add_error("note", self.words["note_missing"])
            elif len(data["note"]) > NOTE_MAX:
                self.add_error(
                    "note",
                    _("Keep the note to %(max)s characters (it has %(length)s).")
                    % {"max": NOTE_MAX, "length": len(data["note"])},
                )
        return data

    def save(self, occasion, user):
        choice = self.cleaned_data["decision"]
        occasion.note_reviews.update_or_create(
            team=self.team,
            defaults={
                "reviewed_comment": occasion.comment,
                "reviewed_by": user,
                "note": self.cleaned_data["note"] if choice == "note" else "",
                "condition_id": int(choice) if choice.isdigit() else None,
            },
        )


def next_conditions(kind, teams):
    """Offer exactly the open checks the referee or judge of each team's next occasion can
    confirm."""
    upcoming = kind.next_occasions(teams)
    next_ids = {team_id: kind.pk(occasion.key) for team_id, occasion in upcoming.items()}
    occasions = kind.model.objects.filter(pk__in=next_ids.values()).select_related(
        *kind.select, *kind.team_fields
    )
    choices = {}
    for occasion_id, blocks in kind.blocks(occasions).items():
        for block in blocks:
            team_id = block.team.pk
            if next_ids.get(team_id) != occasion_id:
                continue
            choices[team_id] = [
                (
                    str(c.pk),
                    _("Robot %(number)s · %(condition)s")
                    % {"number": robot.number, "condition": c.text},
                )
                for robot in block.cant_play
                for c in robot.open_conditions
                if not c.is_met
            ]
    return choices


class NoteReviewMixin:
    """GET shows the review, POST saves one decision per team. A sport's view sets ``kind`` and
    ``template_name`` and writes the hooks below; ``words`` picks the texts by ``kind``."""

    kind = None  # the sport's ``OccasionKind``
    template_name = ""

    def get_occasion(self):
        raise NotImplementedError

    def review_teams(self, occasion) -> tuple:
        """The teams the comment can be about, one decision each."""
        raise NotImplementedError

    def is_reviewable(self, occasion) -> bool:
        """Whether the occasion's result stands (its comment is checked here)."""
        raise NotImplementedError

    def marked_teams(self, occasion) -> set[int]:
        """Ids of the teams the comment says it is about."""
        return set()

    def nothing_to_review(self, occasion):
        raise NotImplementedError

    def occasion_label(self, occasion) -> str:
        raise NotImplementedError

    def done_url(self, occasion) -> str:
        raise NotImplementedError

    def review_context(self, occasion, **context) -> dict:
        return context

    def get(self, request, **kwargs):
        return self.review(request)

    def locked_post(self, request, **kwargs):
        return self.review(request, request.POST)

    def words(self) -> dict:
        if self.kind.noun == "run":
            return {
                "noun": "run",
                "nothing": _("Nothing from this run"),
                "note": _("Show a note to judges"),
                "note_label": _("Note for judges"),
                "note_missing": _("Write the note the next judges should see."),
                "readers_see": _(
                    "Judges see your note before every run until you change it or select "
                    "“Nothing from this run”."
                ),
            }
        return {
            "noun": "match",
            "nothing": _("Nothing from this match"),
            "note": _("Show a note to referees"),
            "note_label": _("Note for referees"),
            "note_missing": _("Write the note the next referees should see."),
            "readers_see": _(
                "Referees see your note before every match until you change it or select "
                "“Nothing from this match”."
            ),
        }

    def _stale(self, occasion, data) -> str:
        """Who changed the match or run since the page was loaded, or "" when nobody did."""
        try:
            check_token(occasion, data.get("version"))
        except Stale as exc:
            return str(exc)
        return ""

    def review(self, request, data=None):
        occasion = self.get_occasion()
        if data is not None:
            occasion.refresh_from_db()
        teams = self.review_teams(occasion)
        reviewable = bool(occasion.comment.strip() and all(teams) and self.is_reviewable(occasion))
        if not reviewable and data is None:
            return self.nothing_to_review(occasion)

        reviews = {
            r.team_id: r for r in occasion.note_reviews.select_related("reviewed_by", "condition")
        }
        # Reviewing a comment leaves the result's version alone. Check every team
        # decision under the tournament lock because the form replaces them all.
        revision = "|".join(
            reviews[team.pk].reviewed_at.isoformat()
            for team in teams
            if team and team.pk in reviews
        )
        setup = getattr(occasion.stage.league, "inspection_setup", None)
        conditions = next_conditions(self.kind, teams) if setup and reviewable else {}
        words = self.words()
        stale = self._stale(occasion, data) if data is not None else ""
        if data is not None and (
            not reviewable
            or stale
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
                prefix, _dash, field = key.partition("-")
                if field != "decision" and not (
                    field == "note" and data[key] and f"{prefix}-decision" not in data
                ):
                    continue
                team = next((t for t in teams if t and str(t.pk) == prefix), None)
                drafts.append(
                    {
                        "team": team.name
                        if team
                        else _("Former participant #%(number)s") % {"number": prefix},
                        "decision": data.get(f"{prefix}-decision"),
                        "note": data.get(f"{prefix}-note"),
                        "saved": reviews.get(team.pk) if team else None,
                    }
                )
            return render(
                request,
                self.template_name,
                self.review_context(
                    occasion,
                    conflict=True,
                    stale=stale,
                    drafts=drafts,
                    reviewable=reviewable,
                    words=words,
                ),
                status=409,
            )

        marked = self.marked_teams(occasion)
        decisions = [
            TeamDecision(
                data,
                team=team,
                conditions=conditions.get(team.pk, []),
                review=reviews.get(team.pk),
                words=words,
                marked=team.pk in marked,
                comment=occasion.comment,
            )
            for team in teams
        ]
        if data is not None and all([form.is_valid() for form in decisions]):
            for form in decisions:
                form.save(occasion, request.user)
            messages.success(
                request,
                _("Review confirmed for %(occasion)s.")
                % {"occasion": self.occasion_label(occasion)},
            )
            return redirect(self.done_url(occasion))

        return render(
            request,
            self.template_name,
            self.review_context(
                occasion,
                decisions=decisions,
                inspection_setup=setup,
                review_revision=revision,
                words=words,
            ),
        )
