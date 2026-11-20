"""``VolunteerRequest`` folds into ``Person``: a waiting request is a person with status
``applied``. Each request lands on the requester's person (by account, then by e-mail), or on a
new one; the oldest request goes first, so the latest decides, but a person's status is never
lowered (declined < applied < approved). League wishes become ``preferred_roles`` "Referee"
wishes, the preferred leagues ranked before the ones they only can referee."""

import django.db.models.deletion
from django.db import migrations, models
from django.db.models.functions import Lower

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
    return person


def forwards(apps, schema_editor):
    Person = apps.get_model("core", "Person")
    VolunteerRequest = apps.get_model("core", "VolunteerRequest")
    for request in VolunteerRequest.objects.select_related("user").order_by("created_at", "id"):
        person = _person_for(Person, request)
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


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0075_person"),
    ]

    operations = [
        migrations.AddField(
            model_name="person",
            name="join_link",
            field=models.ForeignKey(
                blank=True,
                help_text="The join link they applied through, if any.",
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="people",
                to="core.joinlink",
            ),
        ),
        migrations.AddField(
            model_name="person",
            name="wants_referee",
            field=models.BooleanField(
                default=False,
                help_text="They offered to referee: approving them also makes them a referee.",
            ),
        ),
        migrations.RunPython(forwards, migrations.RunPython.noop),
        migrations.DeleteModel(name="VolunteerRequest"),
    ]
