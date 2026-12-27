"""The interview scores that count. How they combine into a team's interview score is the
interview's scoring graph (``documents.graphs.rubric.scores_for_interview``)."""

from django.db.models import Exists, OuterRef

from interviews.models import InterviewAssignment, InterviewScore


def counting_scores_qs(*interviews):
    """The scores of ``interviews`` that count: submitted, no declared conflict, and the
    interviewer is still assigned to the team."""
    assigned = InterviewAssignment.objects.filter(
        interview=OuterRef("interview"),
        team=OuterRef("team"),
        interviewer=OuterRef("interviewer"),
    )
    return InterviewScore.objects.filter(
        Exists(assigned),
        interview__in=interviews,
        submitted_at__isnull=False,
        conflict_declared_at__isnull=True,
    )
