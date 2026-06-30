"""Affiliation -> ISO-2 resolution. Real strings from the three tournaments."""

import pytest

from soccer.catigoal.country import resolve_country


@pytest.mark.parametrize(
    "affiliation, expected",
    [
        # RCJI25: "School - Country" (country last)
        ("Gymnázium Grösslingová 18, Bratislava - Slovakia", "SK"),
        ("RITSUMEIKAN MORIYAMA SENIOR HIGH SCHOOL - Japan", "JP"),
        ("Princeton Soccer Robotistry - USA", "US"),
        ("Escola dos Moradores de Macau - China", "CN"),
        # The pycountry KP/KR hazard — must be KR (South), never KP:
        ("NAMDONG HIGHTECH -Republic of Korea", "KR"),
        ("Ministry of Education - United Arab Emirates", "AE"),
        # RCJE26: "Country - School" (country first)
        ("Germany - Lessing-Gymnasium Neu-Ulm", "DE"),
        ("Italy - IIS Cobianchi - Elettra Robotics Lab", "IT"),
        # RCJE2025: bare country
        ("Italy", "IT"),
        ("Slovenia", "SI"),
        ("Brasil", "BR"),  # Portuguese spelling via alias map
        # Unresolvable -> None (no country present)
        ("", None),
        ("INTERNATIONAL", None),
        ("SSL University", None),
    ],
)
def test_resolve_country(affiliation, expected):
    assert resolve_country(affiliation) == expected


def test_no_real_team_misclassified_across_all_fixtures():
    """Regression guard: over every distinct affiliation in the fixtures,
    resolution is never WRONG (it may be None, never a wrong country)."""
    from soccer.tests.catigoal_fixtures import SLUGS, load_payload

    pinned = {"Republic of Korea": "KR", "Brasil": "BR", "United arab emirates": "AE"}
    for slug in SLUGS:
        payload = load_payload(slug, "matches")
        affs = set()
        for m in payload["matches"]:
            for k in ("team1", "team2"):
                t = m.get(k)
                if t:
                    affs.add(t.get("affiliation") or "")
        for aff in affs:
            code = resolve_country(aff)
            assert code is None or (isinstance(code, str) and len(code) == 2)
            for needle, want in pinned.items():
                if needle.lower() in aff.lower():
                    assert code == want, f"{aff!r} -> {code}, want {want}"
