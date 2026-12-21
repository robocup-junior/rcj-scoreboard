import re

import django.db.models.deletion
from django.db import migrations, models

from ._delete_actions import set_delete_actions

#: The volunteer mail log's purposes (``core.mail.volunteer_texts.VOLUNTEER_LOG_PURPOSES``)
#: whose mail goes to one volunteer (a draft reminder to the account that later applied).
TO_VOLUNTEER = (
    "application_received",
    "draft_reminder",
    "accepted",
    "role_assigned",
    "rejected",
    "notice_changed",
    "cvent_registered",
    "accommodation_confirmed",
)
NOTICE_KEY = re.compile(r"notice-changed:(\d+):")
ACCOMMODATION_KEY = re.compile(r"accommodation-change:(\d+):")


def install_delete_actions(apps, editor):
    # The previous release deletes people without knowing this column: let the database clear it.
    set_delete_actions(apps, editor, {"OutboundEmail": ("person",)})


def link_volunteer_mail(apps, schema_editor):
    """Link the volunteer mail sent before this migration to its volunteer: the one its dedupe
    key names (a changed notice or a confirmed accommodation change), else the one volunteer of
    the tournament whose application or account address it went to. Mail to an address several
    volunteers use stays unlinked, and archiving keeps matching it by address. No page shows the
    link, so no change-log entry."""
    OutboundEmail = apps.get_model("core", "OutboundEmail")
    Person = apps.get_model("core", "Person")
    AccommodationRequest = apps.get_model("core", "AccommodationRequest")
    rows = (
        OutboundEmail.objects.filter(kind="volunteer", person__isnull=True)
        .only("tournament_id", "to_email", "types", "dedupe_key")
        .order_by("tournament_id", "pk")
    )
    owners = {}  # tournament id: {lower-case address: {person ids}}
    people = {}  # tournament id: {person ids}
    linked = []
    for row in rows.iterator(chunk_size=2000):
        if not set(row.types or ()) & set(TO_VOLUNTEER):
            continue
        tid = row.tournament_id
        if tid not in owners:
            owners[tid], people[tid] = {}, set()
            for pk, email, account in Person.objects.filter(tournament_id=tid).values_list(
                "pk", "email", "user__email"
            ):
                people[tid].add(pk)
                for address in {(email or "").lower(), (account or "").lower()} - {""}:
                    owners[tid].setdefault(address, set()).add(pk)
        key = row.dedupe_key or ""
        if found := NOTICE_KEY.match(key):
            named = int(found[1])
        elif found := ACCOMMODATION_KEY.match(key):
            named = (
                AccommodationRequest.objects.filter(pk=found[1])
                .values_list("person_id", flat=True)
                .first()
            )
        else:
            named = None
        if named in people[tid]:
            row.person_id = named
        else:
            candidates = owners[tid].get(row.to_email.lower(), set())
            if len(candidates) != 1:
                continue
            (row.person_id,) = candidates
        linked.append(row)
    OutboundEmail.objects.bulk_update(linked, ["person"], batch_size=1000)


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0015_archive_policy"),
    ]

    operations = [
        migrations.AddField(
            model_name="outboundemail",
            name="person",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="+",
                to="core.person",
            ),
        ),
        migrations.RunPython(install_delete_actions, migrations.RunPython.noop),
        migrations.RunPython(link_volunteer_mail, migrations.RunPython.noop),
    ]
