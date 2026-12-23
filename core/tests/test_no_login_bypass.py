"""No login shortcut ever ships: a "log in as X" page is for local reviews only, outside the repo.

Local walkthroughs use a throwaway URLconf with /dev-login/<who>/ next to the project (never
committed). These tests fail if such a route, or code naming it, reaches the repo: run them
before asking for a review, since CI runs only nightly on main, after the deploy.
"""

import os
import re
from pathlib import Path

import pytest
from django.conf import settings
from django.urls import Resolver404, URLPattern, URLResolver, get_resolver, resolve

pytestmark = pytest.mark.sweep

REPO = Path(settings.BASE_DIR)
BYPASS = re.compile(r"dev[-_]?login|login[-_]?as\b|loginas", re.IGNORECASE)
SKIP_DIRS = {".git", ".venv", "node_modules", "__pycache__", ".ruff_cache", "media", "staticfiles"}
CODE_SUFFIXES = {".py", ".html", ".js", ".yml", ".yaml", ".toml", ".sh", ".cfg", ".ini", ".env"}
CODE_NAMES = {"Dockerfile", "compose.yml", "docker-compose.portainer.yml"}


def _routes(patterns, prefix=""):
    for p in patterns:
        if isinstance(p, URLResolver):
            yield from _routes(p.url_patterns, prefix + str(p.pattern))
        elif isinstance(p, URLPattern):
            yield prefix + str(p.pattern)


def test_project_urlconf_is_the_shipped_one():
    assert settings.ROOT_URLCONF == "rcj_scoreboard.urls"


@pytest.mark.parametrize("url", ["/dev-login/", "/dev-login/host/", "/dev_login/admin/"])
def test_dev_login_urls_do_not_resolve(url):
    with pytest.raises(Resolver404):
        resolve(url)


def test_no_route_looks_like_a_login_shortcut():
    hits = [r for r in _routes(get_resolver().url_patterns) if BYPASS.search(r)]
    assert hits == [], f"login shortcut routes in the project URLconf: {hits}"


def test_no_code_file_names_a_login_shortcut():
    me = Path(__file__).resolve()
    hits = []
    for root, dirs, files in os.walk(REPO):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for name in files:
            path = Path(root, name)
            if path.resolve() == me:
                continue
            if path.suffix not in CODE_SUFFIXES and name not in CODE_NAMES:
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            for n, line in enumerate(text.splitlines(), 1):
                if BYPASS.search(line):
                    hits.append(f"{path.relative_to(REPO)}:{n}: {line.strip()[:120]}")
    assert hits == [], "login shortcut code in the repo:\n" + "\n".join(hits)
