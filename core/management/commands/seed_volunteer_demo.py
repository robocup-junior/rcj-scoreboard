"""Volunteer demo data on top of ``seed_demo``: one account per step of the volunteer flow.

Run ``seed_demo`` first. Every account gets the password ``demo-pass-221`` (DEBUG only). The
command goes through the same services the pages use, and running it again changes nothing.
"""

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from core.activity.audit import audit_context
from core.archive import TournamentArchived, lock_tournament
from core.enquiries import service as enquiries
from core.enquiries.models import Enquiry
from core.models import Tournament
from core.people.applications import record_application
from core.people.approval import A, record
from core.people.approval_models import (
    ApprovalGroup,
    ApprovalGroupMember,
    ApprovalMode,
    Side,
)
from core.people.approvers import approver_move, notify_hold
from core.people.consent import current_notice, record_answers, save_notice
from core.people.league_limits import set_league_limit
from core.people.models import Person
from core.people.qualifications import YES, Qualification, RoleRequirement
from core.people.service import give_role, grant_permission, person_for
from core.people.updates import keep_application
from core.scopes import staff_snapshot
from core.views.volunteer_form import approve

User = get_user_model()

PASSWORD = "demo-pass-221"
SLUG = "demo-open-2027"
HOST_EMAIL = "demo-host@example.org"
MARKER = {"seed_volunteer_demo": True}

APPLICANT = "applicant@example.org"
HELD = "held@example.org"
VOLUNTEER = "volunteer@example.org"
LOCAL_APPROVER = "approver-local@example.org"
INTERNATIONAL_APPROVER = "approver-intl@example.org"
LEAGUE_ORGANIZER = "league-organizer@example.org"

# (email, first name, last name, what the account shows)
ACCOUNTS = [
    (HOST_EMAIL, "Demo", "Host", "organizer (host) of the Demo Open 2027"),
    (APPLICANT, "Ana", "Pereira", "pending application with qualification values"),
    (HELD, "Hugo", "Berger", "application held by the local side"),
    (VOLUNTEER, "Vera", "Lindqvist", "approved volunteer (Soccer: Robot inspector)"),
    (LOCAL_APPROVER, "Lars", "Weber", "approval group, local side"),
    (INTERNATIONAL_APPROVER, "Ines", "Okafor", "approval group, international side"),
    (LEAGUE_ORGANIZER, "Leo", "Tanaka", "Soccer league organizer, limited to one league"),
]

NOTICE_V1 = (
    "Demo Open 2027 keeps your name, e-mail and the answers of your application to plan the "
    "volunteers. Only the organizers see them. We delete them one year after the tournament."
)
NOTICE_V2 = (
    NOTICE_V1 + "\n\nNew: the league organizers of your sport see your application too, and "
    "your name shows on the volunteer badge."
)

CONTACT_SUBJECT = "Can our team bring a spare robot?"
QUESTION_SUBJECT = "Question about the inspection shift"

FIRST_AID = "First aid"
YEARS = "Years at RoboCup"
INSPECTOR = "soccer.inspector"
LIMITED_TO = "Soccer Vision"


def _account(email, first, last):
    user = User.objects.filter(email__iexact=email).first() or User(email=email)
    user.first_name, user.last_name = first, last
    user.is_active = True
    # Staff (with no permissions) only so /admin/login/ takes the password; the app checks
    # is_superuser, never is_staff.
    user.is_staff = True
    if not user.has_usable_password() or not user.check_password(PASSWORD):
        user.set_password(PASSWORD)
    user.save()
    return user


class Command(BaseCommand):
    help = "Add volunteer demo accounts and data to the seed_demo tournament (DEBUG only)."

    def add_arguments(self, parser):
        parser.add_argument("--slug", default=SLUG, help="The seed_demo tournament.")

    def handle(self, *args, slug, **options):
        if not settings.DEBUG:
            raise CommandError("seed_volunteer_demo sets known passwords; it only runs with DEBUG.")
        pk = Tournament.objects.filter(slug=slug).values_list("pk", flat=True).first()
        if pk is None:
            raise CommandError(f"No tournament {slug!r}: run seed_demo first.")
        try:
            with transaction.atomic():
                tournament = lock_tournament(pk)
                users = {email: _account(email, *names) for email, *names, _ in ACCOUNTS}
                self.host = users[HOST_EMAIL]
                if not tournament.memberships.filter(user=self.host).exists():
                    raise CommandError(f"{HOST_EMAIL} is not an organizer of {slug!r}.")
                with audit_context(actor=self.host, additional_data=MARKER):
                    self._seed(tournament, users)
        except TournamentArchived as exc:
            raise CommandError(f"Tournament {slug!r} is archived; unarchive it first.") from exc
        self._report(tournament)

    def _seed(self, tournament, users):
        tournament.is_public = True
        tournament.accept_volunteer_requests = True
        tournament.approval_mode = ApprovalMode.INTERNATIONAL
        tournament.save(update_fields=["is_public", "accept_volunteer_requests", "approval_mode"])
        self.tournament = tournament
        self.roles = {role.permission: role for role in tournament.roles.exclude(permission="")}
        if not tournament.privacy_notices.exists():
            save_notice(tournament, NOTICE_V1, by=self.host)
        self._qualifications()
        self._approvers(users)
        self._applicant(users[APPLICANT])
        self._held(users[HELD], users[LOCAL_APPROVER])
        self._volunteer(users[VOLUNTEER], users[LOCAL_APPROVER], users[INTERNATIONAL_APPROVER])
        self._league_organizer(users[LEAGUE_ORGANIZER])
        self._enquiries(users[VOLUNTEER])
        # The newer text comes last: everyone above confirmed the older one, and the local
        # approver confirms the newer one as well.
        save_notice(tournament, NOTICE_V2, by=self.host)
        self._confirm_notice(tournament.people.get(user=users[LOCAL_APPROVER]), again=True)

    # -- the steps --------------------------------------------------------------------

    def _qualifications(self):
        """Two custom qualifications, and the minimums of the robot inspector role."""
        t = self.tournament
        self.first_aid, _ = Qualification.objects.get_or_create(
            tournament=t,
            name=FIRST_AID,
            defaults={"kind": Qualification.Kind.YES_NO, "position": 2},
        )
        self.years, _ = Qualification.objects.get_or_create(
            tournament=t, name=YEARS, defaults={"kind": Qualification.Kind.NUMBER, "position": 3}
        )
        builtin = {q.person_field: q for q in t.qualifications.exclude(person_field="")}
        inspector = self.roles[INSPECTOR]
        for qualification, minimum in (
            (builtin[Qualification.PersonField.AGE], "18"),
            (builtin[Qualification.PersonField.ENGLISH], "Intermediate"),
            (self.first_aid, ""),
        ):
            RoleRequirement.objects.get_or_create(
                role=inspector, qualification=qualification, defaults={"minimum": minimum}
            )

    def _approvers(self, users):
        """One approval group per side, each with one accepted volunteer in it."""
        for email, name, side in (
            (LOCAL_APPROVER, "Local approvers", Side.LOCAL),
            (INTERNATIONAL_APPROVER, "International approvers", Side.INTERNATIONAL),
        ):
            user = users[email]
            person = person_for(user, self.tournament, by=self.host)
            self._confirm_notice(person)
            group, _ = ApprovalGroup.objects.get_or_create(
                tournament=self.tournament, name=name, defaults={"side": side}
            )
            ApprovalGroupMember.objects.get_or_create(group=group, user=user)

    def _apply(self, user, wishes, *, age, english, first_aid, years, note):
        """``user`` sends the volunteer form, as the form's view saves it."""
        person = record_application(
            self.tournament,
            user,
            first_name=user.first_name,
            last_name=user.last_name,
            wishes=[self.roles[key] for key in wishes],
            details={"age": age, "english_proficiency": english, "application_note": note},
            qualifications={self.first_aid: YES if first_aid else "", self.years: str(years)},
        )
        self._confirm_notice(person)
        return person

    def _confirm_notice(self, person, *, again=False):
        """``person`` ticks the notice the tournament shows now; one who answered before keeps
        their answer unless ``again``."""
        if person.privacy_notice_id is None or again:
            record_answers(
                person, notice=current_notice(self.tournament), retain=True, other_events=True
            )

    def _decide(self, approver, person):
        """``approver`` approves ``person``'s application, as the decision view does."""
        person = Person.objects.select_for_update().get(pk=person.pk)
        staff = staff_snapshot(approver, self.tournament)
        move = approver_move(
            approver, self.tournament, staff, person, A.APPROVE, now=timezone.now()
        )
        decided = record(person, move, actor=approver)
        if person.status == Person.Status.HELD:
            notify_hold(person, decided)
        return person

    def _applicant(self, user):
        if self.tournament.people.filter(user=user).exists():
            return
        self._apply(
            user,
            [INSPECTOR, "rescue.judge"],
            age=16,
            english="basic",
            first_aid=True,
            years=2,
            note="I helped at our regional event last year and would love to inspect robots.",
        )

    def _held(self, user, local):
        if self.tournament.people.filter(user=user).exists():
            return
        person = self._apply(
            user,
            ["rescue.judge"],
            age=34,
            english="fluent",
            first_aid=False,
            years=5,
            note="Judged Rescue Line twice.",
        )
        self._decide(local, person)

    def _volunteer(self, user, local, international):
        if self.tournament.people.filter(user=user).exists():
            return
        person = self._apply(
            user,
            [INSPECTOR],
            age=27,
            english="fluent",
            first_aid=True,
            years=4,
            note="Happy to take the early inspection shift.",
        )
        self._decide(local, person)
        person = self._decide(international, person)
        approve(person, decided_by=international)
        keep_application(person)
        give_role(person, self.roles[INSPECTOR], by=international)

    def _league_organizer(self, user):
        assignment, _ = grant_permission(user, self.tournament, "soccer.committee", by=self.host)
        league = self.tournament.leagues.get(name=LIMITED_TO)
        set_league_limit(assignment, [league], limited=True, by=self.host)
        self._confirm_notice(assignment.person)

    def _enquiries(self, volunteer):
        t = self.tournament
        if not t.enquiries.filter(subject=CONTACT_SUBJECT).exists():
            enquiries.open_enquiry(
                t,
                source=Enquiry.Source.FORM,
                from_name="Paula Mentor",
                from_email="paula.mentor@example.net",
                subject=CONTACT_SUBJECT,
                body=(
                    "Hello, our Soccer Infrared team would like to bring a second robot as a "
                    "spare. Does it need its own inspection, and can we store it at the field?"
                ),
                category=Enquiry.Category.GENERAL,
                person=enquiries.person_with_address([t], "paula.mentor@example.net"),
            )
        if not t.enquiries.filter(subject=QUESTION_SUBJECT).exists():
            enquiries.open_enquiry(
                t,
                source=Enquiry.Source.QUESTION,
                from_name=volunteer.get_full_name(),
                from_email=volunteer.email,
                subject=QUESTION_SUBJECT,
                body="What time does the first inspection shift start on Friday?",
                person=t.people.filter(user=volunteer).first(),
                asker=volunteer,
            )

    # -- output -----------------------------------------------------------------------

    def _report(self, tournament):
        self.stdout.write(f"Volunteer demo ready in {tournament.name} ({tournament.slug}).")
        self.stdout.write(f"Every account below has the password {PASSWORD}:")
        for email, _first, _last, what in ACCOUNTS:
            self.stdout.write(f"  {email:30} {what}")
