"""``VolunteerRequest`` folds into ``Person``: a waiting request is a person with status
``applied``. Each request lands on the requester's person (by account, then by e-mail), or on a
new one; the oldest request goes first, so the latest decides, but a person's status is never
lowered (declined < applied < approved). League wishes become ``preferred_roles`` "Referee"
wishes, the preferred leagues ranked before the ones they only can referee.

Each tournament with a request gets one summary audit entry (people added per status, people
linked to the requester's account): historical models bypass the audit layer."""

from collections import Counter, defaultdict

from django.db import migrations
from django.db.models.functions import Lower

from core.migration_audit import summary

STATUS = {"pending": "applied", "approved": "approved", "denied": "declined"}
LEVEL = {"declined": 0, "applied": 1, "approved": 2}


def _wishes(request, existing):
    def ordered(qs):
        return list(qs.order_by("order", "name"))

    wanted = ordered(request.leagues)
    can = [league for league in ordered(request.can_leagues) if league not in wanted]
    known = {(w["role_name"], (w["league"] or "").casefold()) for w in existing}
    rank = max((w["rank"] for w in existing), default=0)
    added = []
    for league in wanted + can:
        if ("Referee", league.name.casefold()) in known:
            continue
        rank += 1
        added.append({"rank": rank, "role_name": "Referee", "league": league.name})
    return list(existing) + added


def _person_for(Person, request):
    """``(person, outcome)``: outcome is ``"linked"`` for an unlinked person found by the
    requester's e-mail, ``"added"`` for a new (unsaved) person, else ``""``."""
    user = request.user
    person = Person.objects.filter(tournament_id=request.tournament_id, user_id=user.pk).first()
    email = (user.email or "").strip().lower()
    if person is None and email:
        person = (
            Person.objects.filter(tournament_id=request.tournament_id, user__isnull=True)
            .annotate(lower_email=Lower("email"))
            .filter(lower_email=email)
            .first()
        )
        if person is not None:
            person.user_id = user.pk
            return person, "linked"
    if person is None:
        taken = (
            email
            and Person.objects.filter(tournament_id=request.tournament_id)
            .annotate(lower_email=Lower("email"))
            .filter(lower_email=email)
            .exists()
        )
        person = Person(
            tournament_id=request.tournament_id,
            user_id=user.pk,
            first_name=request.first_name,
            last_name=request.last_name,
            email="" if taken else email,
            status=STATUS[request.status],
        )
        return person, "added"
    return person, ""


def forwards(apps, schema_editor):
    Person = apps.get_model("core", "Person")
    VolunteerRequest = apps.get_model("core", "VolunteerRequest")
    counts = defaultdict(Counter)
    added = defaultdict(set)  # tournament id: pks of the people this migration added
    for request in VolunteerRequest.objects.select_related("user").order_by("created_at", "id"):
        person, outcome = _person_for(Person, request)
        tally = counts[request.tournament_id]
        tally["requests"] += 1
        if outcome == "linked":
            tally["linked"] += 1
        status = STATUS[request.status]
        if LEVEL[status] >= LEVEL[person.status]:
            person.status = status
            person.applied_at = request.created_at
            person.decided_by_id = request.decided_by_id
            person.decided_at = request.decided_at
            person.join_link_id = request.join_link_id
            person.wants_referee = request.referee
            person.application_note = request.note
        person.preferred_roles = _wishes(request, person.preferred_roles or [])
        person.save()
        if outcome == "added":
            added[request.tournament_id].add(person.pk)

    for tournament_id, tally in sorted(counts.items()):
        # By the status they ended with: a later request of theirs may have raised it.
        by_status = Counter(
            Person.objects.filter(pk__in=added[tournament_id]).values_list("status", flat=True)
        )
        added_as = {status: by_status[status] for status in ("applied", "approved", "declined")}
        summary(
            apps,
            tournament_id=tournament_id,
            changes={
                "volunteer requests": [str(tally["requests"]), "0"],
                **{f"people added as {status}": ["0", str(n)] for status, n in added_as.items()},
                "people linked to the requester's account": ["0", str(tally["linked"])],
            },
            note=(
                f"Volunteer requests became people: {tally['requests']} request(s); "
                f"{added_as['applied']} person(s) added as applied, {added_as['approved']} as "
                f"approved and {added_as['declined']} as declined; {tally['linked']} existing "
                "person(s) linked to the requester's account by e-mail."
            ),
            migration="core.0077_requests_to_people",
        )


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0076_person_application_fields"),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
