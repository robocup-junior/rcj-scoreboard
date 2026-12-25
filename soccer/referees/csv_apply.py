"""Writing a confirmed referee import: the referees, the people behind them, their leagues, hours
and team conflicts, and the roles their sign-in email brings."""

from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError

from core.affiliation import name_key
from core.importing import ImportRefused, ImportWriter, ParsedRow
from core.models import League, Person, PersonAvailability
from core.notifications import optin
from core.people.availability import check_window_in_tournament
from core.people.default_roles import chosen_roles, grant_default_roles, may_move_account
from core.people.service import (
    give_referee_role,
    new_referee_joins,
    referee_email_holder,
    review_drop_warning,
    set_account,
    set_status,
)
from soccer.models import Referee, RefereeLeagueEligibility
from soccer.referees.affiliation_import import settled_conflicts
from soccer.referees.assignments import UnassignNeedsConfirmation, update_conflicts
from soccer.referees.csv_import import full_name, new_terms, referee_email
from soccer.referees.eligibility import assignment_problems
from soccer.referees.windows import windows_from_iso

_MAX_PROBLEMS_SHOWN = 3


def _aborted(reason: str) -> ImportRefused:
    return ImportRefused(f"Import aborted: {reason} No rows were committed.")


class RefereeWriter(ImportWriter):
    """``columns`` are the file's: a column it lacks leaves that field as it is now, not as it was
    at preview. ``timezone`` is the tournament's at preview."""

    audit_kind = "referee_csv"
    model = Referee
    noun = "referee"
    clash = "a league, team or referee changed after the preview"
    file_word = "file"

    def __init__(self, request, tournament, *, columns, timezone):
        super().__init__(request, tournament)
        self.columns = frozenset(columns)
        self.timezone = timezone
        #: The role mails, sent once the import is committed: a later row can still abort it.
        self.outbox: list = []

    def label(self, row):
        return repr(full_name(row.data))

    def outcome(self, summary):
        unchanged = f", {summary['unchanged']} unchanged" if summary["unchanged"] else ""
        return f"{summary['create']} created, {summary['update']} overwritten{unchanged}"

    def apply(self, rows):
        """Everything that could have changed since the preview is checked again before the first
        row is written."""
        if self.timezone != self.tournament.timezone:
            # Windows were read as local times in the old zone; saving them would shift them.
            raise ImportRefused(
                "The tournament's time zone changed since this preview. "
                "Please upload the file again."
            )
        post = self.request.POST
        # The preview's role ticks; a post without them keeps the default.
        self.roles = (
            chosen_roles(post.getlist("grant_roles"), self.tournament, self.request.user)
            if post.get("grant_roles_shown")
            else None
        )
        with settled_conflicts(self.tournament, confirmed=self.ticked("confirm_unassign")):
            self.check_windows(rows)
            self.referees = {
                referee.pk: referee
                for referee in Referee.objects.select_for_update().filter(
                    tournament=self.tournament,
                    pk__in=[row.existing_pk for row in rows if row.action == "update"],
                )
            }
            self.check_updates([row for row in rows if row.action == "update"])
            self.check_creates([row for row in rows if row.action == "create"])
            for self.row in rows:
                self.write_row(self.row)

    def check_windows(self, rows):
        """The windows of ``rows`` against the locked dates, which may have moved since the preview."""
        if "available_windows" not in self.columns:
            return
        for row in rows:
            for start, end in windows_from_iso(row.data["windows"]):
                try:
                    check_window_in_tournament(self.tournament, start, end)
                except ValidationError:
                    raise _aborted(
                        "Tournament dates changed since preview; an availability window for "
                        f"{full_name(row.data)} is now outside them. Please re-upload."
                    ) from None

    def check_updates(self, rows):
        changes = {}
        for row in rows:
            referee = self.referees.get(row.existing_pk)
            if referee is None:
                raise _aborted(f"{full_name(row.data)} was deleted after the preview.")
            changes[referee] = new_terms(row.data, self.columns)
        problems = [
            message
            for broken in assignment_problems(changes).values()
            for messages in broken.values()
            for message in messages
        ]
        if problems:
            more = len(problems) - _MAX_PROBLEMS_SHOWN
            raise _aborted(
                "; ".join(problems[:_MAX_PROBLEMS_SHOWN])
                + (f" (and {more} more)." if more > 0 else ".")
            )

    def check_creates(self, rows):
        if not rows:
            return
        taken = {
            name_key(f"{first} {last}")
            for first, last in Referee.objects.filter(tournament=self.tournament).values_list(
                "person__first_name", "person__last_name"
            )
        }
        for row in rows:
            if name_key(full_name(row.data)) in taken:
                raise _aborted(
                    f"{full_name(row.data)} was added after the preview. "
                    "Please re-upload so it is treated as an overwrite."
                )

    def write_row(self, row: ParsedRow):
        data = row.data
        referee = self.referees.get(row.existing_pk) or Referee(tournament=self.tournament)
        is_new = referee.pk is None
        email = data.get("login_email") or ""
        new_email = self.save_person(referee, data, email)
        changed = {
            name: value
            for name, value in self.fields_of(row, referee).items()
            if is_new or getattr(referee, name) != value
        }
        for name, value in changed.items():
            setattr(referee, name, value)
        if changed or is_new:
            referee.save()
        # An active referee holds the referee role (role ⇄ add-on).
        given = give_referee_role(referee, by=self.request.user)
        if new_email or given:
            # A new sign-in email gets the chosen roles, applying once the account links;
            # one mail names them and a newly given referee role.
            grant_default_roles(
                self.request,
                referee.person,
                actor=self.request.user,
                granted_by=self.request.user,
                roles=self.roles if new_email else [],
                given=given,
                outbox=self.outbox,
            )
        self.sync_children(referee, data, is_new=is_new)
        if data.get("notify_consent") and (is_new or "notify_consent" in self.columns):
            self.record_notify_consent(referee)

    def fields_of(self, row, referee) -> dict:
        """The referee's own fields as the file sets them."""
        is_new = referee.pk is None
        fields = {
            name: row.data[name]
            for name in ("active", "experience", "past_events", "organizations", "regions")
            if is_new or name in self.columns
        }
        if "experience" in fields:
            level = fields.pop("experience")
            fields["experience_level"] = None if level is None else Decimal(level)
        # Never overwrite a stored number blindly: the host chose in the preview.
        choice = self.request.POST.get(f"past_events_choice_{row.row_number}")
        if not is_new and referee.past_events is not None and choice != "file":
            fields.pop("past_events", None)
        return fields

    def save_person(self, referee, data, email) -> bool:
        """Save the person behind ``referee`` with the file's name and sign-in email, and return
        whether they got a new email. An overwrite keeps the person's notes."""
        is_new = referee.pk is None
        if is_new:
            relink = bool(email)
        else:
            # A blank cell would unlink a linked account: only on the preview's tick.
            keeps_link = (
                not email
                and referee.person.user_id is not None
                and not self.ticked("confirm_unlink")
            )
            relink = (
                "login_email" in self.columns and email != referee_email(referee) and not keeps_link
            )
        account = (
            get_user_model().objects.filter(email__iexact=email).first()
            if relink and email
            else None
        )
        by_name = False
        if is_new:
            person, by_name = self.person_to_join(data, email, account)
        else:
            person = referee.person
            if relink:
                self.check_email(person, email, account)
        if not by_name:
            person.first_name, person.last_name = data["first_name"], data["last_name"]
        # Unlinking drops their review assignments: the referee form asks first.
        if relink and account is None and review_drop_warning(person):
            raise _aborted(
                f"{person.full_name} reviews documents with their sign-in account, "
                "which this row would remove. Change their e-mail on the referee "
                "form instead."
            )
        if relink:
            # An existing account is linked now, otherwise the person is linked at their
            # first sign-in; clearing it unlinks.
            person.email = email
        person.save()
        if relink:
            set_account(person, account)
        if is_new:
            # An existing referee wins over an old application or a decline.
            set_status(person, Person.Status.APPROVED, by=self.request.user)
            referee.person = person
        return relink and bool(email)

    def person_to_join(self, data, email, account) -> tuple[Person, bool]:
        """Whom a new referee becomes: the person with their e-mail or, when that matched nobody,
        the person of their name (True), who keeps their name (and, without a file e-mail, their
        e-mail and account; with one, only an e-mail-less person matches); else a new person."""
        kind, person, by_name = new_referee_joins(
            self.tournament, email, account, data["first_name"], data["last_name"]
        )
        if kind:
            raise self.email_taken(email)
        if person is None:
            person = Person(
                tournament=self.tournament,
                status=Person.Status.APPROVED,
                league_type=League.Type.SOCCER,
            )
        # Joining someone makes them a referee, and gives them this e-mail's account: the same
        # gate as moving their account.
        elif not may_move_account(self.request.user, person):
            gift = "give them a sign-in email" if by_name and email else "make them a referee"
            raise _aborted(
                f"{person.full_name} holds roles you cannot give, so only an organizer can {gift}."
            )
        return person, by_name

    def check_email(self, person, email, account):
        """Whether this host may move ``person`` to ``email``, and nobody else here has it."""
        if not may_move_account(self.request.user, person):
            raise _aborted(
                f"{person.full_name} holds roles you cannot give, so only an organizer can "
                "change their sign-in email."
            )
        if email and referee_email_holder(self.tournament, email, account, person_id=person.pk)[0]:
            raise self.email_taken(email)

    @staticmethod
    def email_taken(email) -> ImportRefused:
        return _aborted(
            f"{email} was given to someone else here after the preview. Please re-upload."
        )

    def record_notify_consent(self, referee):
        """The file's "yes": the referee agreed to schedule emails (recorded as a CSV import)."""
        email = referee_email(referee)
        if not email or optin.has_opted_out(self.tournament, email):
            # A re-import never re-activates an opt-out: the host does that on the person's page.
            return
        optin.apply_host_choice(
            self.tournament,
            email,
            notify=True,
            recorded_by=self.request.user,
            note="Agreed to receive schedule emails (notify_consent column of the referee CSV)",
        )

    def sync_children(self, referee, data, *, is_new):
        """Make each child table the file supplies match it: drop rows the file lacks, add
        the new ones, and leave identical rows alone so a re-import logs nothing."""
        if is_new or "eligible_leagues" in self.columns:
            _sync(
                referee.league_eligibilities.all(),
                key=lambda row: row.league_id,
                wanted=data["league_ids"],
                create=lambda league_id: RefereeLeagueEligibility.objects.create(
                    referee=referee, league_id=league_id
                ),
            )
        # Only a file with the column supplies availability: a create row of a file without it
        # may join a person who already gave windows (their application), and keeps them.
        if "available_windows" in self.columns:
            _sync(
                referee.person.availability.all(),
                key=lambda row: (row.starts_at, row.ends_at),
                wanted=windows_from_iso(data["windows"]),
                create=lambda window: PersonAvailability.objects.create(
                    person=referee.person, starts_at=window[0], ends_at=window[1]
                ),
            )
        if is_new or "cannot_host" in self.columns:
            # The in-app rule: a new conflict unassigns the referee from upcoming matches
            # of that team. Only the matches the preview listed may go.
            wanted = set(data["conflict_team_ids"])
            have = set(referee.conflicts.values_list("team_id", flat=True))
            try:
                update_conflicts(
                    referee,
                    add=wanted - have,
                    remove=have - wanted,
                    unassign=data.get("unassign_match_ids", []),
                )
            except UnassignNeedsConfirmation as exc:
                codes = ", ".join(match.code for match in exc.matches)
                raise _aborted(
                    f"{referee.person.full_name} is now also assigned to {codes} "
                    "with a team the file marks as a conflict (not shown in the preview). "
                    "Please re-upload."
                ) from None


def _sync(existing, *, key, wanted, create):
    """Delete rows of ``existing`` whose ``key`` is not ``wanted`` (and duplicates), create
    the ``wanted`` keys that have no row. Aware datetimes compare equal across zones."""
    remaining = set(wanted)
    for row in existing:
        k = key(row)
        if k in remaining:
            remaining.discard(k)
        else:
            row.delete()
    for k in dict.fromkeys(wanted):
        if k in remaining:
            create(k)
