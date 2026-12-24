"""What is translated so far. Pages outside this list are shown in English.

To translate more pages: mark their texts, add them here, run
``manage.py translations update`` and fill in the new entries in ``locale/``.
"""

# View names whose pages follow the chosen language.
VIEWS = frozenset({"accounts:login", "accounts:login_sent", "accounts:verify"})

# The coverage test looks for unmarked texts in these templates and in everything they extend
# or include.
TEMPLATES = (
    "accounts/login.html",
    "accounts/login_invalid.html",
    "accounts/login_sent.html",
)
# Reached from TEMPLATES, but never shown in another language yet.
TEMPLATES_LATER = frozenset({"_sidebar.html"})

# Python files, or parts of them ("path.py::Name"), whose texts reach these pages. A line that
# ends in "# not translated" is skipped.
PYTHON = ("core/views/auth.py",)

# The same for scripts, with "// not translated".
SCRIPTS = ("static/js/form_checks.js", "static/js/nav.js")
