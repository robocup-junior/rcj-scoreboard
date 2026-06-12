# CatiGoal Match Ingest (Part 1) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Import matches published on the legacy CatiGoal app into this app as scheduled fixtures, via a `manage.py import_catigoal` command with a dry-run preview and an idempotent, fast (`bulk_create`) commit.

**Architecture:** A read-only `urllib` client fetches CatiGoal's `leagues`+`matches` JSON → typed feed DTOs → a pure `ImportPlanner` that diffs against existing rows (keyed on `external_ref`) and emits a classified `Plan` (+ warnings) → a transactional `ImportCommitter` that writes the graph in dependency order, using `bulk_create`/`bulk_update` for matches. A management command wires it up with `--dry-run`.

**Tech Stack:** Django 6 / Python 3.14, `django-countries` (already a dep), stdlib `urllib` (no new dependency — `requests` is deferred to the later push-back phase), pytest + pytest-django + factory_boy.

**Scope note:** This plan delivers the importer in two phases against the same planner/committer engine:
- **Phase 1 — engine + CLI** (Tasks 1–16): the operator path, working/testable on its own.
- **Phase 2 — host web preview→confirm flow** (Tasks 17–20, spec §6.7): so the import is usable from the website, not only the command line.

Tasks 17–20 are detailed (with complete code) at the end of this document only after the engine signatures are fixed by Phase 1 — see "Phase 2" below. Reference spec: `docs/superpowers/specs/2026-06-12-catigoal-match-ingest-design.md`.

**Home:** All new code lives under `soccer/` — this importer writes `soccer.Match`/`Referee` and reads `core` models in the allowed dependency direction (soccer→core). Package: `soccer/catigoal/`.

**Conventions used throughout:**
- Run a single test: `cd /Users/mrshu/work/dev/robocup-junior/rcj-scoreboard && uv run pytest <path>::<test> -v`
- Run a module's tests: `uv run pytest soccer/tests/test_catigoal_<x>.py -v`
- DB tests are marked `@pytest.mark.django_db`. Factories live in `core/tests/factories.py`.
- Commit after each task with a Conventional Commit message.

---

## Task 1: Cache the three real feeds as test fixtures

**Files:**
- Create: `soccer/tests/fixtures/catigoal/RCJI25.json`, `RCJI25_leagues.json`, `RCJE26.json`, `RCJE26_leagues.json`, `RCJE2025.json`, `RCJE2025_leagues.json`

- [ ] **Step 1: Copy the cached real feeds into the repo as fixtures**

Run:
```bash
cd /Users/mrshu/work/dev/robocup-junior/rcj-scoreboard
mkdir -p soccer/tests/fixtures/catigoal
for s in RCJI25 RCJE26 RCJE2025; do
  cp /tmp/catigoal/$s.json soccer/tests/fixtures/catigoal/$s.json
  cp /tmp/catigoal/${s}_leagues.json soccer/tests/fixtures/catigoal/${s}_leagues.json
done
ls -la soccer/tests/fixtures/catigoal/
```
Expected: 6 JSON files present. If `/tmp/catigoal/*.json` is missing, re-fetch first:
```bash
for s in RCJI25 RCJE26 RCJE2025; do
  curl -s "https://catigoal.com/rest/v1/$s/matches?format=json" -o /tmp/catigoal/$s.json
  curl -s "https://catigoal.com/rest/v1/$s/leagues?format=json" -o /tmp/catigoal/${s}_leagues.json
done
```

- [ ] **Step 2: Add a fixtures path helper for tests**

Create `soccer/tests/catigoal_fixtures.py`:
```python
"""Helpers for loading the cached CatiGoal feed fixtures in tests."""
import json
from pathlib import Path

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "catigoal"
SLUGS = ["RCJI25", "RCJE26", "RCJE2025"]


def load_payload(slug, resource):
    """resource is 'matches' or 'leagues'. Returns the parsed dict."""
    name = f"{slug}.json" if resource == "matches" else f"{slug}_leagues.json"
    return json.loads((FIXTURE_DIR / name).read_text())
```

- [ ] **Step 3: Commit**

```bash
git add soccer/tests/fixtures/catigoal/ soccer/tests/catigoal_fixtures.py
git commit -m "test: add cached CatiGoal feed fixtures for the importer"
```

---

## Task 2: `soccer/catigoal` package + read-only client

**Files:**
- Create: `soccer/catigoal/__init__.py`, `soccer/catigoal/client.py`
- Test: `soccer/tests/test_catigoal_client.py`

- [ ] **Step 1: Write the failing test**

Create `soccer/tests/test_catigoal_client.py`:
```python
"""Client fetches leagues+matches from a CatiGoal-style endpoint (offline)."""
import io
import json

from soccer.catigoal.client import DEFAULT_BASE_URL, RawFeed, fetch_feed


class _FakeOpener:
    """Stand-in for urllib opener: records URLs, returns canned JSON bytes."""

    def __init__(self, by_url):
        self.by_url = by_url
        self.seen = []

    def open(self, req, timeout=None):  # req is a urllib.request.Request
        url = req.full_url
        self.seen.append(url)
        return io.BytesIO(json.dumps(self.by_url[url]).encode("utf-8"))


def test_fetch_feed_hits_both_endpoints_and_parses():
    base = DEFAULT_BASE_URL
    opener = _FakeOpener({
        f"{base}/rest/v1/RCJI25/matches?format=json": {
            "tournament_name": "Salvador 2025", "matches": [{"number": 1}]},
        f"{base}/rest/v1/RCJI25/leagues?format=json": {
            "tournament_name": "Salvador 2025", "leagues": [{"abbrev": "OPEN"}]},
    })

    feed = fetch_feed("RCJI25", opener=opener)

    assert isinstance(feed, RawFeed)
    assert feed.slug == "RCJI25"
    assert feed.matches_payload["matches"] == [{"number": 1}]
    assert feed.leagues_payload["leagues"] == [{"abbrev": "OPEN"}]
    assert opener.seen == [
        f"{base}/rest/v1/RCJI25/matches?format=json",
        f"{base}/rest/v1/RCJI25/leagues?format=json",
    ]


def test_fetch_feed_respects_custom_base_url():
    base = "https://example.test"
    opener = _FakeOpener({
        f"{base}/rest/v1/X/matches?format=json": {"matches": []},
        f"{base}/rest/v1/X/leagues?format=json": {"leagues": []},
    })
    feed = fetch_feed("X", base_url=base + "/", opener=opener)
    assert feed.base_url == base  # trailing slash stripped
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest soccer/tests/test_catigoal_client.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'soccer.catigoal'`

- [ ] **Step 3: Write minimal implementation**

Create `soccer/catigoal/__init__.py` (empty):
```python
```

Create `soccer/catigoal/client.py`:
```python
"""Read-only fetch of CatiGoal's public DRF feed.

Uses stdlib urllib (no new dependency) because Part 1 only issues GETs.
The later push-back phase, which needs Django session + CSRF, is the place
to introduce ``requests`` if desired.
"""
import json
import urllib.request
from dataclasses import dataclass

DEFAULT_BASE_URL = "https://catigoal.com"


class CatigoalError(Exception):
    """Raised when a CatiGoal endpoint is unreachable or returns bad JSON."""


@dataclass(frozen=True)
class RawFeed:
    slug: str
    base_url: str
    matches_payload: dict
    leagues_payload: dict


def _get_json(url, *, opener, timeout):
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        with opener.open(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8")
    except OSError as exc:  # URLError/HTTPError/socket timeout all subclass OSError
        raise CatigoalError(f"Failed to fetch {url}: {exc}") from exc
    try:
        return json.loads(body)
    except ValueError as exc:
        raise CatigoalError(f"Non-JSON response from {url}") from exc


def fetch_feed(slug, *, base_url=DEFAULT_BASE_URL, opener=None, timeout=30):
    """Fetch the matches + leagues payloads for ``slug``. Returns a RawFeed."""
    opener = opener or urllib.request.build_opener()
    base = base_url.rstrip("/")
    matches = _get_json(f"{base}/rest/v1/{slug}/matches?format=json",
                        opener=opener, timeout=timeout)
    leagues = _get_json(f"{base}/rest/v1/{slug}/leagues?format=json",
                        opener=opener, timeout=timeout)
    return RawFeed(slug=slug, base_url=base,
                   matches_payload=matches, leagues_payload=leagues)
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest soccer/tests/test_catigoal_client.py -v`
Expected: PASS (2 tests)

- [ ] **Step 5: Commit**

```bash
git add soccer/catigoal/__init__.py soccer/catigoal/client.py soccer/tests/test_catigoal_client.py
git commit -m "feat: add read-only CatiGoal feed client"
```

---

## Task 3: Country resolver (affiliation → ISO-2)

**Files:**
- Create: `soccer/catigoal/country.py`
- Test: `soccer/tests/test_catigoal_country.py`

- [ ] **Step 1: Write the failing test**

Create `soccer/tests/test_catigoal_country.py`:
```python
"""Affiliation -> ISO-2 resolution. Real strings from the three tournaments."""
import pytest

from soccer.catigoal.country import resolve_country


@pytest.mark.parametrize("affiliation, expected", [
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
    ("Brasil", "BR"),       # Portuguese spelling via alias map
    # Unresolvable -> None (no country present)
    ("", None),
    ("INTERNATIONAL", None),
    ("SSL University", None),
])
def test_resolve_country(affiliation, expected):
    assert resolve_country(affiliation) == expected


def test_no_real_team_misclassified_across_all_fixtures():
    """Regression guard: over every distinct affiliation in the fixtures,
    resolution is never WRONG (it may be None, never a wrong country)."""
    from soccer.tests.catigoal_fixtures import SLUGS, load_payload
    # A handful of affiliations whose correct code we pin; everything else
    # must resolve to a valid 2-letter code or None.
    pinned = {"Republic of Korea": "KR", "Brasil": "BR",
              "United arab emirates": "AE"}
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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest soccer/tests/test_catigoal_country.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'soccer.catigoal.country'`

- [ ] **Step 3: Write minimal implementation**

Create `soccer/catigoal/country.py`:
```python
"""Resolve a free-text CatiGoal ``affiliation`` to an ISO-3166 alpha-2 code.

Strategy (validated empirically, 0 misclassifications over the three real
tournaments): try each ``-``-separated segment as an exact country name
(via django_countries' names + an RCJ alias map), then fall back to a
longest-match substring scan over the whole string. No pycountry dependency
(its fuzzy search returns KP for "Republic of Korea"; the alias map blocks
that). Returns None when no country is present (empty / composite-team /
non-country strings) — the caller applies a host default + review flag.
"""
import functools
import re

from django_countries import Countries

# Lowercased name -> ISO-2. Verified against the django_countries code set.
ALIAS = {
    "republic of korea": "KR", "korea": "KR", "south korea": "KR",
    "chinese taipei": "TW", "taiwan": "TW",
    "iran": "IR", "russia": "RU",
    "uk": "GB", "united kingdom": "GB",
    "usa": "US", "united states": "US", "united states of america": "US",
    "uae": "AE", "united arab emirates": "AE",
    "brasil": "BR",
    "macau": "MO", "macao": "MO", "hong kong": "HK",
    "vietnam": "VN", "czech republic": "CZ", "czechia": "CZ",
}

_SEP = re.compile(r"\s*-\s*")


@functools.lru_cache(maxsize=1)
def _name_map():
    """Casefolded country name -> ISO-2, from django_countries + the aliases."""
    m = {str(name).casefold(): code for code, name in Countries()}
    m.update(ALIAS)  # aliases win where they overlap
    return m


@functools.lru_cache(maxsize=1)
def _scan_pairs():
    """(name, code) pairs, longest name first, for substring scanning.
    Names shorter than 4 chars are excluded so 'uk'/'usa'/'uae' only match as
    whole segments, never as substrings inside an unrelated word."""
    return sorted(((n, c) for n, c in _name_map().items() if len(n) >= 4),
                  key=lambda kv: -len(kv[0]))


def resolve_country(affiliation):
    if not affiliation or not affiliation.strip():
        return None
    names = _name_map()
    for seg in _SEP.split(affiliation):
        code = names.get(seg.strip().casefold())
        if code:
            return code
    hay = re.sub(r"\s+", " ", affiliation).casefold()
    for name, code in _scan_pairs():
        if name in hay:
            return code
    return None
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest soccer/tests/test_catigoal_country.py -v`
Expected: PASS (15 parametrized + 1 regression test)

- [ ] **Step 5: Commit**

```bash
git add soccer/catigoal/country.py soccer/tests/test_catigoal_country.py
git commit -m "feat: add affiliation->ISO-2 country resolver with RCJ alias map"
```

---

## Task 4: Stage classifier

**Files:**
- Create: `soccer/catigoal/stages.py`
- Test: `soccer/tests/test_catigoal_stages.py`

- [ ] **Step 1: Write the failing test**

Create `soccer/tests/test_catigoal_stages.py`:
```python
from soccer.catigoal.stages import (
    ROUND_ROBIN, SINGLE_ELIM, SKIP, SWISS, UNKNOWN,
    classify_stage, finals_leg, group_name_to_int,
)


def test_classify_stage():
    assert classify_stage("SwissR3") == (SWISS, 3)
    assert classify_stage("Swiss R7") == (SWISS, 7)
    assert classify_stage("2vs2LW Groupphase 5") == (ROUND_ROBIN, 5)
    assert classify_stage("Round Robin") == (ROUND_ROBIN, None)
    assert classify_stage("Group Phase") == (ROUND_ROBIN, None)
    assert classify_stage("RR") == (ROUND_ROBIN, None)
    assert classify_stage("Stage 1") == (ROUND_ROBIN, None)
    assert classify_stage("Semifinals") == (SINGLE_ELIM, None)
    assert classify_stage("Finals") == (SINGLE_ELIM, None)
    assert classify_stage("Final") == (SINGLE_ELIM, None)
    assert classify_stage("Interview 3") == (SKIP, None)
    assert classify_stage("Friendly Match") == (SKIP, None)
    assert classify_stage("Mystery Bracket") == (UNKNOWN, None)


def test_group_name_to_int():
    assert group_name_to_int("Group 2") == 2
    assert group_name_to_int(" 1. Set") is None   # finals leg, not a group
    assert group_name_to_int(None) is None


def test_finals_leg():
    assert finals_leg(" 1. Set") == 1
    assert finals_leg(" 2. Set") == 2
    assert finals_leg("Group 1") is None
    assert finals_leg(None) is None
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest soccer/tests/test_catigoal_stages.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'soccer.catigoal.stages'`

- [ ] **Step 3: Write minimal implementation**

Create `soccer/catigoal/stages.py`:
```python
"""Classify a CatiGoal ``league_stage`` name into a target Stage type.

Returns (stage_type, round_index). round_index is set for Swiss rounds
("SwissR3" -> 3) and for numbered group phases ("Groupphase 5" -> 5, which
the planner collapses into ONE round_robin stage played as rounds). Plain
round-robin / single-elim names return round_index=None.
"""
import re

ROUND_ROBIN = "round_robin"
SWISS = "swiss"
SINGLE_ELIM = "single_elim"
SKIP = "skip"          # non-competitive (Interview / Friendly)
UNKNOWN = "unknown"    # no rule matched; surfaced as a warning

_SWISS_RE = re.compile(r"^\s*Swiss\s*R?(\d+)\s*$", re.I)
_GP_NUM_RE = re.compile(r"group\s*phase\s*(\d+)\s*$", re.I)


def classify_stage(name):
    low = name.strip().lower()
    if low.startswith("interview") or "friendly" in low:
        return SKIP, None
    m = _SWISS_RE.match(name)
    if m:
        return SWISS, int(m.group(1))
    m = _GP_NUM_RE.search(name)
    if m:
        return ROUND_ROBIN, int(m.group(1))
    if "final" in low or "semi" in low:
        return SINGLE_ELIM, None
    if "group" in low or "round robin" in low or low == "rr" or low.startswith("stage"):
        return ROUND_ROBIN, None
    return UNKNOWN, None


def group_name_to_int(group_name):
    """'Group 2' -> 2; ' 1. Set' (finals leg) -> None; None -> None."""
    if not group_name:
        return None
    m = re.match(r"group\s*(\d+)$", group_name.strip(), re.I)
    return int(m.group(1)) if m else None


def finals_leg(group_name):
    """' 1. Set' -> 1 (finals leg index); else None."""
    if not group_name:
        return None
    m = re.match(r"(\d+)\.\s*set$", group_name.strip(), re.I)
    return int(m.group(1)) if m else None
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest soccer/tests/test_catigoal_stages.py -v`
Expected: PASS (3 tests)

- [ ] **Step 5: Commit**

```bash
git add soccer/catigoal/stages.py soccer/tests/test_catigoal_stages.py
git commit -m "feat: add CatiGoal stage-name classifier"
```

---

## Task 5: Feed DTOs (parse RawFeed → typed objects)

**Files:**
- Create: `soccer/catigoal/dto.py`
- Test: `soccer/tests/test_catigoal_dto.py`

- [ ] **Step 1: Write the failing test**

Create `soccer/tests/test_catigoal_dto.py`:
```python
from soccer.catigoal.dto import parse_feed
from soccer.catigoal.client import RawFeed
from soccer.tests.catigoal_fixtures import load_payload


def _raw(slug):
    return RawFeed(slug=slug, base_url="https://catigoal.com",
                   matches_payload=load_payload(slug, "matches"),
                   leagues_payload=load_payload(slug, "leagues"))


def test_parse_feed_tournament_meta():
    feed = parse_feed(_raw("RCJI25"))
    assert feed.meta.slug == "RCJI25"
    assert feed.meta.name == "Salvador 2025"
    assert feed.meta.timezone == "Etc/GMT+3"


def test_parse_feed_absent_timezone_is_none():
    feed = parse_feed(_raw("RCJE2025"))
    assert feed.meta.timezone is None  # RCJE2025 omits the key entirely


def test_parse_feed_leagues_and_teams():
    feed = parse_feed(_raw("RCJI25"))
    abbrevs = {lg.abbrev for lg in feed.leagues}
    assert "OPEN" in abbrevs
    # teams deduped by catigoal id
    assert len(feed.teams) == 104
    sample = feed.teams[2163]
    assert sample.name == "LNX Robots"
    assert "Slovakia" in sample.affiliation


def test_parse_feed_match_fields_and_bye():
    feed = parse_feed(_raw("RCJI25"))
    by_number = {m.number: m for m in feed.matches}
    bye = by_number[68]
    assert bye.team1_id == 2157
    assert bye.team2_id is None
    first = by_number[1]
    assert first.league_name == "Open"
    assert first.league_stage == "SwissR1"
    assert first.team1_id and first.team2_id
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest soccer/tests/test_catigoal_dto.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'soccer.catigoal.dto'`

- [ ] **Step 3: Write minimal implementation**

Create `soccer/catigoal/dto.py`:
```python
"""Typed parse of a RawFeed so the rest of the importer never touches the
CatiGoal wire format."""
from dataclasses import dataclass, field
from typing import Optional


@dataclass(frozen=True)
class TournamentMeta:
    slug: str
    name: str
    abbrev: str
    timezone: Optional[str]      # None when the feed omits it (host supplies)
    header_type: str
    source_url: str


@dataclass(frozen=True)
class LeagueDTO:
    abbrev: str
    name: str
    stage_names: tuple           # ordered league_stage names from the feed


@dataclass(frozen=True)
class TeamDTO:
    catigoal_id: int
    name: str
    affiliation: str
    league_name: str


@dataclass(frozen=True)
class MatchDTO:
    number: int
    league_name: str
    league_stage: str
    group_name: Optional[str]
    start: Optional[str]
    duration: Optional[str]
    pitch: Optional[str]
    goals1: Optional[int]
    goals2: Optional[int]
    points1: Optional[int]
    points2: Optional[int]
    team1_id: Optional[int]
    team2_id: Optional[int]
    referees: tuple              # tuple of (first_name, last_name)
    last_published: str


@dataclass(frozen=True)
class FeedDTO:
    meta: TournamentMeta
    leagues: list
    matches: list
    teams: dict                  # catigoal_id -> TeamDTO


def parse_feed(raw):
    mp = raw.matches_payload
    meta = TournamentMeta(
        slug=raw.slug,
        name=mp.get("tournament_name", raw.slug),
        abbrev=mp.get("tournament_abbrev", raw.slug),
        timezone=mp.get("tournament_publishing_timezone"),  # absent -> None
        header_type=mp.get("tournament_header_type", ""),
        source_url=f"{raw.base_url}/rest/v1/{raw.slug}/",
    )

    leagues = [
        LeagueDTO(abbrev=lg["abbrev"], name=lg["name"],
                  stage_names=tuple(s["name"] for s in lg.get("league_stages", [])))
        for lg in raw.leagues_payload.get("leagues", [])
    ]

    teams = {}
    matches = []
    for m in mp.get("matches", []):
        for k in ("team1", "team2"):
            t = m.get(k)
            if t and t["id"] not in teams:
                teams[t["id"]] = TeamDTO(
                    catigoal_id=t["id"], name=t["name"],
                    affiliation=t.get("affiliation") or "",
                    league_name=m["league"])
        matches.append(MatchDTO(
            number=m["number"], league_name=m["league"],
            league_stage=m["league_stage"], group_name=m.get("group_name"),
            start=m.get("start"), duration=m.get("duration"),
            pitch=m.get("pitch"),
            goals1=m.get("goals1"), goals2=m.get("goals2"),
            points1=m.get("points1"), points2=m.get("points2"),
            team1_id=(m["team1"] or {}).get("id") if m.get("team1") else None,
            team2_id=(m["team2"] or {}).get("id") if m.get("team2") else None,
            referees=tuple((r["first_name"], r["last_name"])
                           for r in m.get("referees", [])),
            last_published=m["last_published"]))

    return FeedDTO(meta=meta, leagues=leagues, matches=matches, teams=teams)
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest soccer/tests/test_catigoal_dto.py -v`
Expected: PASS (4 tests)

- [ ] **Step 5: Commit**

```bash
git add soccer/catigoal/dto.py soccer/tests/test_catigoal_dto.py
git commit -m "feat: parse CatiGoal feed into typed DTOs"
```

---

## Task 6: Plan datatypes

**Files:**
- Create: `soccer/catigoal/plan.py`
- Test: `soccer/tests/test_catigoal_plan.py`

- [ ] **Step 1: Write the failing test**

Create `soccer/tests/test_catigoal_plan.py`:
```python
from soccer.catigoal.plan import Action, Plan, PlannedMatch, PlannedStage


def test_action_values():
    assert Action.CREATE.value == "create"
    assert Action.UPDATE.value == "update"
    assert Action.SKIP.value == "skip"


def test_plan_summary_counts_by_type_and_action():
    plan = Plan()
    plan.stages.append(PlannedStage(action=Action.CREATE, league_abbrev="OPEN",
                                    name="Swiss", stage_type="swiss", order=1,
                                    swiss_rounds=7, stage_round_indexes=[1, 2, 3]))
    plan.matches.append(PlannedMatch(action=Action.CREATE, league_abbrev="OPEN",
                                     stage_key=("OPEN", "Swiss"), sequence=1,
                                     home_team_cid=1, away_team_cid=2, is_bye=False,
                                     status="scheduled", last_published="t"))
    plan.matches.append(PlannedMatch(action=Action.SKIP, league_abbrev="OPEN",
                                     stage_key=("OPEN", "Swiss"), sequence=1,
                                     home_team_cid=1, away_team_cid=2, is_bye=False,
                                     status="scheduled", last_published="t"))
    s = plan.summary()
    assert s["stages"]["create"] == 1
    assert s["matches"]["create"] == 1
    assert s["matches"]["skip"] == 1
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest soccer/tests/test_catigoal_plan.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'soccer.catigoal.plan'`

- [ ] **Step 3: Write minimal implementation**

Create `soccer/catigoal/plan.py`:
```python
"""Dataclasses describing the intended import graph, classified per row."""
from collections import Counter
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional


class Action(str, Enum):
    CREATE = "create"
    UPDATE = "update"
    SKIP = "skip"


@dataclass
class PlannedTournament:
    action: Action
    name: str
    slug: str
    timezone: str
    header_type: str
    source_url: str


@dataclass
class PlannedLeague:
    action: Action
    abbrev: str
    name: str
    order: int


@dataclass
class PlannedStage:
    action: Action
    league_abbrev: str
    name: str
    stage_type: str
    order: int
    swiss_rounds: Optional[int] = None
    rr_legs: Optional[int] = None
    se_bracket_size: Optional[int] = None
    n_groups: int = 1
    stage_round_indexes: list = field(default_factory=list)
    source_stages: list = field(default_factory=list)

    @property
    def key(self):
        return (self.league_abbrev, self.name)


@dataclass
class PlannedTeam:
    action: Action
    catigoal_id: int
    name: str
    league_abbrev: str
    country: str
    country_flagged: bool
    affiliation_raw: str


@dataclass
class PlannedVenue:
    action: Action
    name: str
    short_name: str


@dataclass
class PlannedStageEntry:
    stage_key: tuple
    catigoal_team_id: int


@dataclass
class PlannedMatch:
    action: Action
    league_abbrev: str
    stage_key: tuple
    sequence: int
    home_team_cid: Optional[int]
    away_team_cid: Optional[int]
    is_bye: bool
    status: str
    last_published: str
    home_goals: Optional[int] = None
    away_goals: Optional[int] = None
    home_points: Optional[int] = None
    away_points: Optional[int] = None
    scheduled_start: Optional[str] = None
    duration: Optional[str] = None
    venue_name: Optional[str] = None
    stage_round_index: Optional[int] = None
    group: Optional[int] = None
    code: str = ""
    already_scored: bool = False


@dataclass
class PlannedReferee:
    action: Action
    first_name: str
    last_name: str


@dataclass
class ImportWarning:
    kind: str
    message: str


@dataclass
class Plan:
    tournament: Optional[PlannedTournament] = None
    leagues: list = field(default_factory=list)
    stages: list = field(default_factory=list)
    teams: list = field(default_factory=list)
    venues: list = field(default_factory=list)
    stage_entries: list = field(default_factory=list)
    matches: list = field(default_factory=list)
    referees: list = field(default_factory=list)
    warnings: list = field(default_factory=list)

    def summary(self):
        out = {}
        for attr in ("leagues", "stages", "teams", "venues", "matches", "referees"):
            c = Counter(row.action.value for row in getattr(self, attr))
            out[attr] = {"create": c["create"], "update": c["update"], "skip": c["skip"]}
        out["stage_entries"] = len(self.stage_entries)
        out["warnings"] = len(self.warnings)
        return out
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest soccer/tests/test_catigoal_plan.py -v`
Expected: PASS (2 tests)

- [ ] **Step 5: Commit**

```bash
git add soccer/catigoal/plan.py soccer/tests/test_catigoal_plan.py
git commit -m "feat: add CatiGoal import Plan datatypes"
```

---

## Task 7: ImportParams + ExistingSnapshot

**Files:**
- Create: `soccer/catigoal/params.py`
- Test: `soccer/tests/test_catigoal_params.py`

- [ ] **Step 1: Write the failing test**

Create `soccer/tests/test_catigoal_params.py`:
```python
import datetime

from soccer.catigoal.params import ExistingSnapshot, ImportParams


def test_import_params_defaults():
    p = ImportParams(region_slug="europe")
    assert p.points_win == 3 and p.points_draw == 1 and p.points_loss == 0
    assert p.is_public is False
    assert p.replace_imported is False
    assert p.timezone is None and p.default_country == ""


def test_empty_snapshot_lookups_return_none():
    snap = ExistingSnapshot.empty()
    assert snap.tournament is None
    assert snap.team_pk_by_cid == {}
    assert snap.match_lastpub_by_seq == {}
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest soccer/tests/test_catigoal_params.py -v`
Expected: FAIL — `ModuleNotFoundError`

- [ ] **Step 3: Write minimal implementation**

Create `soccer/catigoal/params.py`:
```python
"""Host-supplied parameters (absent from the feed) and a read-only snapshot
of existing rows used for create/update/skip classification."""
import datetime
from dataclasses import dataclass, field
from typing import Optional


@dataclass
class ImportParams:
    region_slug: str                       # required: feed has no region
    timezone: Optional[str] = None         # override; required if feed omits it
    start_date: Optional[datetime.date] = None   # default: min match start date
    end_date: Optional[datetime.date] = None     # default: max match start date
    default_country: str = ""              # ISO-2 for unresolved affiliations
    points_win: int = 3
    points_draw: int = 1
    points_loss: int = 0
    is_public: bool = False
    replace_imported: bool = False


@dataclass
class ExistingSnapshot:
    """Read-only maps of already-present rows for the tournament slug."""
    tournament: object = None              # core.Tournament or None
    league_pk_by_abbrev: dict = field(default_factory=dict)
    stage_pk_by_key: dict = field(default_factory=dict)   # (abbrev, name) -> pk
    team_pk_by_cid: dict = field(default_factory=dict)    # catigoal id -> pk
    venue_pk_by_name: dict = field(default_factory=dict)
    match_lastpub_by_seq: dict = field(default_factory=dict)  # (stage_pk, seq) -> last_published
    has_non_catigoal_matches: bool = False

    @classmethod
    def empty(cls):
        return cls()
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest soccer/tests/test_catigoal_params.py -v`
Expected: PASS (2 tests)

- [ ] **Step 5: Commit**

```bash
git add soccer/catigoal/params.py soccer/tests/test_catigoal_params.py
git commit -m "feat: add CatiGoal ImportParams and ExistingSnapshot types"
```

---

## Task 8: Planner — stage collapsing

**Files:**
- Create: `soccer/catigoal/planner.py`
- Test: `soccer/tests/test_catigoal_planner_stages.py`

- [ ] **Step 1: Write the failing test**

Create `soccer/tests/test_catigoal_planner_stages.py`:
```python
from soccer.catigoal.dto import parse_feed
from soccer.catigoal.client import RawFeed
from soccer.catigoal.planner import plan_stages
from soccer.tests.catigoal_fixtures import load_payload


def _feed(slug):
    return parse_feed(RawFeed(slug=slug, base_url="https://catigoal.com",
                              matches_payload=load_payload(slug, "matches"),
                              leagues_payload=load_payload(slug, "leagues")))


def test_swiss_rounds_collapse_to_one_stage_rcji25():
    feed = _feed("RCJI25")
    stages = plan_stages(feed)
    open_swiss = [s for s in stages if s.league_abbrev == "OPEN"
                  and s.stage_type == "swiss"]
    assert len(open_swiss) == 1
    s = open_swiss[0]
    assert s.swiss_rounds == 7
    assert s.stage_round_indexes == [1, 2, 3, 4, 5, 6, 7]
    assert "SwissR1" in s.source_stages and "SwissR7" in s.source_stages


def test_numbered_groupphases_collapse_to_one_rr_rcje2025():
    feed = _feed("RCJE2025")
    stages = plan_stages(feed)
    # "2vs2LW" league has Groupphase 1..6 -> ONE round_robin played as 6 rounds
    lw = [s for s in stages if s.stage_type == "round_robin"
          and len(s.stage_round_indexes) == 6]
    assert lw, "expected one RR stage collapsed from 6 numbered groupphases"


def test_semis_and_finals_are_separate_single_elim_rcje26():
    feed = _feed("RCJE26")
    stages = plan_stages(feed)
    # Every league should have Round-Robin(order1) < Semifinals(2) < Finals(3)
    by_league = {}
    for s in stages:
        by_league.setdefault(s.league_abbrev, []).append(s)
    for lg, sts in by_league.items():
        ordered = sorted(sts, key=lambda x: x.order)
        types = [x.stage_type for x in ordered]
        assert types == ["round_robin", "single_elim", "single_elim"], (lg, types)
        # orders are gap-free 1..k
        assert [x.order for x in ordered] == list(range(1, len(ordered) + 1))


def test_interview_and_friendly_are_skipped():
    feed = _feed("RCJI25")
    stages = plan_stages(feed)
    assert all(s.stage_type != "skip" for s in stages)  # skip stages omitted
    names = {s.name for s in stages}
    assert not any("Interview" in n or "Friendly" in n for n in names)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest soccer/tests/test_catigoal_planner_stages.py -v`
Expected: FAIL — `ImportError: cannot import name 'plan_stages'`

- [ ] **Step 3: Write minimal implementation**

Create `soccer/catigoal/planner.py` with the stage planner (more functions added in later tasks):
```python
"""Pure planner: turn a FeedDTO + ImportParams + ExistingSnapshot into a Plan.

This file is built up across several tasks:
  - plan_stages()  : collapse the leagues-endpoint stage list into Stages
  - (Task 9) team/country planning
  - (Task 10) match mapping
  - (Task 11) build_plan() orchestration + create/update/skip + warnings
"""
from collections import defaultdict

from .stages import (
    ROUND_ROBIN, SINGLE_ELIM, SKIP, SWISS, UNKNOWN, classify_stage,
)
from .plan import Action, PlannedStage


def _matches_by_pair(feed):
    by_pair = defaultdict(list)
    for m in feed.matches:
        by_pair[(m.league_name, m.league_stage)].append(m)
    return by_pair


def plan_stages(feed):
    """Return a list[PlannedStage] (skip/unknown stages omitted), with
    gap-free order per league. Collapses Swiss runs and numbered-groupphase
    runs. UNKNOWN stages are dropped here; build_plan() re-derives them as
    warnings (Task 11)."""
    by_pair = _matches_by_pair(feed)
    league_name_to_abbrev = {lg.name: lg.abbrev for lg in feed.leagues}
    out = []

    for lg in feed.leagues:
        names = list(lg.stage_names)
        runs = []                       # each: {kind, members:[(pos, raw, round_idx)]}
        swiss_run = gp_run = None
        for pos, raw in enumerate(names):
            kind, rnd = classify_stage(raw)
            if kind == SWISS:
                if swiss_run is None:
                    swiss_run = {"kind": SWISS, "members": []}
                    runs.append(swiss_run)
                swiss_run["members"].append((pos, raw, rnd))
                continue
            swiss_run = None
            if kind == ROUND_ROBIN and rnd is not None:   # numbered groupphase
                if gp_run is None:
                    gp_run = {"kind": "RR_ROUNDS", "members": []}
                    runs.append(gp_run)
                gp_run["members"].append((pos, raw, rnd))
                continue
            gp_run = None
            runs.append({"kind": kind, "members": [(pos, raw, rnd)]})

        plan = []
        for run in runs:
            kind = run["kind"]
            first_pos = run["members"][0][0]
            raws = [mem[1] for mem in run["members"]]

            if kind == SWISS:
                rounds = sorted(r for _, _, r in run["members"])
                n = sum(len(by_pair.get((lg.name, raw), [])) for raw in raws)
                plan.append(PlannedStage(
                    action=Action.CREATE, league_abbrev=lg.abbrev, name="Swiss",
                    stage_type=SWISS, order=first_pos, swiss_rounds=max(rounds),
                    stage_round_indexes=rounds, source_stages=raws))
            elif kind == "RR_ROUNDS":
                rounds = sorted(r for _, _, r in run["members"])
                plan.append(PlannedStage(
                    action=Action.CREATE, league_abbrev=lg.abbrev,
                    name="Group Phase", stage_type=ROUND_ROBIN, order=first_pos,
                    rr_legs=1, n_groups=1, stage_round_indexes=rounds,
                    source_stages=raws))
            elif kind in (ROUND_ROBIN, SINGLE_ELIM):
                raw = raws[0]
                ms = by_pair.get((lg.name, raw), [])
                ps = PlannedStage(
                    action=Action.CREATE, league_abbrev=lg.abbrev, name=raw,
                    stage_type=kind, order=first_pos, source_stages=[raw])
                if kind == ROUND_ROBIN:
                    ps.rr_legs = 1
                    groups = {gi for gi in (_group_int(m.group_name) for m in ms)
                              if gi is not None}
                    ps.n_groups = len(groups) or 1
                else:
                    ps.se_bracket_size = 2
                plan.append(ps)
            # SKIP / UNKNOWN: omitted from the stage list

        plan.sort(key=lambda s: s.order)
        for i, s in enumerate(plan, 1):
            s.order = i
        out.extend(plan)
    return out


def _group_int(group_name):
    from .stages import group_name_to_int
    return group_name_to_int(group_name)
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest soccer/tests/test_catigoal_planner_stages.py -v`
Expected: PASS (4 tests)

- [ ] **Step 5: Commit**

```bash
git add soccer/catigoal/planner.py soccer/tests/test_catigoal_planner_stages.py
git commit -m "feat: plan CatiGoal stages with swiss/groupphase collapsing"
```

---

## Task 9: Planner — teams + country

**Files:**
- Modify: `soccer/catigoal/planner.py`
- Test: `soccer/tests/test_catigoal_planner_teams.py`

- [ ] **Step 1: Write the failing test**

Create `soccer/tests/test_catigoal_planner_teams.py`:
```python
from soccer.catigoal.dto import parse_feed
from soccer.catigoal.client import RawFeed
from soccer.catigoal.planner import plan_teams
from soccer.catigoal.params import ImportParams
from soccer.tests.catigoal_fixtures import load_payload


def _feed(slug):
    return parse_feed(RawFeed(slug=slug, base_url="https://catigoal.com",
                              matches_payload=load_payload(slug, "matches"),
                              leagues_payload=load_payload(slug, "leagues")))


def test_plan_teams_resolves_country_and_flags_unresolved():
    feed = _feed("RCJI25")
    params = ImportParams(region_slug="x", default_country="BR")
    teams = plan_teams(feed, params)
    by_cid = {t.catigoal_id: t for t in teams}
    assert by_cid[2163].country == "SK"          # LNX Robots - Slovakia
    assert by_cid[2163].country_flagged is False
    # A SuperTeam composite has empty affiliation -> flagged + default country
    composite = [t for t in teams if t.country_flagged]
    assert composite, "expected some flagged (unresolvable) teams"
    assert all(t.country == "BR" for t in composite)  # host default applied
    assert all(t.affiliation_raw is not None for t in teams)


def test_plan_teams_league_abbrev_mapped():
    feed = _feed("RCJE2025")
    teams = plan_teams(feed, ImportParams(region_slug="x"))
    assert all(t.league_abbrev for t in teams)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest soccer/tests/test_catigoal_planner_teams.py -v`
Expected: FAIL — `ImportError: cannot import name 'plan_teams'`

- [ ] **Step 3: Add `plan_teams` to `soccer/catigoal/planner.py`**

Append to `soccer/catigoal/planner.py`:
```python
from .country import resolve_country
from .plan import PlannedTeam


def plan_teams(feed, params):
    """One PlannedTeam per distinct catigoal team id. Resolves country;
    unresolved -> host default + country_flagged=True."""
    league_abbrev = {lg.name: lg.abbrev for lg in feed.leagues}
    out = []
    for cid, t in sorted(feed.teams.items()):
        code = resolve_country(t.affiliation)
        flagged = code is None
        out.append(PlannedTeam(
            action=Action.CREATE, catigoal_id=cid, name=t.name,
            league_abbrev=league_abbrev.get(t.league_name, t.league_name),
            country=code or params.default_country,
            country_flagged=flagged, affiliation_raw=t.affiliation))
    return out
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest soccer/tests/test_catigoal_planner_teams.py -v`
Expected: PASS (2 tests)

- [ ] **Step 5: Commit**

```bash
git add soccer/catigoal/planner.py soccer/tests/test_catigoal_planner_teams.py
git commit -m "feat: plan CatiGoal teams with country resolution + flagging"
```

---

## Task 10: Planner — match mapping (scheduled fixtures)

**Files:**
- Modify: `soccer/catigoal/planner.py`
- Test: `soccer/tests/test_catigoal_planner_matches.py`

- [ ] **Step 1: Write the failing test**

Create `soccer/tests/test_catigoal_planner_matches.py`:
```python
from soccer.catigoal.dto import parse_feed
from soccer.catigoal.client import RawFeed
from soccer.catigoal.planner import plan_stages, plan_matches
from soccer.catigoal.params import ImportParams
from soccer.tests.catigoal_fixtures import load_payload


def _feed(slug):
    return parse_feed(RawFeed(slug=slug, base_url="https://catigoal.com",
                              matches_payload=load_payload(slug, "matches"),
                              leagues_payload=load_payload(slug, "leagues")))


def test_two_team_match_is_scheduled_with_no_result():
    feed = _feed("RCJI25")
    stages = plan_stages(feed)
    matches, dropped, warnings = plan_matches(feed, stages, ImportParams(region_slug="x"))
    by_seq = {(m.league_abbrev, m.sequence): m for m in matches}
    m1 = by_seq[("OPEN", 1)]
    assert m1.status == "scheduled"
    assert m1.home_goals is None and m1.away_goals is None
    assert m1.home_team_cid and m1.away_team_cid
    assert m1.stage_round_index == 1            # SwissR1 -> round 1


def test_bye_is_completed_canonical():
    feed = _feed("RCJI25")
    stages = plan_stages(feed)
    matches, dropped, warnings = plan_matches(feed, stages, ImportParams(region_slug="x", points_win=3))
    byes = [m for m in matches if m.is_bye]
    assert byes
    b = byes[0]
    assert b.status == "completed"
    assert b.home_team_cid is not None and b.away_team_cid is None
    assert b.home_goals == 10 and b.away_goals == 0
    assert b.home_points == 3 and b.away_points == 0


def test_both_null_placeholder_is_dropped():
    feed = _feed("RCJI25")
    stages = plan_stages(feed)
    matches, dropped, warnings = plan_matches(feed, stages, ImportParams(region_slug="x"))
    # RCJI25 has 3 both-null placeholder rows (#154/#166/#178)
    assert 154 in dropped and 166 in dropped and 178 in dropped
    assert all(not (m.home_team_cid is None and m.away_team_cid is None) for m in matches)


def test_noncompetitive_stage_matches_excluded():
    feed = _feed("RCJI25")
    stages = plan_stages(feed)
    matches, dropped, warnings = plan_matches(feed, stages, ImportParams(region_slug="x"))
    # Interview / Friendly stages aren't in `stages`, so their matches are excluded
    assert all(m.stage_key in {s.key for s in stages} for m in matches)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest soccer/tests/test_catigoal_planner_matches.py -v`
Expected: FAIL — `ImportError: cannot import name 'plan_matches'`

- [ ] **Step 3: Add `plan_matches` to `soccer/catigoal/planner.py`**

Append to `soccer/catigoal/planner.py`:
```python
from .plan import PlannedMatch
from .stages import finals_leg


def _stage_index(stages):
    """Map each source league_stage (league_name, raw) -> (PlannedStage, round_idx).
    Needs league_name; we re-key via abbrev->name from source_stages."""
    idx = {}
    for s in stages:
        for pos, raw in enumerate(s.source_stages, start=1):
            # round index: swiss/numbered-RR use the i-th listed round in order
            rnd = s.stage_round_indexes[pos - 1] if s.stage_round_indexes else None
            idx[(s.league_abbrev, raw)] = (s, rnd)
    return idx


def plan_matches(feed, stages, params):
    """Map feed matches to PlannedMatch (scheduled fixtures). Returns
    (matches, dropped_numbers, warnings). Matches in skip/unknown stages and
    both-null placeholders are excluded."""
    abbrev_of = {lg.name: lg.abbrev for lg in feed.leagues}
    idx = _stage_index(stages)
    matches, dropped, warnings = [], [], []

    for m in feed.matches:
        abbrev = abbrev_of.get(m.league_name, m.league_name)
        entry = idx.get((abbrev, m.league_stage))
        if entry is None:
            continue                       # skip/unknown/non-competitive stage
        stage, rnd = entry

        if m.team1_id is None and m.team2_id is None:
            dropped.append(m.number)       # empty bracket placeholder
            continue

        base = dict(action=Action.CREATE, league_abbrev=abbrev, stage_key=stage.key,
                    sequence=m.number, scheduled_start=m.start, duration=m.duration,
                    venue_name=m.pitch, last_published=m.last_published,
                    stage_round_index=rnd if stage.stage_type == SWISS else None,
                    group=_group_int(m.group_name))

        if m.team2_id is None:             # bye (team1 set, team2 null)
            matches.append(PlannedMatch(
                home_team_cid=m.team1_id, away_team_cid=None, is_bye=True,
                status="completed", home_goals=10, away_goals=0,
                home_points=params.points_win, away_points=0, **base))
            continue

        already = m.goals1 is not None and m.goals2 is not None
        matches.append(PlannedMatch(
            home_team_cid=m.team1_id, away_team_cid=m.team2_id, is_bye=False,
            status="scheduled", already_scored=already, **base))
        if already:
            warnings.append(("already_scored",
                             f"Match {m.number} already has a score on CatiGoal; "
                             f"imported as scheduled (this app owns the result)."))
    return matches, dropped, warnings
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest soccer/tests/test_catigoal_planner_matches.py -v`
Expected: PASS (4 tests)

- [ ] **Step 5: Commit**

```bash
git add soccer/catigoal/planner.py soccer/tests/test_catigoal_planner_matches.py
git commit -m "feat: map CatiGoal matches to scheduled-fixture PlannedMatch rows"
```

---

## Task 11: Planner — `build_plan` orchestration + create/update/skip + warnings

**Files:**
- Modify: `soccer/catigoal/planner.py`
- Test: `soccer/tests/test_catigoal_build_plan.py`

- [ ] **Step 1: Write the failing test**

Create `soccer/tests/test_catigoal_build_plan.py`:
```python
import datetime

from soccer.catigoal.dto import parse_feed
from soccer.catigoal.client import RawFeed
from soccer.catigoal.planner import build_plan
from soccer.catigoal.params import ExistingSnapshot, ImportParams
from soccer.catigoal.plan import Action
from soccer.tests.catigoal_fixtures import load_payload


def _feed(slug):
    return parse_feed(RawFeed(slug=slug, base_url="https://catigoal.com",
                              matches_payload=load_payload(slug, "matches"),
                              leagues_payload=load_payload(slug, "leagues")))


def test_build_plan_full_graph_rcje26():
    feed = _feed("RCJE26")
    plan = build_plan(feed, ImportParams(region_slug="x"), ExistingSnapshot.empty())
    s = plan.summary()
    assert plan.tournament.action == Action.CREATE
    assert s["leagues"]["create"] == 4
    assert s["stages"]["create"] == 12          # 4 leagues x (RR, Semis, Finals)
    assert s["teams"]["create"] == 37
    assert s["matches"]["create"] == 140
    # all matches scheduled or bye; none failed mapping
    assert len(plan.stage_entries) > 0


def test_build_plan_defaults_dates_from_match_starts():
    feed = _feed("RCJE26")
    plan = build_plan(feed, ImportParams(region_slug="x"), ExistingSnapshot.empty())
    assert isinstance(plan.tournament_start_date, datetime.date)
    assert plan.tournament_start_date <= plan.tournament_end_date


def test_build_plan_emits_country_flag_warnings():
    feed = _feed("RCJI25")
    plan = build_plan(feed, ImportParams(region_slug="x", default_country="BR"),
                      ExistingSnapshot.empty())
    kinds = {w.kind for w in plan.warnings}
    assert "country_unresolved" in kinds
    assert "placeholder_dropped" in kinds   # the 3 both-null rows


def test_build_plan_skips_unchanged_matches_on_reimport():
    feed = _feed("RCJE26")
    # Pretend every match already exists with the same last_published.
    snap = ExistingSnapshot.empty()
    # stage pks are unknown pre-commit; the planner keys re-import on
    # (slug, number) via match_lastpub_by_seq using sequence only.
    snap.match_lastpub_by_seq = {m["number"]: m["last_published"]
                                 for m in load_payload("RCJE26", "matches")}
    snap.tournament = object()              # non-None: tournament already exists
    plan = build_plan(feed, ImportParams(region_slug="x"), snap)
    assert plan.summary()["matches"]["create"] == 0
    assert plan.summary()["matches"]["skip"] == 140
```

> Note: the re-import test keys on the bare CatiGoal `number` (unique within a
> tournament), which is the natural match key stored in `external_ref`. Adjust
> `ExistingSnapshot.match_lastpub_by_seq` to be keyed by `number`.

- [ ] **Step 2: Update `match_lastpub_by_seq` semantics in `params.py`**

Edit `soccer/catigoal/params.py`: change the comment on `match_lastpub_by_seq` to:
```python
    match_lastpub_by_seq: dict = field(default_factory=dict)  # catigoal number -> last_published
```

- [ ] **Step 3: Run test to verify it fails**

Run: `uv run pytest soccer/tests/test_catigoal_build_plan.py -v`
Expected: FAIL — `ImportError: cannot import name 'build_plan'`

- [ ] **Step 4: Add `build_plan` + helpers to `soccer/catigoal/planner.py`**

Append to `soccer/catigoal/planner.py`:
```python
import datetime

from .plan import (
    ImportWarning, Plan, PlannedLeague, PlannedReferee, PlannedStageEntry,
    PlannedTournament, PlannedVenue,
)


def _date_range(feed):
    dates = []
    for m in feed.matches:
        if m.start:
            try:
                dates.append(datetime.date.fromisoformat(m.start[:10]))
            except ValueError:
                pass
    if not dates:
        today = datetime.date.today()
        return today, today
    return min(dates), max(dates)


def _short_name(pitch):
    return pitch[:20]


def build_plan(feed, params, snapshot):
    plan = Plan()

    # ---- tournament ----
    tz = params.timezone or feed.meta.timezone or "UTC"
    tour_action = Action.UPDATE if snapshot.tournament is not None else Action.CREATE
    plan.tournament = PlannedTournament(
        action=tour_action, name=feed.meta.name, slug=feed.meta.slug.lower(),
        timezone=tz, header_type=feed.meta.header_type,
        source_url=feed.meta.source_url)
    plan.tournament_start_date, plan.tournament_end_date = _date_range(feed)
    if params.start_date:
        plan.tournament_start_date = params.start_date
    if params.end_date:
        plan.tournament_end_date = params.end_date

    # ---- leagues ----
    for order, lg in enumerate(feed.leagues, start=1):
        action = (Action.SKIP if lg.abbrev in snapshot.league_pk_by_abbrev
                  else Action.CREATE)
        plan.leagues.append(PlannedLeague(action=action, abbrev=lg.abbrev,
                                          name=lg.name, order=order))

    # ---- stages ----
    plan.stages = plan_stages(feed)
    for s in plan.stages:
        if (s.league_abbrev, s.name) in snapshot.stage_pk_by_key:
            s.action = Action.SKIP

    # ---- teams ----
    plan.teams = plan_teams(feed, params)
    for t in plan.teams:
        if t.catigoal_id in snapshot.team_pk_by_cid:
            t.action = Action.SKIP
        if t.country_flagged:
            plan.warnings.append(ImportWarning(
                kind="country_unresolved",
                message=f"Team {t.name!r} ({t.affiliation_raw!r}) has no "
                        f"resolvable country; defaulted to "
                        f"{params.default_country or '(unset)'}."))

    # ---- venues ----
    pitches = sorted({m.pitch for m in feed.matches if m.pitch
                      and not m.pitch.lower().startswith("interview")})
    for p in pitches:
        action = (Action.SKIP if p in snapshot.venue_pk_by_name else Action.CREATE)
        plan.venues.append(PlannedVenue(action=action, name=p, short_name=_short_name(p)))

    # ---- matches ----
    matches, dropped, mwarnings = plan_matches(feed, plan.stages, params)
    for num in dropped:
        plan.warnings.append(ImportWarning(
            kind="placeholder_dropped",
            message=f"Match {num} has no teams assigned (empty bracket slot); dropped."))
    for kind, msg in mwarnings:
        plan.warnings.append(ImportWarning(kind=kind, message=msg))
    # classify create vs skip on re-import via catigoal number + last_published
    for m in matches:
        prev = snapshot.match_lastpub_by_seq.get(m.sequence)
        if prev is not None:
            m.action = Action.SKIP if prev == m.last_published else Action.UPDATE
    plan.matches = matches

    # ---- stage entries (distinct teams per stage from its matches) ----
    seen = set()
    for m in matches:
        for cid in (m.home_team_cid, m.away_team_cid):
            if cid is not None and (m.stage_key, cid) not in seen:
                seen.add((m.stage_key, cid))
                plan.stage_entries.append(
                    PlannedStageEntry(stage_key=m.stage_key, catigoal_team_id=cid))

    # ---- referees (distinct by name) ----
    refnames = set()
    for m in feed.matches:
        refnames.update(m.referees)
    for first, last in sorted(refnames):
        plan.referees.append(PlannedReferee(action=Action.CREATE,
                                            first_name=first, last_name=last))

    # ---- UNKNOWN-stage warnings ----
    abbrev_of = {lg.name: lg.abbrev for lg in feed.leagues}
    known_pairs = {(s.league_abbrev, raw) for s in plan.stages for raw in s.source_stages}
    for lg in feed.leagues:
        for raw in lg.stage_names:
            kind, _ = classify_stage(raw)
            if kind == UNKNOWN and (lg.abbrev, raw) not in known_pairs:
                plan.warnings.append(ImportWarning(
                    kind="unknown_stage",
                    message=f"League {lg.abbrev}: stage {raw!r} did not classify; "
                            f"its matches were NOT imported."))
    return plan
```

> The two extra `Plan` attributes used here (`tournament_start_date`,
> `tournament_end_date`) are set dynamically on the instance; add them as
> declared fields on `Plan` in `plan.py` for clarity:
> add `tournament_start_date: object = None` and
> `tournament_end_date: object = None` to the `Plan` dataclass.

- [ ] **Step 5: Add the two date fields to `Plan` in `plan.py`**

Edit the `Plan` dataclass in `soccer/catigoal/plan.py`, adding after `tournament`:
```python
    tournament_start_date: object = None
    tournament_end_date: object = None
```

- [ ] **Step 6: Run test to verify it passes**

Run: `uv run pytest soccer/tests/test_catigoal_build_plan.py -v`
Expected: PASS (4 tests)

- [ ] **Step 7: Run the whole planner test group**

Run: `uv run pytest soccer/tests/test_catigoal_planner_stages.py soccer/tests/test_catigoal_planner_teams.py soccer/tests/test_catigoal_planner_matches.py soccer/tests/test_catigoal_build_plan.py -v`
Expected: ALL PASS

- [ ] **Step 8: Commit**

```bash
git add soccer/catigoal/planner.py soccer/catigoal/plan.py soccer/catigoal/params.py soccer/tests/test_catigoal_build_plan.py
git commit -m "feat: build full CatiGoal import Plan with create/update/skip + warnings"
```

---

## Task 12: Snapshot loader (read existing rows for idempotency)

**Files:**
- Create: `soccer/catigoal/snapshot.py`
- Test: `soccer/tests/test_catigoal_snapshot.py`

- [ ] **Step 1: Write the failing test**

Create `soccer/tests/test_catigoal_snapshot.py`:
```python
import pytest

from core.tests.factories import (
    LeagueFactory, StageFactory, TeamFactory, TournamentFactory,
)
from soccer.catigoal.snapshot import load_snapshot


@pytest.mark.django_db
def test_load_snapshot_empty_when_no_tournament():
    snap = load_snapshot("nope")
    assert snap.tournament is None
    assert snap.team_pk_by_cid == {}


@pytest.mark.django_db
def test_load_snapshot_finds_existing_catigoal_rows():
    t = TournamentFactory(slug="rcji25",
                          external_ref={"catigoal": {"slug": "RCJI25"}})
    lg = LeagueFactory(tournament=t, abbrev="OPEN")
    team = TeamFactory(league=lg, external_ref={"catigoal": {"id": 2163}})
    snap = load_snapshot("RCJI25")
    assert snap.tournament.pk == t.pk
    assert snap.league_pk_by_abbrev["OPEN"] == lg.pk
    assert snap.team_pk_by_cid[2163] == team.pk
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest soccer/tests/test_catigoal_snapshot.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'soccer.catigoal.snapshot'`

- [ ] **Step 3: Write minimal implementation**

Create `soccer/catigoal/snapshot.py`:
```python
"""Load a read-only ExistingSnapshot for a CatiGoal slug, keyed on external_ref."""
from core.models import League, Stage, Team, Tournament
from soccer.models import Match

from .params import ExistingSnapshot


def load_snapshot(slug):
    tournament = (Tournament.objects
                  .filter(external_ref__catigoal__slug=slug).first())
    if tournament is None:
        # Fall back to slug match (the planned slug is slug.lower()).
        tournament = Tournament.objects.filter(slug=slug.lower()).first()
    if tournament is None:
        return ExistingSnapshot.empty()

    snap = ExistingSnapshot(tournament=tournament)
    leagues = list(League.objects.filter(tournament=tournament))
    snap.league_pk_by_abbrev = {lg.abbrev: lg.pk for lg in leagues}

    stages = list(Stage.objects.filter(league__tournament=tournament)
                  .select_related("league"))
    snap.stage_pk_by_key = {(s.league.abbrev, s.name): s.pk for s in stages}

    teams = list(Team.objects.filter(league__tournament=tournament))
    for t in teams:
        cid = (t.external_ref or {}).get("catigoal", {}).get("id")
        if cid is not None:
            snap.team_pk_by_cid[cid] = t.pk

    from core.models import Venue
    snap.venue_pk_by_name = {v.name: v.pk
                             for v in Venue.objects.filter(tournament=tournament)}

    matches = list(Match.objects.filter(stage__league__tournament=tournament))
    has_foreign = False
    for m in matches:
        ref = (m.external_ref or {}).get("catigoal") if hasattr(m, "external_ref") else None
        if ref and "number" in ref:
            snap.match_lastpub_by_seq[ref["number"]] = ref.get("last_published")
        else:
            has_foreign = True
    snap.has_non_catigoal_matches = has_foreign
    return snap
```

> **NOTE for the implementer:** `soccer.Match` has **no `external_ref` field**
> today (only `core.Tournament`/`Team`/`User` do — see `core/models.py:198,398`).
> Task 13 adds an `external_ref` JSONField to `Match` via a migration. Until
> then this loader's match block is defensive (`hasattr`). Do Task 13 before
> relying on match idempotency end-to-end.

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest soccer/tests/test_catigoal_snapshot.py -v`
Expected: PASS (2 tests)

- [ ] **Step 5: Commit**

```bash
git add soccer/catigoal/snapshot.py soccer/tests/test_catigoal_snapshot.py
git commit -m "feat: load existing-row snapshot for CatiGoal import idempotency"
```

---

## Task 13: Add `external_ref` to `soccer.Match`

**Files:**
- Modify: `soccer/models.py` (Match model, near the other fields ~line 476 `version`)
- Create: `soccer/migrations/0026_match_external_ref.py` (generated)
- Test: `soccer/tests/test_match_external_ref.py`

- [ ] **Step 1: Write the failing test**

Create `soccer/tests/test_match_external_ref.py`:
```python
import pytest

from core.tests.factories import StageFactory, TeamFactory
from soccer.models import Match


@pytest.mark.django_db
def test_match_external_ref_defaults_to_empty_dict():
    stage = StageFactory(stage_type="round_robin")
    home = TeamFactory(league=stage.league)
    away = TeamFactory(league=stage.league)
    m = Match(stage=stage, sequence=1, home_team=home, away_team=away,
              status="scheduled")
    m.save()
    m.refresh_from_db()
    assert m.external_ref == {}


@pytest.mark.django_db
def test_match_external_ref_round_trips():
    stage = StageFactory(stage_type="round_robin")
    home = TeamFactory(league=stage.league)
    away = TeamFactory(league=stage.league)
    m = Match(stage=stage, sequence=1, home_team=home, away_team=away,
              status="scheduled", external_ref={"catigoal": {"number": 7}})
    m.save()
    m.refresh_from_db()
    assert m.external_ref["catigoal"]["number"] == 7
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest soccer/tests/test_match_external_ref.py -v`
Expected: FAIL — `TypeError: Match() got unexpected keyword arguments: 'external_ref'`

- [ ] **Step 3: Add the field to `Match` in `soccer/models.py`**

In `soccer/models.py`, in `class Match`, add next to `version` (~line 476):
```python
    external_ref = models.JSONField(default=dict, blank=True)
```
(Matches the `external_ref` bags already on `core.Tournament`/`Team`, used for ecosystem-sync IDs — here the CatiGoal source keys.)

- [ ] **Step 4: Generate the migration**

Run:
```bash
cd /Users/mrshu/work/dev/robocup-junior/rcj-scoreboard
uv run python manage.py makemigrations soccer
```
Expected: creates `soccer/migrations/0026_match_external_ref.py` adding the field.

- [ ] **Step 5: Run test to verify it passes**

Run: `uv run pytest soccer/tests/test_match_external_ref.py -v`
Expected: PASS (2 tests)

- [ ] **Step 6: Commit**

```bash
git add soccer/models.py soccer/migrations/0026_match_external_ref.py soccer/tests/test_match_external_ref.py
git commit -m "feat: add external_ref JSON bag to soccer.Match for source-sync keys"
```

---

## Task 14: Committer — write the graph (parents per-row, matches bulk)

**Files:**
- Create: `soccer/catigoal/committer.py`
- Test: `soccer/tests/test_catigoal_committer.py`

- [ ] **Step 1: Write the failing test**

Create `soccer/tests/test_catigoal_committer.py`:
```python
import pytest

from core.models import League, Stage, StageEntry, StageRound, Team, Tournament, Venue
from core.tests.factories import RegionFactory, UserFactory
from soccer.models import Match, Referee
from soccer.catigoal.client import RawFeed
from soccer.catigoal.committer import commit_plan
from soccer.catigoal.dto import parse_feed
from soccer.catigoal.params import ExistingSnapshot, ImportParams
from soccer.catigoal.planner import build_plan
from soccer.catigoal.snapshot import load_snapshot
from soccer.tests.catigoal_fixtures import load_payload


def _feed(slug):
    return parse_feed(RawFeed(slug=slug, base_url="https://catigoal.com",
                              matches_payload=load_payload(slug, "matches"),
                              leagues_payload=load_payload(slug, "leagues")))


@pytest.mark.django_db
def test_commit_creates_full_graph_rcje26():
    region = RegionFactory(slug="europe")
    actor = UserFactory()
    feed = _feed("RCJE26")
    params = ImportParams(region_slug="europe")
    plan = build_plan(feed, params, ExistingSnapshot.empty())

    result = commit_plan(plan, params, actor=actor)

    t = Tournament.objects.get(slug="rcje26")
    assert t.external_ref["catigoal"]["slug"] == "RCJE26"
    assert League.objects.filter(tournament=t).count() == 4
    assert Stage.objects.filter(league__tournament=t).count() == 12
    assert Team.objects.filter(league__tournament=t).count() == 37
    assert Match.objects.filter(stage__league__tournament=t).count() == 140
    assert Referee.objects.filter(tournament=t).count() == 39
    assert result.created["matches"] == 140


@pytest.mark.django_db
def test_commit_bye_is_canonical_and_match_has_code():
    region = RegionFactory(slug="europe")
    actor = UserFactory()
    feed = _feed("RCJI25")
    params = ImportParams(region_slug="europe", default_country="BR")
    plan = build_plan(feed, params, ExistingSnapshot.empty())

    commit_plan(plan, params, actor=actor)

    byes = Match.objects.filter(is_bye=True)
    assert byes.exists()
    b = byes.first()
    assert b.status == "completed" and b.home_goals == 10 and b.away_goals == 0
    assert b.code  # auto-generated code present
    # swiss matches got a stage_round
    swiss = Match.objects.filter(stage__stage_type="swiss", is_bye=False).first()
    assert swiss.stage_round is not None


@pytest.mark.django_db
def test_reimport_is_idempotent_noop():
    region = RegionFactory(slug="europe")
    actor = UserFactory()
    feed = _feed("RCJE26")
    params = ImportParams(region_slug="europe")

    plan1 = build_plan(feed, params, ExistingSnapshot.empty())
    commit_plan(plan1, params, actor=actor)
    n_after_first = Match.objects.count()

    snap = load_snapshot("RCJE26")
    plan2 = build_plan(feed, params, snap)
    result2 = commit_plan(plan2, params, actor=actor)

    assert Match.objects.count() == n_after_first
    assert result2.created["matches"] == 0
    assert result2.skipped["matches"] == 140
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest soccer/tests/test_catigoal_committer.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'soccer.catigoal.committer'`

- [ ] **Step 3: Write minimal implementation**

Create `soccer/catigoal/committer.py`:
```python
"""Apply a Plan to the database in one transaction.

Parents (Tournament/League/Stage/StageRound/Team/Venue/StageEntry/Referee)
go through per-row save()/full_clean() — tens of rows, keeps their audit
trail. Matches use the fast path: bulk_create for new rows (codes + points
computed in Python; DB CheckConstraints remain the backstop), and per-row
save() only for the small changed-delta slice (preserving audit + the CAS
version path).
"""
import datetime
from dataclasses import dataclass, field

from django.db import transaction
from django.utils import timezone as djtz

from core.models import (
    League, Region, Stage, StageEntry, StageRound, Team, Tournament, Venue,
)
from soccer.models import Match, Referee

from .plan import Action
from .stages import SWISS


@dataclass
class ImportResult:
    created: dict = field(default_factory=dict)
    updated: dict = field(default_factory=dict)
    skipped: dict = field(default_factory=dict)


def _parse_dt(value, tzname):
    if not value:
        return None
    naive = datetime.datetime.fromisoformat(value)
    tz = djtz.zoneinfo.ZoneInfo(tzname)
    return naive.replace(tzinfo=tz)


def _parse_duration(value):
    if not value:
        return None
    h, m, s = (int(x) for x in value.split(":"))
    return datetime.timedelta(hours=h, minutes=m, seconds=s)


def _abbrev_to_league_name(plan):
    # PlannedStage.key uses abbrev; matches carry stage_key=(abbrev, name).
    return {lg.abbrev: lg.name for lg in plan.leagues}


@transaction.atomic
def commit_plan(plan, params, *, actor):
    result = ImportResult(created={}, updated={}, skipped={})

    # ---- tournament ----
    region = Region.objects.get(slug=params.region_slug)
    pt = plan.tournament
    tournament, created = Tournament.objects.get_or_create(
        slug=pt.slug,
        defaults=dict(
            name=pt.name, region=region, timezone=pt.timezone,
            start_date=plan.tournament_start_date, end_date=plan.tournament_end_date,
            is_public=params.is_public, points_win=params.points_win,
            points_draw=params.points_draw, points_loss=params.points_loss,
            external_ref={"catigoal": {"slug": params.slug if hasattr(params, "slug") else pt.slug.upper(),
                                       "source_url": pt.source_url,
                                       "header_type": pt.header_type}}))
    # lock for the rest of the import
    tournament = Tournament.objects.select_for_update().get(pk=tournament.pk)

    # ---- leagues ----
    league_by_abbrev = {}
    for pl in plan.leagues:
        lg, _ = League.objects.get_or_create(
            tournament=tournament, abbrev=pl.abbrev,
            defaults=dict(name=pl.name, order=pl.order))
        league_by_abbrev[pl.abbrev] = lg

    # ---- stages + stage rounds ----
    stage_by_key = {}
    round_by_stage_idx = {}
    for ps in plan.stages:
        lg = league_by_abbrev[ps.league_abbrev]
        stage, _ = Stage.objects.get_or_create(
            league=lg, name=ps.name,
            defaults=dict(order=ps.order, league_app="soccer",
                          stage_type=ps.stage_type))
        stage_by_key[ps.key] = stage
        for idx in ps.stage_round_indexes:
            sr, _ = StageRound.objects.get_or_create(stage=stage, index=idx)
            round_by_stage_idx[(stage.pk, idx)] = sr

    # ---- teams ----
    team_by_cid = {}
    for pt_ in plan.teams:
        lg = league_by_abbrev[pt_.league_abbrev]
        team, _ = Team.objects.get_or_create(
            league=lg, external_ref__catigoal__id=pt_.catigoal_id,
            defaults=dict(
                name=pt_.name, country=pt_.country or params.default_country or "XK",
                external_ref={"catigoal": {"id": pt_.catigoal_id,
                                           "affiliation_raw": pt_.affiliation_raw}}))
        team_by_cid[pt_.catigoal_id] = team

    # ---- venues ----
    venue_by_name = {}
    for pv in plan.venues:
        v, _ = Venue.objects.get_or_create(
            tournament=tournament, name=pv.name,
            defaults=dict(short_name=pv.short_name))
        venue_by_name[pv.name] = v

    # ---- stage entries ----
    for pe in plan.stage_entries:
        stage = stage_by_key[pe.stage_key]
        team = team_by_cid[pe.catigoal_team_id]
        StageEntry.objects.get_or_create(stage=stage, team=team)

    # ---- referees ----
    for pr in plan.referees:
        Referee.objects.get_or_create(
            tournament=tournament, first_name=pr.first_name, last_name=pr.last_name)

    # ---- matches (fast path) ----
    new_objs = []
    n_create = n_skip = n_update = 0
    now = djtz.now()
    for pm in plan.matches:
        stage = stage_by_key[pm.stage_key]
        if pm.action == Action.SKIP:
            n_skip += 1
            continue
        home = team_by_cid.get(pm.home_team_cid) if pm.home_team_cid else None
        away = team_by_cid.get(pm.away_team_cid) if pm.away_team_cid else None
        sr = (round_by_stage_idx.get((stage.pk, pm.stage_round_index))
              if pm.stage_round_index else None)
        code = f"{stage.league.abbrev}#{stage.order}:{pm.sequence:02d}"
        if pm.is_bye:
            code += ":BYE"
        ext = {"catigoal": {"slug": pt.slug.upper(), "number": pm.sequence,
                            "last_published": pm.last_published}}
        if pm.action == Action.UPDATE:
            # small slice -> per-row save() to keep audit + version
            obj = Match.objects.get(stage=stage, sequence=pm.sequence)
            obj.external_ref = ext
            obj.save()
            n_update += 1
            continue
        new_objs.append(Match(
            stage=stage, sequence=pm.sequence, code=code,
            home_team=home, away_team=away, is_bye=pm.is_bye, status=pm.status,
            home_goals=pm.home_goals, away_goals=pm.away_goals,
            home_points=pm.home_points, away_points=pm.away_points,
            scheduled_start=_parse_dt(pm.scheduled_start, tournament.timezone),
            duration=_parse_duration(pm.duration),
            venue=venue_by_name.get(pm.venue_name),
            stage_round=sr, group=pm.group, version=0,
            reported_by=actor if pm.is_bye else None,
            reported_at=now if pm.is_bye else None,
            external_ref=ext))
        n_create += 1
    Match.objects.bulk_create(new_objs, batch_size=500)

    result.created = {"matches": n_create}
    result.updated = {"matches": n_update}
    result.skipped = {"matches": n_skip}
    return result
```

> **Implementer notes:**
> - `params` has no `slug`; the planned tournament slug is `pt.slug` (lower).
>   Store the upper-case CatiGoal slug from `feed.meta.slug`. Simplest: pass
>   the original slug into `commit_plan` via `params` — add `slug: str = ""`
>   to `ImportParams` and set it in the command (Task 15). Replace the
>   `pt.slug.upper()` expressions with `params.slug`.
> - `Team.country` cannot be blank (CountryField). If `default_country` is
>   unset and resolution failed, the row will fail `full_clean`. The committer
>   above falls back to a placeholder; **the command (Task 15) requires
>   `--default-country` and rejects an import that would leave any team
>   countryless**, surfacing the flagged list. Remove the `"XK"` placeholder
>   once the command enforces this.
> - `StageEntry.frozen_at` is left null here; freezing is a separate concern
>   (these are scheduled fixtures, not yet played). The spec's "frozen_at set"
>   note applies to the full-results migration, not Part 1 fixtures.

- [ ] **Step 4: Add `slug` to `ImportParams`**

Edit `soccer/catigoal/params.py`, add to `ImportParams`:
```python
    slug: str = ""        # original CatiGoal slug (upper-case), for external_ref
```
Then in `committer.py` replace both `pt.slug.upper()` occurrences with `params.slug or pt.slug.upper()`.

- [ ] **Step 5: Run test to verify it passes**

Run: `uv run pytest soccer/tests/test_catigoal_committer.py -v`
Expected: PASS (3 tests). If a `Team.country` blank error fires, ensure the test passes `default_country` (the RCJE26 test resolves all 37; RCJI25 test passes `default_country="BR"`).

- [ ] **Step 6: Commit**

```bash
git add soccer/catigoal/committer.py soccer/catigoal/params.py soccer/tests/test_catigoal_committer.py
git commit -m "feat: transactional CatiGoal committer with bulk match writes"
```

---

## Task 15: `manage.py import_catigoal` command

**Files:**
- Create: `soccer/management/commands/import_catigoal.py`
- Test: `soccer/tests/test_import_catigoal_command.py`

- [ ] **Step 1: Write the failing test**

Create `soccer/tests/test_import_catigoal_command.py`:
```python
import io

import pytest

from core.models import Tournament
from core.tests.factories import RegionFactory, UserFactory
from soccer.models import Match
from soccer.catigoal.client import RawFeed
from soccer.tests.catigoal_fixtures import load_payload


@pytest.fixture
def patched_fetch(monkeypatch):
    """Make the command read fixtures instead of hitting the network."""
    def fake_fetch(slug, **kwargs):
        return RawFeed(slug=slug, base_url="https://catigoal.com",
                       matches_payload=load_payload(slug, "matches"),
                       leagues_payload=load_payload(slug, "leagues"))
    monkeypatch.setattr("soccer.management.commands.import_catigoal.fetch_feed",
                        fake_fetch)


@pytest.mark.django_db
def test_dry_run_writes_nothing(patched_fetch):
    RegionFactory(slug="europe")
    out = io.StringIO()
    from django.core.management import call_command
    call_command("import_catigoal", "RCJE26", region="europe",
                 dry_run=True, stdout=out)
    assert "create" in out.getvalue().lower()
    assert Tournament.objects.count() == 0     # nothing committed


@pytest.mark.django_db
def test_real_import_commits(patched_fetch):
    RegionFactory(slug="europe")
    UserFactory(email="importer@example.test")
    from django.core.management import call_command
    call_command("import_catigoal", "RCJE26", region="europe",
                 actor_email="importer@example.test")
    t = Tournament.objects.get(slug="rcje26")
    assert Match.objects.filter(stage__league__tournament=t).count() == 140


@pytest.mark.django_db
def test_requires_default_country_when_teams_unresolved(patched_fetch):
    RegionFactory(slug="europe")
    UserFactory(email="importer@example.test")
    from django.core.management import call_command
    from django.core.management.base import CommandError
    with pytest.raises(CommandError, match="country"):
        # RCJI25 has SuperTeam composites with no country -> must require default
        call_command("import_catigoal", "RCJI25", region="europe",
                     actor_email="importer@example.test")
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest soccer/tests/test_import_catigoal_command.py -v`
Expected: FAIL — `CommandError: Unknown command: 'import_catigoal'`

- [ ] **Step 3: Write minimal implementation**

Create `soccer/management/commands/import_catigoal.py`:
```python
"""Import published matches from a CatiGoal tournament into this app.

Usage:
  manage.py import_catigoal <SLUG> --region <region-slug> [--dry-run]
      [--default-country XX] [--timezone IANA] [--actor-email a@b.c]
      [--base-url https://catigoal.com] [--replace-imported]
"""
from django.core.management.base import BaseCommand, CommandError

from core.models import Region
from soccer.catigoal.client import DEFAULT_BASE_URL, fetch_feed
from soccer.catigoal.committer import commit_plan
from soccer.catigoal.dto import parse_feed
from soccer.catigoal.params import ImportParams
from soccer.catigoal.planner import build_plan
from soccer.catigoal.snapshot import load_snapshot


class Command(BaseCommand):
    help = "Import published matches from a CatiGoal tournament."

    def add_arguments(self, parser):
        parser.add_argument("slug")
        parser.add_argument("--region", required=True)
        parser.add_argument("--dry-run", action="store_true")
        parser.add_argument("--default-country", default="")
        parser.add_argument("--timezone", default=None)
        parser.add_argument("--actor-email", default=None)
        parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
        parser.add_argument("--replace-imported", action="store_true")

    def handle(self, *args, **opts):
        slug = opts["slug"]
        if not Region.objects.filter(slug=opts["region"]).exists():
            raise CommandError(f"Region {opts['region']!r} does not exist.")

        feed = parse_feed(fetch_feed(slug, base_url=opts["base_url"]))
        params = ImportParams(
            region_slug=opts["region"], slug=slug.upper(),
            timezone=opts["timezone"], default_country=opts["default_country"],
            replace_imported=opts["replace_imported"])
        snap = load_snapshot(slug)
        plan = build_plan(feed, params, snap)

        # Guard: any unresolved country requires a --default-country.
        flagged = [w for w in plan.warnings if w.kind == "country_unresolved"]
        if flagged and not params.default_country:
            self.stderr.write("\n".join(w.message for w in flagged))
            raise CommandError(
                f"{len(flagged)} team(s) have no resolvable country; "
                f"pass --default-country XX.")

        self._print_summary(plan)
        if opts["dry_run"]:
            self.stdout.write(self.style.WARNING("DRY RUN — nothing written."))
            return

        if snap.has_non_catigoal_matches and not params.replace_imported:
            raise CommandError(
                "Tournament has local non-CatiGoal matches; "
                "pass --replace-imported to merge.")

        actor = self._resolve_actor(opts["actor_email"])
        result = commit_plan(plan, params, actor=actor)
        self.stdout.write(self.style.SUCCESS(
            f"Imported: created={result.created} updated={result.updated} "
            f"skipped={result.skipped}"))

    def _print_summary(self, plan):
        s = plan.summary()
        self.stdout.write(f"Tournament: {plan.tournament.name} "
                          f"({plan.tournament.action.value})")
        for k in ("leagues", "stages", "teams", "venues", "matches", "referees"):
            self.stdout.write(f"  {k:10}: {s[k]}")
        self.stdout.write(f"  stage_entries: {s['stage_entries']}")
        if plan.warnings:
            self.stdout.write(self.style.WARNING(f"  {len(plan.warnings)} warning(s):"))
            for w in plan.warnings[:50]:
                self.stdout.write(f"    [{w.kind}] {w.message}")

    def _resolve_actor(self, email):
        from django.contrib.auth import get_user_model
        User = get_user_model()
        if email:
            try:
                return User.objects.get(email__iexact=email)
            except User.DoesNotExist:
                raise CommandError(f"No user with email {email!r}.")
        actor = User.objects.filter(is_superuser=True).order_by("pk").first()
        if actor is None:
            raise CommandError("No --actor-email given and no superuser exists.")
        return actor
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest soccer/tests/test_import_catigoal_command.py -v`
Expected: PASS (3 tests)

- [ ] **Step 5: Commit**

```bash
git add soccer/management/commands/import_catigoal.py soccer/tests/test_import_catigoal_command.py
git commit -m "feat: add manage.py import_catigoal command (dry-run + commit)"
```

---

## Task 16: End-to-end smoke + full suite

**Files:**
- Test: `soccer/tests/test_catigoal_e2e.py`

- [ ] **Step 1: Write the end-to-end test**

Create `soccer/tests/test_catigoal_e2e.py`:
```python
"""End-to-end: parse fixture -> plan -> commit, asserting the headline graph
counts from the validated simulation."""
import pytest

from core.models import League, Stage, StageRound, Team, Tournament, Venue
from core.tests.factories import RegionFactory, UserFactory
from soccer.models import Match
from soccer.catigoal.client import RawFeed
from soccer.catigoal.committer import commit_plan
from soccer.catigoal.dto import parse_feed
from soccer.catigoal.params import ExistingSnapshot, ImportParams
from soccer.catigoal.planner import build_plan
from soccer.tests.catigoal_fixtures import load_payload


def _feed(slug):
    return parse_feed(RawFeed(slug=slug, base_url="https://catigoal.com",
                              matches_payload=load_payload(slug, "matches"),
                              leagues_payload=load_payload(slug, "leagues")))


@pytest.mark.django_db
@pytest.mark.parametrize("slug, leagues, stages, teams, matches", [
    ("RCJI25", 4, 10, 104, 188),
    ("RCJE26", 4, 12, 37, 140),
    ("RCJE2025", 8, 9, 47, 146),
])
def test_e2e_graph_counts(slug, leagues, stages, teams, matches):
    RegionFactory(slug="europe")
    actor = UserFactory()
    feed = _feed(slug)
    params = ImportParams(region_slug="europe", default_country="BR")
    plan = build_plan(feed, params, ExistingSnapshot.empty())
    commit_plan(plan, params, actor=actor)

    t = Tournament.objects.get(slug=slug.lower())
    assert League.objects.filter(tournament=t).count() == leagues
    assert Stage.objects.filter(league__tournament=t).count() == stages
    assert Team.objects.filter(league__tournament=t).count() == teams
    assert Match.objects.filter(stage__league__tournament=t).count() == matches
    # every imported match validated on save (no exception) and has a code
    assert not Match.objects.filter(code="").exists()
```

- [ ] **Step 2: Run the e2e test**

Run: `uv run pytest soccer/tests/test_catigoal_e2e.py -v`
Expected: PASS (3 parametrized). These counts mirror the validated simulation (RCJI25 imports 188 of 242: 51 non-competitive skipped, 3 placeholders dropped).

- [ ] **Step 3: Run the full importer suite + lint**

Run:
```bash
uv run pytest soccer/tests/ -k catigoal -q
uv run ruff check soccer/catigoal soccer/management/commands/import_catigoal.py
uv run ruff format --check soccer/catigoal
```
Expected: all tests pass; ruff clean.

- [ ] **Step 4: Run the WHOLE test suite (no regressions)**

Run: `uv run pytest -q`
Expected: PASS (the new `external_ref` field and importer don't disturb existing tests).

- [ ] **Step 5: Commit**

```bash
git add soccer/tests/test_catigoal_e2e.py
git commit -m "test: end-to-end CatiGoal import graph-count assertions"
```

---

## Self-Review (completed by plan author)

**Spec coverage:**
- §2 API / endpoints → Task 2 (client) + Task 1 (fixtures).
- §4 country strategy + alias map → Task 3.
- §4 stage normalisation + collapse → Tasks 4, 8.
- §5 scheduled-fixture match mapping (bye / placeholder / already-scored) → Task 10.
- §6.1–6.3 client/DTOs/planner → Tasks 2, 5, 8–11.
- §6.4 external_ref keys → Tasks 12, 13, 14.
- §6.5 transactional committer, bulk matches, per-row delta → Task 14.
- §6.6 referees only (no MatchReferee) → Task 14 (Referee get_or_create; no MatchReferee written).
- §6.7 CLI front-end + dry-run → Task 15. (Web flow = sequel plan, see header.)
- §6.8 host params (region/dates/tz/default-country/points) → Tasks 7, 11, 15.
- §7 fast path bulk_create + delta re-sync → Task 14; idempotency tested in Tasks 14, 11.
- §8 testing (planner unit on fixtures, committer integration, idempotency) → Tasks 3,8–11,14,16.

**Placeholder scan:** No TBD/TODO. Every code step shows complete code. The "Implementer notes" in Tasks 12 & 14 flag a real ordering dependency (Match.external_ref added in Task 13) and the country-blank guard (enforced in Task 15) — these are concrete instructions, not placeholders.

**Type consistency:** `PlannedStage.key` = `(league_abbrev, name)` is used consistently as `stage_key` on matches/entries and as `stage_by_key` in the committer. `match_lastpub_by_seq` is keyed by CatiGoal `number` (== `PlannedMatch.sequence`) consistently in `snapshot.py`, `build_plan`, and the re-import test. `resolve_country(affiliation)` takes one arg everywhere. `commit_plan(plan, params, *, actor)` and `build_plan(feed, params, snapshot)` signatures are stable across tasks.

**Known follow-ups (out of this plan):**
- Part 4 push-back to CatiGoal (`/webapp/match/update/` session+CSRF).
- `requests` dependency (only if the push-back phase wants it).

---

## Phase 2 — host web preview→confirm flow (Tasks 17–20)

**Goal:** Make the import usable from the website, not only `manage.py`. A region admin (who may create tournaments) enters a CatiGoal slug + region + options, sees the **same Plan** the CLI computes (counts + warnings), and confirms to commit — mirroring the session-stash preview→confirm UX of `core/team_import_views.py`.

**Approach (locked; tasks detailed after Phase 1 lands):**
- **Permission:** entry is a region-level action (it *creates* a Tournament), gated like `core/tournament_views.py` (login + region-admin), not `HostRequiredMixin` (no tournament exists yet).
- **No fragile Plan serialization:** the preview stashes the **validated `ImportParams` + slug** in the session (small, JSON-safe), not the `Plan` object. Confirm **re-runs** `fetch_feed → parse_feed → build_plan → commit_plan` (same path as the CLI). `last_published` diffing makes a feed that changed between preview and confirm safe (deltas only).
- **Reuse:** the view layer calls the exact engine functions from Tasks 2/5/11/12/14 — zero new business logic. A small presenter turns `Plan.summary()` + `plan.warnings` into template context.
- **Task 17:** `CatigoalImportForm` (slug, region, default_country, timezone, points_win/draw/loss, is_public, replace_imported) + a `plan_to_context(plan)` presenter. TDD on the form + presenter.
- **Task 18:** `CatigoalImportPreviewView` (GET form; POST → fetch+plan → render preview template, stash params in session keyed `catigoal_import:<region>:<slug>`). Region-admin gated. Surfaces fetch errors and the country-default guard as form errors.
- **Task 19:** `CatigoalImportConfirmView` (POST → re-fetch+plan+commit in the engine's transaction → redirect to the new tournament with a success toast; `--replace-imported` equivalent via a confirm checkbox). Region-admin gated.
- **Task 20:** templates (`catigoal_import_form.html`, `catigoal_import_preview.html` following the team-import templates), URL wiring under the region/tournament-creation area, and a nav entry ("Import from CatiGoal"). Integration tests: anon→redirect, non-region-admin→403, happy path preview→confirm creates the graph.

These tasks will be written out in full (failing test → code → green → commit) immediately before execution, once Tasks 2/11/12/14 have fixed the engine's signatures.

**Design correction (post-engine):** the import **creates a Tournament**, so it is a **region-level** action gated like `core/tournament_views.py:TournamentCreateView` (LoginRequiredMixin + a region-admin `dispatch` check + a region-scoped form picker via `can_create_tournament_in_region`) — NOT a `/t/<slug>/` tournament-scoped flow. URLs live in `core/urls.py` (root prefix): `core:catigoal_import` + `core:catigoal_import_confirm`. Views live in `core/catigoal_import_views.py` and **late-import** the `soccer.catigoal` engine inside their handlers (mirroring `core/fixture_generation_views.py`). The form lives in `core/forms.py`; the `plan_to_context` presenter in `soccer/catigoal/presenter.py`. Templates extend `base.html` (no tournament frame). Nav entry sits beside "New tournament" (shown when `can_create_tournament`).
