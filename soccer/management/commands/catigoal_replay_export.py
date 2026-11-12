"""Write the ``replay_catigoal`` input for a CatiGoal event (#385). GETs only.

    manage.py catigoal_replay_export GO2026 /private/dir/go2026.json
    manage.py catigoal_replay_export GO2026 fixture.json --raw-dir /private/dir/raw --anonymise

The output holds real team and referee names unless ``--anonymise`` is given; it is
written with mode 0600. Keep it out of the repository.
"""

import json
import os
import urllib.parse
import urllib.request
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from soccer.catigoal.client import DEFAULT_BASE_URL, CatigoalError, fetch_feed
from soccer.catigoal.replay_input import anonymise, build_replay_input, summarise


def _get_text(url, timeout):
    req = urllib.request.Request(url, headers={"Accept": "text/html"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


class Command(BaseCommand):
    help = "Export a CatiGoal event (public feed + standings pages) as replay_catigoal input."

    def add_arguments(self, parser):
        parser.add_argument("slug", help="CatiGoal tournament code, e.g. GO2026")
        parser.add_argument("out", help="Output JSON path (written 0600)")
        parser.add_argument(
            "--raw-dir",
            help="Read leagues.json, matches.json and pub/standings_league_<L>[_league_stage_<i>]"
            ".html from this directory instead of fetching.",
        )
        parser.add_argument(
            "--anonymise", dest="anon", action="store_true", help="Replace all names."
        )
        parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
        parser.add_argument("--timeout", type=int, default=30)

    def handle(self, *args, slug, out, raw_dir, anon, base_url, timeout, **options):
        if raw_dir:
            raw = Path(raw_dir)
            leagues = json.loads((raw / "leagues.json").read_text(encoding="utf-8"))
            matches = json.loads((raw / "matches.json").read_text(encoding="utf-8"))

            def page(abbrev, index):
                name = f"standings_league_{abbrev}" + (
                    "" if index is None else f"_league_stage_{index}"
                )
                path = raw / "pub" / f"{name}.html"
                return path.read_text(encoding="utf-8") if path.exists() else ""
        else:
            try:
                feed = fetch_feed(slug, base_url=base_url, timeout=timeout)
            except CatigoalError as exc:
                raise CommandError(str(exc)) from exc
            leagues, matches = feed.leagues_payload, feed.matches_payload
            base = base_url.rstrip("/")

            def page(abbrev, index):
                query = {"league": abbrev}
                if index is not None:
                    query["league_stage"] = index
                url = f"{base}/{urllib.parse.quote(slug)}/standings?{urllib.parse.urlencode(query)}"
                try:
                    return _get_text(url, timeout)
                except OSError as exc:
                    self.stderr.write(f"standings page unavailable: {url} ({exc})")
                    return ""

        pages = {}
        for league in leagues.get("leagues") or []:
            pages[(league["abbrev"], None)] = page(league["abbrev"], None)
            for index, _stage in enumerate(league.get("league_stages") or []):
                pages[(league["abbrev"], index)] = page(league["abbrev"], index)

        data = build_replay_input(leagues, matches, pages)
        if anon:
            data = anonymise(data)
        fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=1)
            fh.write("\n")
        for line in summarise(data):
            self.stdout.write(line)
        self.stdout.write(f"Wrote {out}")
