"""The registry sports plug into; the inspection app itself imports no sport."""

import pytest

from inspection import sports


class _Hooks:
    has_before_each = False

    def occasion_label(self, key):
        return f"run {key}"


@pytest.fixture
def clean_registry():
    saved = dict(sports._REGISTRY)
    yield
    sports._REGISTRY.clear()
    sports._REGISTRY.update(saved)


def test_a_registered_sport_is_found_by_its_key(clean_registry):
    hooks = _Hooks()
    sports.register("curling", hooks)
    assert sports.hooks_for("curling") is hooks
    assert sports.occasion_label("curling", "run:3") == "run run:3"


def test_an_unknown_sport_has_no_hooks(clean_registry):
    assert sports.hooks_for("curling") is None
    assert sports.occasion_label("curling", "run:3") == ""
    assert sports.occasion_starts("curling", ["run:3"]) == {}


def test_soccer_registers_itself_when_the_apps_load():
    assert sports.hooks_for("soccer") is not None
    assert sports.defaults_for("soccer") == sports.SportDefaults(2, "block")
    assert sports.defaults_for("rescue") == sports.SportDefaults(1, "warn", robots_fixed=True)
    assert sports.defaults_for("curling") == sports.defaults_for("soccer")
