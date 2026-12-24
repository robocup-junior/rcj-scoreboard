"""Ring signatures: what the browser signs is what the server verifies, and nothing else is.

``fixtures/ballot_vectors.json`` was signed by ``static/js/regional_ballot.js``
(``scripts/regional_ballot_vectors.mjs make``), so these tests fail when the two sides stop
agreeing on a byte of the format.
"""

import dataclasses
import json
from pathlib import Path

import pytest

from regional.ballot import lsag, ristretto

VECTORS = json.loads((Path(__file__).parent / "fixtures" / "ballot_vectors.json").read_text())
UID = VECTORS["election"]
BASE = lsag.election_base(UID)
CASES = VECTORS["cases"]
#: The case signed by the third of three keys.
CASE = CASES[2]


def _ring(case) -> list[bytes]:
    return [bytes.fromhex(key) for key in case["ring"]]


def _signature(case, **changed) -> lsag.Signature:
    signed = {**case["signature"], **changed}
    return lsag.Signature.from_hex(signed["tag"], signed["c0"], signed["s"])


def _message(case, uid=UID, **changed) -> bytes:
    values = {"option": case["option"], "roll_seq": case["roll_seq"], **changed}
    return lsag.ballot_message(uid, values["option"], values["roll_seq"])


def _verifies(case, *, ring=None, message=None, base=BASE, signature=None) -> bool:
    return lsag.verify(
        _ring(case) if ring is None else ring,
        _message(case) if message is None else message,
        base,
        signature or _signature(case),
    )


def test_python_derives_what_the_browser_derived():
    assert ristretto.encode(BASE).hex() == VECTORS["base"]
    for key in VECTORS["keys"]:
        secret = ristretto.scalar_from_bytes(bytes.fromhex(key["secret"]))
        assert lsag.public_key(secret).hex() == key["public"]
        assert lsag.key_tag(secret, BASE).hex() == key["tag"]
    for case in CASES:
        assert lsag.ring_digest(_ring(case)).hex() == case["ring_digest"]


@pytest.mark.parametrize("case", CASES, ids=lambda case: f"{len(case['ring'])}-{case['index']}")
def test_a_ballot_signed_in_the_browser_verifies(case):
    assert _verifies(case)
    # The tag names the key that signed, whatever the ring or the choice.
    assert case["signature"]["tag"] == VECTORS["keys"][case["index"]]["tag"]


OTHER_UID = "3b0e8a52-6d1f-4c77-9a40-5f2d8c1e7b97"


@pytest.mark.parametrize(
    "changed",
    [
        {"message": _message(CASE, option=CASE["option"] + 1)},
        {"message": _message(CASE, roll_seq=CASE["roll_seq"] + 1)},
        {"message": _message(CASE, uid=OTHER_UID)},
        {"base": lsag.election_base(OTHER_UID)},
        {"ring": _ring(CASE)[::-1]},
        {"ring": _ring(CASE)[:2]},
        {"ring": [*_ring(CASE)[:2], bytes.fromhex(VECTORS["keys"][3]["public"])]},
        {"signature": _signature(CASE, tag=VECTORS["keys"][0]["tag"])},
        {"signature": _signature(CASE, s=CASE["signature"]["s"][::-1])},
        {"signature": _signature(CASE, c0=CASE["signature"]["s"][0])},
        {"signature": _signature(CASE, tag="00" * 32)},
    ],
    ids=[
        "other option",
        "other roll position",
        "other election in the message",
        "other election's base",
        "ring in another order",
        "ring without the signer",
        "signer's key swapped for another",
        "another key's tag",
        "responses in another order",
        "another challenge",
        "the identity as tag",
    ],
)
def test_a_changed_ballot_does_not_verify(changed):
    assert not _verifies(CASE, **changed)


@pytest.mark.parametrize(
    "changed",
    [
        {"c0": ristretto.ORDER.to_bytes(32, "little").hex()},
        {"tag": CASE["signature"]["tag"].upper()},
        {"tag": CASE["signature"]["tag"][:62]},
        {"s": [*CASE["signature"]["s"][:2], 5]},
        {"s": "ab" * 32},
    ],
    ids=["scalar not reduced", "upper case", "too short", "a number", "not a list"],
)
def test_a_malformed_signature_is_not_parsed(changed):
    with pytest.raises(ValueError):
        _signature(CASE, **changed)


def test_python_signs_what_python_verifies_and_gives_the_same_tag_every_time():
    ring = _ring(CASE)
    secret = ristretto.scalar_from_bytes(bytes.fromhex(VECTORS["keys"][1]["secret"]))

    first = lsag.sign(ring, _message(CASE), BASE, secret, 1)
    second = lsag.sign(ring, _message(CASE, option=1), BASE, secret, 1)

    assert lsag.verify(ring, _message(CASE), BASE, first)
    assert first.tag == second.tag
    assert dataclasses.replace(first, tag=b"") != second  # the rest of a signature is fresh


@pytest.mark.parametrize("key", ["00" * 32, "ff" * 32, "zz" * 32, "e2f2"])
def test_a_public_key_must_be_a_group_element_other_than_the_identity(key):
    with pytest.raises(ValueError):
        lsag.parse_public_key(key)
