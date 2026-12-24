"""The interview scores and assignments that count. How the scores combine into a team's
interview score is the interview's scoring graph
(``documents.graphs.rubric.scores_for_interview``)."""

from django.db.models import Exists, OuterRef

from interviews.models import InterviewAssignment, InterviewScore


def assignments_qs(interviews):
    """The assignments of ``interviews``, each with ``conflict_declared``: the interviewer declared
    a conflict with the team and no organizer has cleared it. Such an assignment stays, but it
    does not count toward the team's interviewers."""
    declared = InterviewScore.objects.filter(
        interview=OuterRef("interview"),
        team=OuterRef("team"),
        interviewer=OuterRef("interviewer"),
        conflict_declared_at__isnull=False,
    )
    return InterviewAssignment.objects.filter(interview__in=interviews).annotate(
        conflict_declared=Exists(declared)
    )


def counting_scores_qs(interview):
    """The scores of ``interview`` that count: submitted, no declared conflict, and the
    interviewer is still assigned to the team."""
    assigned = InterviewAssignment.objects.filter(
        interview=interview, team=OuterRef("team"), interviewer=OuterRef("interviewer")
    )
    return InterviewScore.objects.filter(
        Exists(assigned),
        interview=interview,
        submitted_at__isnull=False,
        conflict_declared_at__isnull=True,
    )
