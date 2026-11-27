"""The theme stylesheet as the browser gets it: its parts, in the order templates link them."""

from pathlib import Path

from django.conf import settings

PARTS = ("rcj-theme", "rcj-elements", "rcj-pages", "rcj-map-editors", "rcj-components")


def theme_css():
    css = Path(settings.BASE_DIR) / "static/css"
    return "".join((css / f"{part}.css").read_text() for part in PARTS)
