"""A volunteer's profile and region, and the site's list of past RoboCup tournaments.

A tournament's own list (``VolunteerEvent``) and its ticks (``Person.experience``) go: each tick
becomes an entry "volunteer" in ``Person.past_tournaments``, with the name and year it had.
"""

import django.core.validators
import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models
from django.db.models.functions import Lower

import core.regions
from core.activity.migration_audit import summary

from . import _archive_guards
from ._delete_actions import set_delete_actions

#: The RoboCup tournaments the volunteer form of the old volunteer manager offered, and Incheon.
PAST = [
    (2026, "RoboCup 2026 - Incheon, South Korea"),
    (2026, "European RoboCupJunior Championship 2026 - Wien, Austria"),
    (2026, "RoboCup German Open 2026 - Köln"),
    (2025, "RoboCup 2025 - Salvador, Brazil"),
    (2025, "European RoboCupJunior Championship 2025 - Bari, Italy"),
    (2025, "RoboCup German Open 2025 - Nürnberg"),
    (2024, "RoboCup 2024 - Eindhoven, Netherlands"),
    (2024, "European RoboCupJunior Championship 2024 - Hannover, Germany"),
    (2024, "RoboCup German Open 2024 - Kassel"),
    (2023, "RoboCup 2023 - Bordeaux, France"),
    (2023, "European RoboCupJunior Championship 2023 - Varaždin, Croatia"),
    (2023, "RoboCup German Open 2023 - decentralised"),
    (2022, "RoboCup 2022 - Bangkok, Thailand"),
    (2022, "European RoboCupJunior Championship 2022 - Guimarães, Portugal"),
    (2022, "RoboCup German Open 2022 - decentralised (Junior in Kassel)"),
    (2021, "RoboCup 2021 - Worldwide (virtual)"),
    (2019, "RoboCup 2019 - Sydney, Australia"),
    (2019, "European RoboCupJunior Championship 2019 - Hannover, Germany"),
    (2019, "RoboCup German Open 2019 - Magdeburg"),
    (2018, "RoboCup 2018 - Montreal, Canada"),
    (2018, "European RoboCupJunior Championship 2018 - Montesilvano, Italy"),
    (2018, "RoboCup German Open 2018 - Magdeburg"),
    (2017, "RoboCup 2017 - Nagoya, Japan"),
    (2017, "RoboCup German Open 2017 - Magdeburg"),
    (2016, "RoboCup 2016 - Leipzig, Germany"),
    (2016, "RoboCup German Open 2016 - Magdeburg"),
    (2015, "RoboCup 2015 - Hefei, China"),
    (2015, "RoboCup German Open 2015 - Magdeburg"),
    (2014, "RoboCup 2014 - João Pessoa, Brazil"),
    (2014, "RoboCup German Open 2014 - Magdeburg"),
    (2013, "RoboCup 2013 - Eindhoven, Netherlands"),
    (2013, "RoboCup German Open 2013 - Magdeburg"),
    (2012, "RoboCup 2012 - Mexico City, Mexico"),
    (2012, "RoboCup German Open 2012 - Magdeburg"),
    (2011, "RoboCup 2011 - Istanbul, Turkey"),
    (2011, "RoboCup German Open 2011 - Magdeburg"),
    (2010, "RoboCup 2010 - Singapore"),
    (2010, "RoboCup German Open 2010 - Magdeburg"),
    (2009, "RoboCup 2009 - Graz, Austria"),
    (2009, "RoboCup German Open 2009 - Hannover"),
    (2008, "RoboCup 2008 - Suzhou, China"),
    (2008, "RoboCup German Open 2008 - Hannover"),
    (2007, "RoboCup 2007 - Atlanta, USA"),
    (2007, "RoboCup German Open 2007 - Hannover"),
    (2006, "RoboCup 2006 - Bremen, Germany"),
    (2005, "RoboCup 2005 - Osaka, Japan"),
    (2005, "RoboCup German Open 2005 - Paderborn"),
    (2004, "RoboCup 2004 - Lisbon, Portugal"),
    (2004, "RoboCup German Open 2004 - Paderborn"),
    (2003, "RoboCup 2003 - Padua, Italy"),
    (2003, "RoboCup German Open 2003 - Paderborn"),
    (2002, "RoboCup 2002 - Fukuoka, Japan"),
    (2002, "RoboCup German Open 2002 - Paderborn"),
    (2001, "RoboCup 2001 - Seattle, USA"),
    (2001, "RoboCup German Open 2001 - Paderborn"),
    (2000, "RoboCup 2000 - Melbourne, Australia"),
    (1999, "RoboCup 1999 - Stockholm, Sweden"),
    (1998, "RoboCup 1998 - Paris, France"),
    (1997, "RoboCup 1997 - Nagoya, Japan"),
]


def fill_list(apps, editor):
    PastTournament = apps.get_model("core", "PastTournament")
    PastTournament.objects.bulk_create(
        [PastTournament(name=name, year=year) for year, name in PAST]
    )


def as_answer(ticked):
    """The ``(name, year)`` pairs somebody ticked, as their answer. Two names that differ only in
    case are one tournament now, under the first name."""
    entries = {}
    for name, year in ticked:
        entries.setdefault(
            (-year, name.lower()), {"name": name, "year": year, "role": "volunteer"}
        )
    return [entries[key] for key in sorted(entries)]


def move_ticks(apps, editor):
    Person = apps.get_model("core", "Person")
    VolunteerEvent = apps.get_model("core", "VolunteerEvent")
    ticks = {}
    for person, tournament, name, year in Person.experience.through.objects.values_list(
        "person_id", "person__tournament_id", "volunteerevent__name", "volunteerevent__year"
    ).order_by("volunteerevent_id"):
        ticks.setdefault(tournament, {}).setdefault(person, []).append((name, year))
    for answers in ticks.values():
        for person, ticked in answers.items():
            Person.objects.filter(pk=person).update(past_tournaments=as_answer(ticked))
    listed = VolunteerEvent.objects.values_list("tournament_id").annotate(models.Count("pk"))
    for tournament, count in listed.order_by("tournament_id"):
        summary(
            apps,
            tournament_id=tournament,
            changes={"past tournaments": [str(count), "0"]},
            note=(
                "Past tournaments are one list for the whole site now. "
                f"People who keep the ones they had ticked: {len(ticks.get(tournament, {}))}."
            ),
            migration="core.0028_profile_and_past_tournaments",
        )


def install_delete_actions(apps, editor):
    set_delete_actions(apps, editor, {"VolunteerProfile": ("user",)})


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0027_enquiry_without_tournament"),
    ]

    operations = [
        migrations.RunPython(_archive_guards.suspend, _archive_guards.restore),
        migrations.AddField(
            model_name='person',
            name='region',
            field=models.CharField(blank=True, choices=core.regions.region_choices, db_default='', default='', max_length=50),
        ),
        migrations.CreateModel(
            name='VolunteerProfile',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('gender', models.CharField(blank=True, choices=[('male', 'Male'), ('female', 'Female'), ('unisex', 'Other')], default='', max_length=10)),
                ('region', models.CharField(blank=True, choices=core.regions.region_choices, default='', max_length=50)),
                ('age', models.PositiveSmallIntegerField(blank=True, null=True, validators=[django.core.validators.MinValueValidator(10), django.core.validators.MaxValueValidator(120)])),
                ('english_proficiency', models.CharField(blank=True, choices=[('none', 'None'), ('basic', 'Basic'), ('intermediate', 'Intermediate'), ('fluent', 'Fluent'), ('native', 'Native')], default='', max_length=12)),
                ('languages', models.CharField(blank=True, default='', max_length=200)),
                ('tshirt_size', models.CharField(blank=True, choices=[('xs', 'XS'), ('s', 'S'), ('m', 'M'), ('l', 'L'), ('xl', 'XL'), ('xxl', 'XXL'), ('xxxl', 'XXXL')], default='', max_length=4)),
                ('past_tournaments', models.JSONField(blank=True, db_default=[], default=list)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('user', models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name='volunteer_profile', to=settings.AUTH_USER_MODEL)),
            ],
        ),
        migrations.RunPython(install_delete_actions, migrations.RunPython.noop),
        migrations.CreateModel(
            name="PastTournament",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("name", models.CharField(max_length=120)),
                ("year", models.PositiveSmallIntegerField(validators=[django.core.validators.MinValueValidator(1997)])),
            ],
            options={
                "ordering": ["-year", "name"],
                "constraints": [models.UniqueConstraint(Lower("name"), models.F("year"), name="core_past_tournament_uniq", violation_error_message="This tournament is already on the list.")],
            },
        ),
        migrations.AddField(
            model_name="person",
            name="past_tournaments",
            field=models.JSONField(blank=True, db_default=[], default=list, help_text="The RoboCup tournaments they have been to (core.people.past_tournaments)."),
        ),
        migrations.RunPython(fill_list, migrations.RunPython.noop),
        migrations.RunPython(move_ticks, migrations.RunPython.noop),
        migrations.RemoveField(model_name="person", name="experience"),
        migrations.DeleteModel(name="VolunteerEvent"),
        migrations.RunPython(_archive_guards.restore, _archive_guards.suspend),
    ]
