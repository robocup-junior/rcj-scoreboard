"""Committee review of a result comment, one decision per team (#141), for every sport.

A sport's occasion (a soccer match, a Rescue run) has a ``comment``, a ``version`` and a
``note_reviews`` relation to its review model, whose foreign key is named after the noun; its
``OccasionKind`` says which teams the comment can be about and when a result stands. The sport's
view supplies the pages around the review.
"""

from django import forms
from django.contrib import messages
from django.db.models import Exists, F, OuterRef, Q
from django.db.models.functions import Trim
from django.shortcuts import redirect, render

from core.concurrency import Stale, check_token
from core.roles import Cap

NOTE_MAX = 2000


def is_reviewable(kind, occasion) -> bool:
    """Whether the occasion's result stands and has a comment about teams that are known."""
    return bool(
        occasion.status in kind.reported_statuses
        and occasion.comment.strip()
        and len(kind.team_ids(occasion)) == len(kind.team_fields)
    )


def pending_reviews(kind, tournament) -> list:
    """The reported comments of ``tournament`` still to be reviewed for one of their teams that
    plays again, the soonest first. ``next_start`` is when it does (None before that has a start).

    A next occasion can exist before its place or start is assigned. Read from the current draw,
    including later stages, so a change of opponents also moves the deadline.
    """
    rows = kind.queryset().filter(stage__league__tournament=tournament)
    # A review that carried a condition a re-save has since replaced is asked again, as when
    # the condition is deleted (and the review with it).
    reviewed = kind.model.note_reviews.rel.related_model.objects.filter(
        **{kind.noun: OuterRef("pk")},
        reviewed_comment=OuterRef("comment"),
        condition__replaced_at__isnull=True,
    )
    pending = [
        occasion
        for occasion in rows.filter(
            status__in=kind.reported_statuses,
            **{f"{name}__isnull": False for name in kind.team_fields},
        )
        .alias(text=Trim("comment"))
        .exclude(text="")
        .exclude(*(Exists(reviewed.filter(team=OuterRef(name))) for name in kind.team_fields))
        .select_related("stage__league", *kind.team_fields)
        if is_reviewable(kind, occasion)
    ]
    if not pending:
        return []
    starts = {}
    upcoming = rows.filter(
        kind.team_q({pk for occasion in pending for pk in kind.team_ids(occasion)}),
        status__in=kind.open_statuses,
    ).order_by(F(kind.start_field).asc(nulls_last=True))
    for start, *teams in upcoming.values_list(kind.start_field, *kind.team_fields):
        for team_id in teams:
            starts.setdefault(team_id, start)
    out = []
    for occasion in pending:
        mine = [starts[pk] for pk in kind.team_ids(occasion) if pk in starts]
        if mine:
            occasion.next_start = min((start for start in mine if start), default=None)
            out.append(occasion)
    return sorted(out, key=lambda o: (o.next_start is None, o.next_start, o.number))


def notes_to_review(ctx, kind) -> list:
    """``pending_reviews`` for the to-do list (a ``core.setup.todo.TodoContext``): only for a viewer
    of the setup lists who may correct the sport's results."""
    if not ctx.setup or ctx.tournament.is_archived:
        return []
    if ctx.staff is not None and Cap.RESULTS_CORRECT not in ctx.staff.caps(sport=kind.sport):
        return []
    return pending_reviews(kind, ctx.tournament)


def confirmed_notes(kind, occasion):
    """The confirmed notes about the teams of an occasion still to be played, by team, the newest
    first. A changed comment needs a fresh review; reopening its result also takes the note out of
    circulation."""
    reviews = kind.model.note_reviews.rel.related_model.objects
    if not kind.is_open(occasion):
        return reviews.none()
    noun = kind.noun
    still_plays = Q()
    for name in kind.team_fields:
        still_plays |= Q(team=F(f"{noun}__{name}"))
    return (
        reviews.filter(
            still_plays,
            team_id__in=kind.team_ids(occasion),
            reviewed_comment=F(f"{noun}__comment"),
            **{f"{noun}__status__in": kind.reported_statuses},
        )
        .exclude(note="")
        .select_related("team", f"{noun}__stage__league")
        .order_by("team__name", "-reviewed_at")
    )


class TeamDecision(forms.Form):
    decision = forms.ChoiceField(widget=forms.RadioSelect, label="What carries forward?")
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
        self.readers = words["readers"]
        self.fields["note"].label = f"Note for {self.readers}"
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
                self.add_error("note", f"Write the note the next {self.readers} should see.")
            elif len(data["note"]) > NOTE_MAX:
                self.add_error(
                    "note",
                    f"Keep the note to {NOTE_MAX} characters (it has {len(data['note'])}).",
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
                (str(c.pk), f"Robot {robot.number} · {c.text}")
                for robot in block.cant_play
                for c in robot.open_conditions
                if not c.is_met
            ]
    return choices


class NoteReviewMixin:
    """GET shows the review, POST saves one decision per team. A sport's view sets ``kind``,
    ``template_name`` and ``readers`` and writes the hooks below."""

    kind = None  # the sport's ``OccasionKind``
    template_name = ""
    readers = ""  # who sees a note: "referees" / "judges"

    def get_occasion(self):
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
        noun = self.kind.noun
        return {
            "noun": noun,
            "noun_plural": self.kind.noun_plural,
            "readers": self.readers,
            "nothing": f"Nothing from this {noun}",
            "note": f"Show a note to {self.readers}",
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
        teams = [getattr(occasion, name) for name in self.kind.team_fields]
        reviewable = is_reviewable(self.kind, occasion)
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
            messages.success(request, f"Review confirmed for {self.occasion_label(occasion)}.")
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
