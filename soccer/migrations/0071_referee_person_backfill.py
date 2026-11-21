"""Every referee hangs on its human's one Person.

Referees with an account go first. A referee takes the person of its account, else a person
without a referee whose e-mail or account's e-mail (any case) is its ``login_email`` or its
account's e-mail and who has no other account (linked to the referee's account now; one
without an account keeps its person's), else a new approved person with its name and the first
of those e-mails no person here has yet ("" when none is free, so e-mail-less referees each get
their own person). A matched person is approved: an existing
referee wins over an old application. The referee's notes are appended to the person's.

An active referee gets the tournament's referee role. A referee still waiting for its first
sign-in (``login_email`` but no account) gets its parked ``login_roles`` as role assignments:
``null`` meaning the tournament's default roles without committee roles, as the sign-in link
gave them; a linked referee got them at sign-in already. A person with an account holding a
reviewer role gets that sport's ``documents.Reviewer`` rows.

Each tournament with a referee gets one summary audit entry: historical models bypass the
audit layer."""

from collections import Counter, defaultdict

from django.db import migrations
from django.db.models import F, Q
from django.db.models.functions import Lower
from django.utils import timezone

from core.migration_audit import summary
from core.roles import REVIEWER_ROLE_KEYS, ROLES

REFEREE = "Referee"
OUTCOMES = ("linked", "approved", "created")


def _by_email(queryset, email):
    return queryset.annotate(lower_email=Lower("email")).filter(lower_email=email)


def _by_email_or_account(queryset, email):
    """A person with ``email`` (any case), or linked to an account with it."""
    return queryset.annotate(
        lower_email=Lower("email"), lower_account=Lower("user__email")
    ).filter(Q(lower_email=email) | Q(lower_account=email))


def _role_for_key(Role, tournament_id, key):
    role = Role.objects.filter(tournament_id=tournament_id, permission=key).first()
    if role is None:
        preset = ROLES[key]
        role = Role.objects.create(
            tournament_id=tournament_id,
            name=preset.display_label,
            sport=preset.sport.value,
            permission=key,
        )
    return role


def _referee_role(Role, tournament_id):
    role = Role.objects.filter(tournament_id=tournament_id, is_referee=True).first()
    if role is None:
        role = Role.objects.create(
            tournament_id=tournament_id, name=REFEREE, sport="soccer", is_referee=True
        )
    return role


def _person_for(Person, referee, now):
    """``(person, outcome)``: outcome is ``"created"``, ``"approved"`` or ``"linked"``."""
    user = referee.user
    free = Person.objects.filter(tournament_id=referee.tournament_id, referee__isnull=True)
    emails = list(
        dict.fromkeys(
            e
            for e in (referee.login_email.strip().lower(), (user.email if user else "").lower())
            if e
        )
    )
    person = free.filter(user_id=user.pk).first() if user else None
    for email in emails:
        if person is not None:
            break
        candidates = _by_email_or_account(free, email)
        if user:
            candidates = candidates.filter(Q(user__isnull=True) | Q(user_id=user.pk))
        person = candidates.order_by("pk").first()
    if person is None:
        everyone = Person.objects.filter(tournament_id=referee.tournament_id)
        person = Person.objects.create(
            tournament_id=referee.tournament_id,
            user_id=user.pk if user else None,
            email=next((e for e in emails if not _by_email(everyone, e).exists()), ""),
            first_name=referee.first_name,
            last_name=referee.last_name,
            notes=referee.notes,
            status="approved",
            decided_at=now,
        )
        return person, "created"
    if user and person.user_id is None:
        person.user_id = user.pk
    outcome = "linked"
    if person.status != "approved":
        person.status, person.decided_by_id, person.decided_at = "approved", None, now
        outcome = "approved"
    if referee.notes:
        person.notes = f"{person.notes}\n\n{referee.notes}" if person.notes else referee.notes
    person.save(update_fields=["user", "status", "decided_by", "decided_at", "notes"])
    return person, outcome


def _parked_roles(Role, referee):
    if referee.login_roles is None:
        return [
            role
            for role in referee.tournament.default_roles.all()
            if not (role.permission in ROLES and ROLES[role.permission].committee)
        ]
    keys = set(referee.login_roles)
    return [_role_for_key(Role, referee.tournament_id, key) for key in ROLES if key in keys]


def _reviewer_rows(League, Reviewer, RoleAssignment, person):
    keys = RoleAssignment.objects.filter(
        person_id=person.pk, role__permission__in=REVIEWER_ROLE_KEYS
    ).values_list("role__permission", flat=True)
    for key in set(keys):
        leagues = League.objects.filter(
            tournament_id=person.tournament_id, league_type=ROLES[key].sport.value
        ).values_list("pk", flat=True)
        Reviewer.objects.bulk_create(
            [Reviewer(user_id=person.user_id, league_id=pk) for pk in leagues],
            ignore_conflicts=True,
        )


def forwards(apps, schema_editor):
    Referee = apps.get_model("soccer", "Referee")
    Person = apps.get_model("core", "Person")
    Role = apps.get_model("core", "Role")
    RoleAssignment = apps.get_model("core", "RoleAssignment")
    League = apps.get_model("core", "League")
    Reviewer = apps.get_model("documents", "Reviewer")

    now = timezone.now()
    counts = defaultdict(Counter)
    roles_before = Counter(Role.objects.values_list("tournament_id", flat=True))
    reviewers_before = Counter(Reviewer.objects.values_list("league__tournament_id", flat=True))
    referees = Referee.objects.select_related("user", "tournament").order_by(
        F("user_id").asc(nulls_last=True), "pk"
    )
    for referee in referees:
        person, outcome = _person_for(Person, referee, now)
        tally = counts[referee.tournament_id]
        tally[outcome] += 1
        referee.person_id = person.pk
        referee.save(update_fields=["person"])
        roles = [_referee_role(Role, referee.tournament_id)] if referee.active else []
        if referee.user_id is None and referee.login_email:
            roles += _parked_roles(Role, referee)
        for role in roles:
            _, created = RoleAssignment.objects.get_or_create(person_id=person.pk, role_id=role.pk)
            tally["assignments"] += created
        if person.user_id is not None:
            _reviewer_rows(League, Reviewer, RoleAssignment, person)
    roles_after = Counter(Role.objects.values_list("tournament_id", flat=True))
    reviewers_after = Counter(Reviewer.objects.values_list("league__tournament_id", flat=True))
    for tournament_id, tally in sorted(counts.items()):
        new_roles = roles_after[tournament_id] - roles_before[tournament_id]
        new_reviewers = reviewers_after[tournament_id] - reviewers_before[tournament_id]
        summary(
            apps,
            tournament_id=tournament_id,
            changes={
                "referees without a person": [str(sum(tally[o] for o in OUTCOMES)), "0"],
                "people approved as referees": ["0", str(tally["approved"])],
                "people added for referees": ["0", str(tally["created"])],
                "role assignments for referees": ["0", str(tally["assignments"])],
                "roles created for referees": ["0", str(new_roles)],
                "document reviewer rows": ["0", str(new_reviewers)],
            },
            note=(
                f"Each referee now hangs on a person: {tally['linked']} matched an approved "
                f"person, {tally['approved']} matched an application (now approved), "
                f"{tally['created']} got a new approved person; {tally['assignments']} role "
                f"assignment(s) carry the referee role and parked sign-in roles, {new_roles} "
                f"role(s) and {new_reviewers} reviewer row(s) were created."
            ),
            migration="soccer.0071_referee_person_backfill",
        )


class Migration(migrations.Migration):
    dependencies = [
        ("soccer", "0070_referee_person_add"),
        ("documents", "0001_initial"),
    ]

    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
