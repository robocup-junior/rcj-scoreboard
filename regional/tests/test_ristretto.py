"""The ristretto255 group against the test vectors of RFC 9496, Appendix A."""

import json
from pathlib import Path

import pytest

from regional.ballot import ristretto

VECTORS = json.loads((Path(__file__).parent / "fixtures" / "rfc9496_vectors.json").read_text())


def test_multiples_of_the_generator_encode_as_in_the_rfc():
    point = ristretto.IDENTITY
    for number, expected in enumerate(VECTORS["multiples"]):
        assert ristretto.encode(point).hex() == expected, number
        assert ristretto.encode(ristretto.multiply(number, ristretto.BASE)).hex() == expected
        assert ristretto.encode(ristretto.decode(bytes.fromhex(expected))).hex() == expected
        point = ristretto.add(point, ristretto.BASE)


@pytest.mark.parametrize("encoding", VECTORS["invalid"])
def test_encodings_the_rfc_says_must_be_rejected_are_rejected(encoding):
    with pytest.raises(ValueError):
        ristretto.decode(bytes.fromhex(encoding))


@pytest.mark.parametrize("pair", VECTORS["from_uniform"], ids=lambda pair: pair["output"][:8])
def test_elements_derived_from_uniform_bytes_match_the_rfc(pair):
    point = ristretto.from_uniform(bytes.fromhex(pair["input"]))

    assert ristretto.encode(point).hex() == pair["output"]


def test_double_multiply_is_the_sum_of_the_two_products():
    other = ristretto.multiply(7, ristretto.BASE)

    both = ristretto.double_multiply(5, ristretto.BASE, ristretto.ORDER - 3, other)

    # 5·B + (-3)·7·B = -16·B
    assert ristretto.equals(both, ristretto.multiply(ristretto.ORDER - 16, ristretto.BASE))


@pytest.mark.parametrize("value", [ristretto.ORDER, 2**256 - 1])
def test_a_scalar_at_or_above_the_group_order_is_refused(value):
    with pytest.raises(ValueError):
        ristretto.scalar_from_bytes(value.to_bytes(32, "little"))
