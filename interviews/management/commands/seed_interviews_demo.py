"""Demo team interviews for a tournament's soccer and rescue leagues (DEBUG only)."""

from django.db import transaction
from django.utils import timezone

from core.activity.audit import audit_context
from core.management.demo import DemoCommand
from core.models import User
from core.people.service import grant_permission
from core.roles import interviewer_role
from documents.rubric import sync_rubric
from interviews.assign import apply_proposal, build_proposal
from interviews.models import Interview, InterviewQuestion, InterviewScore, InterviewTemplate
from interviews.templates_lib import new_interview

DEMO_MARKER = {"seed_interviews_demo": True}
TEMPLATE_NAME = "Demo team interview"
RUBRIC = [
    {
        "client_key": "robot",
        "title": "Robot",
        "weight": 1,
        "questions": [
            {"client_key": "design", "title": "Design", "scale_least": 1, "scale_most": 6},
            {"client_key": "code", "title": "Code", "scale_least": 1, "scale_most": 6},
        ],
    },
    {
        "client_key": "team",
        "title": "Team",
        "weight": 1,
        "questions": [
            {"client_key": "teamwork", "title": "Teamwork", "scale_least": 0, "scale_most": 10},
        ],
    },
]


class Command(DemoCommand):
    help = "Add demo interviews, interviewers and scores to the soccer and rescue leagues."

    def seed(self, tournament):
        with transaction.atomic(), audit_context(additional_data=DEMO_MARKER):
            template, _ = InterviewTemplate.objects.get_or_create(
                tournament=tournament, name=TEMPLATE_NAME, defaults={"rubric": RUBRIC}
            )
            for sport in self.sports:
                self._interviewers(tournament, sport)
            for league in self.leagues(tournament):
                interview = Interview.objects.filter(league=league).first()
                if interview is None:
                    interview = new_interview(league, template)
                    interview.save()
                    sync_rubric(interview, template.rubric)
                assigned = apply_proposal(interview, build_proposal(interview))
                scored = self._scores(interview)
                self.stdout.write(f"  {league.abbrev}: {assigned} assignments, {scored} scores")

    @staticmethod
    def _interviewers(tournament, sport):
        for prefix, first in (("interviewer", "Ines"), ("interviewer2", "Ivo")):
            email = f"{prefix}-{sport}@demo.rcj"
            user = User.objects.filter(email__iexact=email).first()
            if user is None:
                user = User(email=email, first_name=first, last_name=f"Demo {sport.title()}")
                user.set_unusable_password()
                user.save()
            grant_permission(user, tournament, interviewer_role(sport))

    @staticmethod
    def _scores(interview) -> int:
        """Per assignment in order: submitted, draft, not started. Existing scores stay."""
        questions = list(
            InterviewQuestion.objects.filter(review_block__interview=interview).order_by(
                "review_block__order", "order", "pk"
            )
        )
        blocks = {q.review_block_id for q in questions}
        created = 0
        for i, row in enumerate(interview.assignments.order_by("team__name", "pk")):
            if i % 3 == 2:
                continue
            _score, new = InterviewScore.objects.get_or_create(
                interview=interview,
                team=row.team,
                interviewer=row.interviewer,
                defaults={
                    "scores": {
                        str(q.pk): q.scale_least + (i + q.pk) % (q.scale_most - q.scale_least + 1)
                        for q in questions
                    },
                    "comments": {
                        **{str(pk): "Clear answers, good teamwork." for pk in blocks},
                        "overall": "A well prepared team.",
                    },
                    "submitted_at": timezone.now() if i % 3 == 0 else None,
                },
            )
            created += new
        return created
