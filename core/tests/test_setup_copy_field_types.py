"""Copied type codes remain usable through the target's real field/league choices."""

import pytest

from core.fields import types as field_types
from core.forms.tournament import LeagueForm
from core.models import FieldType
from core.setup.copy_tournament import copy_setup
from core.tests.factories import FieldFactory, LeagueFactory, TournamentFactory

pytestmark = pytest.mark.django_db


def test_copy_preserves_custom_catalog_labels_order_and_removed_seeds():
    source, target = TournamentFactory(), TournamentFactory()
    source.field_types.filter(code__in=["2v2", "line", "maze"]).delete()
    renamed = source.field_types.get(code="1v1")
    renamed.name, renamed.order = "Small arena", 30
    renamed.save()
    FieldType.objects.create(tournament=source, code="precision", name="Precision arena", order=5)
    LeagueFactory(tournament=source, table_type="precision")
    FieldFactory(tournament=source, table_type="precision")

    report = copy_setup(source, target)

    assert list(target.field_types.values_list("code", "name", "order")) == [
        ("precision", "Precision arena", 5),
        ("1v1", "Small arena", 30),
    ]
    assert field_types.label_for(target.fields.get()) == "Precision arena"
    form = LeagueForm(instance=target.leagues.get(), tournament=target)
    assert ("precision", "Precision arena") in list(form.fields["table_type"].choices)
    assert report.counts["field types"] == 2
    assert source.field_types.get(code="precision").name == "Precision arena"


def test_unchanged_seed_catalog_keeps_one_copy_of_each_code():
    source, target = TournamentFactory(), TournamentFactory()
    copy_setup(source, target)
    assert list(target.field_types.values_list("code", "name", "order")) == list(
        source.field_types.values_list("code", "name", "order")
    )
