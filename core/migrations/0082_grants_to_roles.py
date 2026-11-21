"""Staff grants become role assignments; every tournament gets its built-in roles.

Per tournament: a custom general role named like a built-in role is renamed "<name> (custom)";
then one role per permission set (named ``display_label``, its sport, the permission) and one
"Referee" soccer role exist. Each ``StaffGrant`` becomes an assignment of the role carrying its
permission set, on the holder's person: by account, then an unlinked person with their e-mail
(any case; linked now), else a new one. That person is approved: a grant always wins over an
old application, so nobody loses a live permission. ``granted_by`` and the grant time are kept;
a reviewer grant keeps one ``documents.Reviewer`` row per league of its sport. The default role
list is every permission role except ``default_roles_excluded``; a join link's ``role_keys``
become its roles. Each tournament where roles or people changed gets one summary audit entry
(historical models bypass the audit layer)."""

from collections import Counter, defaultdict

from django.db import migrations
from django.db.models.functions import Lower
from django.utils import timezone

from core.migration_audit import summary
from core.roles import REVIEWER_ROLE_KEYS, ROLES

REFEREE = "Referee"


def _free_name(Role, tournament_id, name):
    candidate, n = f"{name} (custom)", 1
    taken = Role.objects.filter(tournament_id=tournament_id, league__isnull=True)
    while taken.filter(name=candidate).exists():
        n += 1
        candidate = f"{name} (custom {n})"
    return candidate


def _builtin_roles(Role, tournament_id, tally) -> dict[str, object]:
    """The tournament's permission roles by key, created where missing, plus the referee role."""
    builtin_names = {preset.display_label for preset in ROLES.values()} | {REFEREE}
    clashes = Role.objects.filter(
        tournament_id=tournament_id,
        league__isnull=True,
        permission="",
        is_referee=False,
        name__in=builtin_names,
    )
    for role in clashes:
        role.name = _free_name(Role, tournament_id, role.name)
        role.save(update_fields=["name"])
        tally["renamed"] += 1
    by_key = {}
    for key, preset in ROLES.items():
        role = Role.objects.filter(tournament_id=tournament_id, permission=key).first()
        if role is None:
            role = Role.objects.create(
                tournament_id=tournament_id,
                name=preset.display_label,
                sport=preset.sport.value,
                permission=key,
            )
            tally["roles"] += 1
        by_key[key] = role
    if not Role.objects.filter(tournament_id=tournament_id, is_referee=True).exists():
        Role.objects.create(
            tournament_id=tournament_id, name=REFEREE, sport="soccer", is_referee=True
        )
        tally["roles"] += 1
    return by_key


def _person_for(Person, grant):
    """``(person, outcome)``: ``"added"``, ``"approved"`` or ``None`` (approved already)."""
    user, tournament_id = grant.user, grant.tournament_id
    person = Person.objects.filter(tournament_id=tournament_id, user_id=user.pk).first()
    email = (user.email or "").strip().lower()
    if person is None and email:
        person = (
            Person.objects.filter(tournament_id=tournament_id, user__isnull=True)
            .annotate(lower_email=Lower("email"))
            .filter(lower_email=email)
            .first()
        )
        if person is not None:
            person.user_id = user.pk
            person.save(update_fields=["user"])
    if person is None:
        taken = (
            bool(email)
            and Person.objects.filter(tournament_id=tournament_id)
            .annotate(lower_email=Lower("email"))
            .filter(lower_email=email)
            .exists()
        )
        person = Person.objects.create(
            tournament_id=tournament_id,
            user_id=user.pk,
            email="" if taken else email,
            first_name=(user.first_name or email.split("@")[0])[:100],
            last_name=user.last_name[:100],
            status="approved",
            decided_by_id=grant.granted_by_id,
            decided_at=grant.created_at,
        )
        return person, "added"
    if person.status != "approved":
        person.status = "approved"
        person.decided_by_id = grant.granted_by_id
        person.decided_at = timezone.now()
        person.save(update_fields=["status", "decided_by", "decided_at"])
        return person, "approved"
    return person, None


def forwards(apps, schema_editor):
    Tournament = apps.get_model("core", "Tournament")
    Role = apps.get_model("core", "Role")
    Person = apps.get_model("core", "Person")
    RoleAssignment = apps.get_model("core", "RoleAssignment")
    StaffGrant = apps.get_model("core", "StaffGrant")
    JoinLink = apps.get_model("core", "JoinLink")
    League = apps.get_model("core", "League")
    Reviewer = apps.get_model("documents", "Reviewer")

    counts = defaultdict(Counter)
    roles = {}
    for tournament in Tournament.objects.order_by("pk"):
        roles[tournament.pk] = by_key = _builtin_roles(Role, tournament.pk, counts[tournament.pk])
        excluded = set(tournament.default_roles_excluded or ())
        tournament.default_roles.set([role for key, role in by_key.items() if key not in excluded])

    for link in JoinLink.objects.order_by("pk"):
        by_key = roles[link.tournament_id]
        link.roles.set([by_key[key] for key in link.role_keys or () if key in by_key])

    reviewers_before = Counter(Reviewer.objects.values_list("league__tournament_id", flat=True))
    grants = StaffGrant.objects.select_related("user").order_by("created_at", "pk")
    for grant in grants:
        role = roles[grant.tournament_id].get(grant.role)
        if role is None:
            continue
        tally = counts[grant.tournament_id]
        person, outcome = _person_for(Person, grant)
        if outcome:
            tally[outcome] += 1
        assignment, created = RoleAssignment.objects.get_or_create(
            person_id=person.pk, role_id=role.pk, defaults={"granted_by_id": grant.granted_by_id}
        )
        if created:
            RoleAssignment.objects.filter(pk=assignment.pk).update(created_at=grant.created_at)
            tally["assignments"] += 1
        if grant.role in REVIEWER_ROLE_KEYS:
            leagues = League.objects.filter(
                tournament_id=grant.tournament_id, league_type=ROLES[grant.role].sport.value
            ).values_list("pk", flat=True)
            Reviewer.objects.bulk_create(
                [Reviewer(user_id=grant.user_id, league_id=pk) for pk in leagues],
                ignore_conflicts=True,
            )
    reviewers_after = Counter(Reviewer.objects.values_list("league__tournament_id", flat=True))
    for tournament_id, tally in counts.items():
        tally["reviewers"] = reviewers_after[tournament_id] - reviewers_before[tournament_id]

    for tournament_id, tally in sorted(counts.items()):
        if not any(tally.values()):
            continue
        summary(
            apps,
            tournament_id=tournament_id,
            changes={
                "custom roles renamed (custom)": ["0", str(tally["renamed"])],
                "built-in roles": ["0", str(tally["roles"])],
                "people approved for a staff grant": ["0", str(tally["approved"])],
                "people added for a staff grant": ["0", str(tally["added"])],
                "role assignments from staff grants": ["0", str(tally["assignments"])],
                "document reviewer rows": ["0", str(tally["reviewers"])],
            },
            note=(
                f"Staff grants became role assignments: {tally['roles']} built-in role(s) "
                f"created, {tally['renamed']} custom role(s) with a built-in name renamed "
                f"'(custom)', {tally['approved']} person(s) approved and {tally['added']} "
                f"added for their grants, {tally['assignments']} assignment(s) and "
                f"{tally['reviewers']} reviewer row(s) created."
            ),
            migration="core.0082_grants_to_roles",
        )


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0081_roles_defaults_add"),
        ("documents", "0001_initial"),
    ]

    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
