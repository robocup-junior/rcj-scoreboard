"""Helpers shared between tests, moved out of ``test_wizard_navigation_save``."""

import json
from html.parser import HTMLParser
from pathlib import Path

from django.conf import settings

from tests.helpers import run_node


class Forms(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.forms = []
        self.current = None
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "form":
            self.current = {"attrs": attrs, "inputs": {}}
            self.forms.append(self.current)
        elif tag == "input" and self.current is not None:
            self.current["inputs"][attrs.get("name")] = attrs.get("value", "")

    def handle_endtag(self, tag):
        if tag == "form":
            self.current = None


def run_js(**config):
    script = Path(__file__).parent / "js/wizard_navigation.cjs"
    return run_node(script, json.dumps(config), cwd=settings.BASE_DIR)
