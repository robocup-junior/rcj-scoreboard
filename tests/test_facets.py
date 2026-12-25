"""The facet helper relies on pytest's private fixture cache to build a function fixture again
inside each facet; this fails if a pytest upgrade changes that."""

import importlib.util
import os
from types import SimpleNamespace

import pytest
from django.conf import settings as django_settings

from core.models import League
from core.tests.factories import LeagueFactory
from tests.facets import Scenario, facet, facets_not_run, run_scenario, scenario
from tests.helpers import signed_in

pytestmark = pytest.mark.django_db

BUILT = []


@pytest.fixture
def fresh():
    BUILT.append(1)
    yield len(BUILT)
    BUILT.append(-1)


def test_each_facet_builds_and_tears_down_its_own_fixture(request):
    BUILT.clear()
    with facet(request) as get:
        assert get("fresh") == 1
    assert BUILT == [1, -1]
    with facet(request) as get:
        assert get("fresh") == 3
    assert BUILT == [1, -1, 1, -1]


def test_an_unlogged_write_fails_before_its_rollback_forgets_it():
    league = LeagueFactory()
    rows = League.objects.filter(pk=league.pk)
    with (
        pytest.raises(AssertionError, match=r"(?s)\[facet bulk\].*update of League"),
        facet("bulk"),
    ):
        rows.update(name="Renamed")


@pytest.fixture
def world(tournament):
    return SimpleNamespace(tournament=tournament, names=["a"], league=LeagueFactory())


@pytest.fixture
def patched_mode(monkeypatch):
    """A fixture that patches through the test-wide monkeypatch (an autouse one started it)."""
    monkeypatch.setenv("FACET_MODE", "fixture")


class TestEachFacetStartsClean(Scenario, shared=("world", "client", "tournament", "monkeypatch")):
    """Every case leaves a mess and checks that it found none, so the order does not matter."""

    @pytest.mark.parametrize("round", [1, 2])
    def facet_shared_rows_and_objects_are_put_back(self, world, tournament, round):
        assert world.tournament is tournament and tournament.name != "Renamed"
        assert world.names == ["a"] and not hasattr(world, "extra")
        assert world.league.pk and League.objects.filter(pk=world.league.pk).exists()
        tournament.name = "Renamed"
        tournament.save()
        world.names.append("b")
        world.extra = 1
        world.league.delete()

    @pytest.mark.parametrize("round", [1, 2])
    def facet_a_login_ends_with_its_facet(self, host_client, client, scorer, round):
        assert host_client is client
        signed_in(scorer, client)

    def facet_the_shared_client_is_signed_out(self, client):
        assert "_auth_user_id" not in client.session

    @pytest.mark.usefixtures("patched_mode")
    @pytest.mark.parametrize(("name", "value"), [("SITE_ONE", 1), ("SITE_TWO", 2)], ids="ab")
    def facet_patches_end_with_their_facet(self, monkeypatch, settings, name, value):
        assert os.environ["FACET_MODE"] == "fixture"
        assert not hasattr(django_settings, "FACET_SETTING")
        assert not {"SITE_ONE", "SITE_TWO"} & os.environ.keys()
        monkeypatch.setenv(name, str(value))
        settings.FACET_SETTING = value

    @pytest.mark.parametrize("round", [1, 2])
    def facet_no_patch_is_left(self, round):
        assert "FACET_MODE" not in os.environ


def test_every_failing_facet_is_reported_by_name_and_the_others_run(request):
    ran, failed = [], []

    @pytest.mark.parametrize("n", [1, 2])
    def facet_odd(n):
        ran.append(n)
        assert n == 1, "even"

    def facet_error():
        League.objects.get(pk=0)

    def facet_no_error_raised():
        with pytest.raises(ValueError):
            pass

    def facet_skipped():
        pytest.skip("only this facet")

    def facet_last():
        ran.append("last")

    run_scenario(
        request,
        [facet_odd, facet_error, facet_no_error_raised, facet_skipped, facet_last],
        {},
        report=lambda label, error: failed.append((label, type(error).__name__)),
    )
    assert ran == [1, 2, "last"]
    assert failed == [
        ("facet_odd[2]", "AssertionError"),
        ("facet_error", "DoesNotExist"),
        ("facet_no_error_raised", "Failed"),
        ("facet_skipped", "Skipped"),
    ]


def test_a_scenario_refuses_what_it_would_drop_or_mix_up(request, host_client, scorer_client):
    def facet_fine():
        pass

    @pytest.mark.sweep
    def facet_marked():
        pass

    @pytest.mark.parametrize("n", [])
    def facet_empty(n):
        pass

    @pytest.mark.parametrize("n", [1])
    def facet_unknown():
        pass

    for facets, shared, message in (
        ([], {}, "runs no facet"),
        ([facet_marked], {}, "cannot carry the mark sweep"),
        ([facet_empty], {}, "no case"),
        ([facet_fine], {"a": host_client, "b": scorer_client}, "sign in one client"),
    ):
        with pytest.raises((AssertionError, ValueError), match=message):
            run_scenario(request, facets, shared)
    errors = []
    run_scenario(request, [facet_unknown], {}, report=lambda label, error: errors.append(error))
    assert [type(error) for error in errors] == [TypeError]


@pytest.mark.parametrize(
    "code, lost",
    [
        ("test_it = scenario()", ["TestIt.facet_b", "_case_c"]),
        (
            "test_it = scenario(facets=[facet_a])\ndef test_c(): _case_c()",
            ["TestIt.facet_b"],
        ),
        ("check = scenario()\nx = TestIt.facet_b, _case_c", ["check (pytest collects only"]),
        (
            "test_it = scenario()\ntest_too = scenario()\nx = TestIt.facet_b, _case_c",
            ["two scenarios without facets"],
        ),
        ("def test_all(): facet_a(), TestIt().facet_b(), _case_c()", []),
    ],
)
def test_a_facet_that_nothing_runs_is_found(tmp_path, code, lost):
    path = tmp_path / "facet_module.py"
    path.write_text(
        "from tests.facets import scenario\n"
        "def facet_a(): pass\n"
        "class TestIt:\n    def facet_b(self): pass\n"
        f"def _case_c(): 'facet_a facet_b _case_c'\n{code}\n"
    )
    spec = importlib.util.spec_from_file_location("facet_module", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    found = facets_not_run(module)
    assert len(found) == len(lost)
    assert all(name.startswith(want) for name, want in zip(found, lost, strict=True)), found


test_a_module_scenario_runs_only_the_listed = scenario(
    facets=[lambda tournament: tournament.refresh_from_db()]
)
