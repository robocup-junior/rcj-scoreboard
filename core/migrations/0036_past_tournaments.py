"""The site's list of past RoboCup tournaments, and volunteers' answers beside their other details.

A tournament's own list (``VolunteerEvent``) and its ticks (``Person.experience``) go: each tick
becomes an entry "volunteer" in ``Person.past_tournaments``, with the name and year it had.
"""

import django.core.validators
from django.db import migrations, models

from core.activity.migration_audit import summary

#: The RoboCup tournaments the volunteer form of the old volunteer manager offered.
PAST = [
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


def move_ticks(apps, editor):
    Person = apps.get_model("core", "Person")
    VolunteerEvent = apps.get_model("core", "VolunteerEvent")
    ticks = {}
    for person, tournament, name, year in Person.experience.through.objects.values_list(
        "person_id", "person__tournament_id", "volunteerevent__name", "volunteerevent__year"
    ):
        ticks.setdefault(tournament, {}).setdefault(person, []).append(
            {"name": name, "year": year, "role": "volunteer"}
        )
    for answers in ticks.values():
        for person, entries in answers.items():
            entries.sort(key=lambda entry: (-entry["year"], entry["name"].casefold()))
            Person.objects.filter(pk=person).update(past_tournaments=entries)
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
            migration="core.0036_past_tournaments",
        )


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0035_unconfirmed_application"),
    ]

    operations = [
        migrations.CreateModel(
            name="PastTournament",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("name", models.CharField(max_length=120)),
                ("year", models.PositiveSmallIntegerField(validators=[django.core.validators.MinValueValidator(1997)])),
            ],
            options={
                "ordering": ["-year", "name"],
                "constraints": [models.UniqueConstraint(fields=("name", "year"), name="core_past_tournament_uniq")],
            },
        ),
        migrations.AddField(
            model_name="person",
            name="past_tournaments",
            field=models.JSONField(blank=True, db_default=[], default=list, help_text="The RoboCup tournaments they have been to (core.people.past_tournaments)."),
        ),
        migrations.AddField(
            model_name="volunteerprofile",
            name="past_tournaments",
            field=models.JSONField(blank=True, db_default=[], default=list),
        ),
        migrations.RunPython(fill_list, migrations.RunPython.noop),
        migrations.RunPython(move_ticks, migrations.RunPython.noop),
        migrations.RemoveField(model_name="person", name="experience"),
        migrations.DeleteModel(name="VolunteerEvent"),
    ]
