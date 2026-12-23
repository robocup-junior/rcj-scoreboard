import pytest

from core.models import League
from core.sports import SPORTS, ordered_sports

pytestmark = pytest.mark.sweep

ORDER = ["rescue", "onstage", "soccer"]


def test_sports_default_order_is_rescue_onstage_soccer():
    assert [sport.key for sport in SPORTS] == ORDER
    assert [sport.key for sport in ordered_sports()] == ORDER


def test_type_pickers_list_rescue_onstage_soccer():
    assert [key for key, _label in League.Type.ordered_choices()] == ORDER
    assert {key for key, _label in League.Type.ordered_choices()} == set(League.Type.values)
