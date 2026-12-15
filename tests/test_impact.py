"""The test selector (tests/impact.py, tests/impact_plugin.py): pure rules, no database."""

import os
import subprocess
import sys
import textwrap
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests import impact
from tests.impact_plugin import Selector

SOURCE = textwrap.dedent(
    '''\
    """Doc."""
    import os

    LIMIT = 3


    def plain(x):
        return x + LIMIT


    @decorate
    def decorated():
        def inner():
            return 1

        return inner()


    class Form:
        fields = ["a"]

        def clean(self):
            return os.sep
    '''
)


def lines_of(source, text):
    """Line numbers (1-based) of the lines containing ``text``."""
    return {n for n, line in enumerate(source.splitlines(), 1) if text in line}


def change(old, new, old_text=(), new_text=()):
    old_lines = set().union(*(lines_of(old, t) for t in old_text)) if old_text else set()
    new_lines = set().union(*(lines_of(new, t) for t in new_text)) if new_text else set()
    return impact.python_change(old, new, old_lines, new_lines)


# -- reading Python source ----------------------------------------------------------------------


def test_lines_map_to_innermost_function_with_decorators_and_signature():
    index = impact.ModuleIndex(SOURCE)
    assert index.function_at(next(iter(lines_of(SOURCE, "@decorate")))) == "decorated"
    assert index.function_at(next(iter(lines_of(SOURCE, "def inner")))) == "decorated.inner"
    assert index.function_at(next(iter(lines_of(SOURCE, "return 1")))) == "decorated.inner"
    assert index.function_at(next(iter(lines_of(SOURCE, "return os.sep")))) == "Form.clean"
    assert index.function_at(next(iter(lines_of(SOURCE, "fields =")))) == impact.MODULE
    assert index.function_at(next(iter(lines_of(SOURCE, "LIMIT = 3")))) == impact.MODULE


def test_recording_counts_only_function_bodies():
    # The def line runs at import time; it must not tie the importing test to the function.
    index = impact.ModuleIndex(SOURCE)
    assert index.body_function_at(next(iter(lines_of(SOURCE, "def plain")))) == impact.MODULE
    assert index.body_function_at(next(iter(lines_of(SOURCE, "return x")))) == "plain"
    assert index.body_function_at(next(iter(lines_of(SOURCE, "def inner")))) == "decorated"


def test_body_change_names_the_function():
    new = SOURCE.replace("return x + LIMIT", "return x - LIMIT")
    result = change(SOURCE, new, ["return x + LIMIT"], ["return x - LIMIT"])
    assert result.functions == {"plain"}
    assert result.level is None


def test_decorator_change_names_the_function():
    new = SOURCE.replace("@decorate", "@other")
    result = change(SOURCE, new, ["@decorate"], ["@other"])
    assert result.functions == {"decorated"}
    assert result.level is None


def test_import_change_selects_the_whole_file_only_when_it_rebinds_a_name():
    # An added name is used by changed code alone (judged by its function); a name that now
    # means something else reaches every test that ran the file, but not its importers.
    new = SOURCE.replace("import os", "import os, sys")
    assert change(SOURCE, new, ["import os"], ["import os, sys"]).level is None
    new = SOURCE.replace("import os", "import posixpath as os")
    assert change(SOURCE, new, ["import os"], ["import posixpath"]).level == "imports"


def test_constant_or_class_body_change_reaches_importers():
    new = SOURCE.replace("LIMIT = 3", "LIMIT = 4")
    assert change(SOURCE, new, ["LIMIT = 3"], ["LIMIT = 4"]).level == "module"
    new = SOURCE.replace('fields = ["a"]', 'fields = ["b"]')
    assert change(SOURCE, new, ["fields ="], ["fields ="]).level == "module"


def test_change_in_a_file_with_a_memoised_function_selects_the_whole_file():
    # The first test to call a cached function is the only one that ran its body.
    source = (
        "from functools import cache\n\n\n@cache\ndef load():\n    return parse()\n\n\n"
        "def parse():\n    return 1\n"
    )
    result = change(source, source.replace("return 1", "return 2"), ["return 1"], ["return 2"])
    assert (result.functions, result.level) == ({"parse"}, "imports")
    plain = source.replace("@cache\n", "")
    result = change(plain, plain.replace("return 1", "return 2"), ["return 1"], ["return 2"])
    assert (result.functions, result.level) == ({"parse"}, None)


def test_comment_and_blank_lines_change_nothing():
    new = SOURCE.replace("LIMIT = 3\n", "LIMIT = 3\n# a note\n")
    result = change(SOURCE, new, [], ["# a note"])
    assert (result.functions, result.level) == (set(), None)


def test_docstring_change_changes_nothing():
    # A reworded module docstring must not pull in every test of every importing file.
    source = '"""Old words."""\n\nLIMIT = 3\n\n\ndef plain():\n    """Old."""\n    return LIMIT\n'
    new = source.replace("Old words.", "New words,\nover two lines.").replace("Old.", "New.")
    result = change(source, new, ["Old words.", "Old."], ["New words,", "over two", "New."])
    assert (result.functions, result.level) == (set(), None)


def test_new_plain_function_is_inert_but_decorated_one_is_not():
    added = "\n\ndef helper():\n    return 2\n"
    result = change(SOURCE, SOURCE + added, [], ["def helper", "return 2"])
    assert (result.functions, result.level) == (set(), None)
    added = "\n\n@receiver(signal)\ndef handler():\n    return 2\n"
    assert change(SOURCE, SOURCE + added, [], ["@receiver", "def handler", "return 2"]).level == (
        "module"
    )


def test_new_function_reusing_an_old_name_counts_as_a_change_of_that_name():
    added = "\n\ndef plain(x):\n    return 0\n"
    assert change(SOURCE, SOURCE + added, [], ["return 0"]).functions == {"plain"}
    added = "\n\nclass LIMIT:\n    pass\n"
    assert change(SOURCE, SOURCE + added, [], ["class LIMIT", "pass"]).level == "module"


def test_new_method_in_an_existing_class_changes_the_module():
    # Django calls clean_<field> by name: adding one changes behaviour with no other edit.
    new = SOURCE + "\n    def clean_a(self):\n        return 1\n"
    assert change(SOURCE, new, [], ["def clean_a"]).level == "module"


def test_new_inner_function_changes_its_parent():
    new = SOURCE.replace("    return inner()", "    def more():\n        return 3\n")
    assert new != SOURCE
    result = change(SOURCE, new, [], ["def more", "return 3"])
    assert result.functions == {"decorated"}


def test_deleted_function_is_named_and_unparsable_file_is_whole_module():
    new = SOURCE.replace("def plain(x):\n    return x + LIMIT\n", "")
    assert change(SOURCE, new, ["def plain", "return x + LIMIT"], []).functions == {"plain"}
    assert change(SOURCE, "def broken(:\n", [], ["def broken"]).level == "module"


def test_module_names_and_imports():
    assert impact.module_name("core/views/__init__.py") == "core.views"
    assert impact.module_name("core/views/team.py") == "core.views.team"
    found = impact.imported_modules(
        "core/views/team.py",
        "from . import forms\nfrom ..services import plan\nimport soccer.x\n"
        "def f():\n    from core.tests.factories import UserFactory\n",
    )
    assert {
        "core.views.forms",
        "core.services",
        "core.services.plan",
        "soccer",
        "soccer.x",
    } <= found
    assert "core.tests.factories" in found


# -- the map ------------------------------------------------------------------------------------


def test_ids_round_trip_as_gaps():
    assert impact.encode_ids([7, 2, 3]) == [2, 1, 4]
    assert impact.decode_ids(impact.encode_ids([7, 2, 3])) == [2, 3, 7]


def make_map(tmp_path, **overrides):
    tests = ["a/tests/test_a.py::test_one", "a/tests/test_a.py::test_two", "b/tests/test_b.py::t"]
    fields = {
        "commit": "abc",
        "tests": tests,
        "code": {
            "a/logic.py::plain": {tests[0]},
            "a/logic.py::other": {tests[1]},
            "a/views.py::show": {tests[2]},
            "a/boot.py::setup": {tests[1]},
        },
        "templates": {"a/page.html": {tests[2]}},
        "failed": set(),
        "sweeps": {tests[1]},
        "outside": {"a/boot.py::setup"},
        "dirty": False,
    }
    fields.update(overrides)
    path = tmp_path / "map.json.gz"
    impact.write_map(path, **fields)
    return impact.ImpactMap.load(path), tests


def test_map_round_trip(tmp_path):
    loaded, tests = make_map(tmp_path)
    assert loaded.commit == "abc"
    assert loaded.tests_for_key("a/logic.py::plain") == {tests[0]}
    assert loaded.tests_for_file("a/logic.py") == {tests[0], tests[1]}
    assert loaded.tests_for_template("a/page.html") == {tests[2]}
    assert loaded.tests_for_template("unknown.html") is None


# -- deciding -----------------------------------------------------------------------------------

LOGIC_OLD = "def plain():\n    return 1\n\n\ndef other():\n    return 2\n"
RULES = impact.Rules(
    [
        impact.Rule(paths=["**/models.py"], run="all", why="schema"),
        impact.Rule(paths=["docs/**"], run="none"),
        impact.Rule(paths=["static/**"], tests=["a/tests/test_js.py"], mentions=True),
    ]
)


def decide(tmp_path, *changes, rules=RULES, **kwargs):
    loaded, tests = make_map(tmp_path, **kwargs.pop("map", {}))
    return impact.decide(list(changes), loaded, rules, **kwargs), tests


def test_changed_function_selects_the_tests_that_ran_it(tmp_path):
    new = LOGIC_OLD.replace("return 1", "return 3")
    sel, tests = decide(tmp_path, impact.FileChange("a/logic.py", LOGIC_OLD, new, {2}, {2}))
    assert (sel.full, sel.ids, sel.files) == (False, {tests[0]}, set())


def test_module_level_change_selects_the_file_and_its_importers(tmp_path):
    old = "X = 1\n" + LOGIC_OLD
    new = "X = 2\n" + LOGIC_OLD
    sel, tests = decide(
        tmp_path,
        impact.FileChange("a/logic.py", old, new, {1}, {1}),
        sources={"a/views.py": "from a import logic\n", "a/logic.py": new},
    )
    assert sel.ids == set(tests)


def test_function_run_at_import_time_counts_as_module_level(tmp_path):
    old = "def setup():\n    return 1\n"
    new = "def setup():\n    return 2\n"
    sel, tests = decide(
        tmp_path,
        impact.FileChange("a/boot.py", old, new, {2}, {2}),
        sources={"a/views.py": "import a.boot\n"},
    )
    assert sel.ids == {tests[1], tests[2]}


def test_function_no_test_ran_selects_the_whole_file(tmp_path):
    old = LOGIC_OLD + "\n\ndef unused():\n    return 9\n"
    new = old.replace("return 9", "return 8")
    sel, tests = decide(tmp_path, impact.FileChange("a/logic.py", old, new, {10}, {10}))
    assert sel.ids == {tests[0], tests[1]}


def test_templates_select_the_tests_that_rendered_them(tmp_path):
    sel, tests = decide(tmp_path, impact.FileChange("a/templates/a/page.html", new_source=""))
    assert sel.ids == {tests[2]}
    sel, _ = decide(
        tmp_path,
        impact.FileChange("templates/a/new.html", new_source=""),
        test_files={"a/tests/test_new.py": "assert 'a/new.html'", "a/tests/test_a.py": ""},
    )
    assert (sel.ids, sel.files) == (set(), {"a/tests/test_new.py"})


def test_changed_test_file_runs_whole(tmp_path):
    new = "def test_one():\n    assert 2\n"
    sel, _ = decide(
        tmp_path, impact.FileChange("a/tests/test_a.py", "def test_one():\n    assert 1\n", new)
    )
    assert "a/tests/test_a.py" in sel.files and not sel.full


def test_rules_force_everything_skip_or_list_tests(tmp_path):
    sel, _ = decide(tmp_path, impact.FileChange("a/models.py", "", "x = 1\n", set(), {1}))
    assert sel.full and "a/models.py" in sel.full_reason
    sel, _ = decide(tmp_path, impact.FileChange("docs/x.md", new_source=""))
    assert (sel.full, sel.ids, sel.files) == (False, set(), set())
    sel, _ = decide(
        tmp_path,
        impact.FileChange("static/js/app.js", new_source=""),
        test_files={"b/tests/test_b.py": "load('app.js')", "a/tests/test_a.py": "nothing"},
    )
    assert sel.files == {"a/tests/test_js.py", "b/tests/test_b.py"}


def test_rule_naming_code_that_no_mapped_test_ran_runs_everything(tmp_path):
    data = impact.FileChange("a/data/x.json", new_source="{}")
    rules = impact.Rules([impact.Rule(paths=["a/data/**"], code=["a/logic.py"])])
    sel, tests = decide(tmp_path, data, rules=rules)
    assert (sel.full, sel.ids) == (False, {tests[0], tests[1]})
    rules = impact.Rules([impact.Rule(paths=["a/data/**"], code=["a/moved_away.py"])])
    sel, _ = decide(tmp_path, data, rules=rules)
    assert sel.full and "a/moved_away.py" in sel.full_reason


def test_unknown_file_without_rule_runs_everything(tmp_path):
    sel, _ = decide(tmp_path, impact.FileChange("data/seed.csv", new_source=""))
    assert sel.full
    sel, _ = decide(
        tmp_path, impact.FileChange("data/seed.csv", new_source=""), rules=impact.Rules([], "none")
    )
    assert not sel.full


def test_tests_that_failed_while_recording_always_run(tmp_path):
    sel, tests = decide(tmp_path, map={"failed": {"b/tests/test_b.py::t"}})
    assert sel.ids == {tests[2]}


def test_shipped_rules_parse_and_cover_the_safety_files():
    rules = impact.Rules.load(Path(__file__).resolve().parent / "impact_rules.toml")
    for path in ["conftest.py", "core/conftest.py", "uv.lock", "core/models.py", "soccer/urls.py"]:
        assert rules.first(path).run == "all", path
    assert rules.first("core/migrations/0001_initial.py").run == "all"
    for path in ["inspection/models.py", "inspection/migrations/0001_initial.py"]:
        assert rules.first(path).run == "all", path
    for path in ["inspection/tests/inspection_form.cjs", "documents/tests/js/portal_form.cjs"]:
        assert rules.first(path).mentions, path
    assert rules.first("inspection/library/rcj-templates.json") is None  # no rule: runs everything
    assert rules.first("docs/deploy.md").run == "none"
    assert rules.first("core/views/team.py") is None
    assert rules.unmatched == "all"


# -- small helpers ------------------------------------------------------------------------------


def test_parse_diff_reads_old_and_new_lines():
    text = textwrap.dedent(
        """\
        diff --git a/x.py b/x.py
        --- a/x.py
        +++ b/x.py
        @@ -3,2 +3 @@ def f():
        @@ -10,0 +10,2 @@
        diff --git a/new.html b/new.html
        new file mode 100644
        """
    )
    assert impact.parse_diff(text) == {"x.py": ({3, 4}, {3, 10, 11}), "new.html": (set(), set())}


def test_template_names_and_test_files():
    assert impact.template_name("soccer/templates/soccer/x.html") == "soccer/x.html"
    assert impact.template_name("templates/base.html") == "base.html"
    assert impact.template_name("soccer/views.py") is None
    assert impact.is_test_file("core/tests/test_x.py") and not impact.is_test_file(
        "tests/helpers.py"
    )


def test_prefix_matching_of_files_folders_and_ids():
    nodeid = "core/tests/test_x.py::TestA::test_b[1]"
    for prefix in ["core/tests/test_x.py", "core/tests/", "./core", "core/tests/test_x.py::TestA"]:
        assert impact.matches_prefix(nodeid, [prefix]), prefix
    assert impact.matches_prefix(nodeid, ["core/tests/test_x.py::TestA::test_b"])
    assert not impact.matches_prefix(nodeid, ["core/tests/test_x"])
    assert not impact.matches_prefix(nodeid, ["core/tests/test_x.py::TestAB"])


def test_extra_file_lists_ids_and_keywords(tmp_path):
    extra = tmp_path / "extra.txt"
    extra.write_text("# comment\ncore/tests/test_x.py  # why\n-k matrix and not slow\n\n")
    assert impact.read_extra(extra) == (["core/tests/test_x.py"], ["matrix and not slow"])
    assert impact.read_extra(tmp_path / "missing.txt") == ([], [])


def test_selector_keeps_unknown_selected_and_listed_tests():
    data = {
        "full": False,
        "known": ["a.py::t1", "a.py::t2", "b.py::t3"],
        "ids": ["a.py::t1"],
        "files": ["b.py"],
        "also_k": [],
        "summary": [],
    }
    selector = Selector(None, data)
    kept = [n for n in ["a.py::t1", "a.py::t2", "b.py::t3", "c.py::new"] if selector.keep(item(n))]
    assert kept == ["a.py::t1", "b.py::t3", "c.py::new"]
    selector = Selector(None, data | {"full": True})
    assert selector.keep(item("a.py::t2"))


def item(nodeid):
    return SimpleNamespace(nodeid=nodeid)


# -- end to end with git ------------------------------------------------------------------------


def git(root, *args):
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=root,
        check=True,
        capture_output=True,
    )


@pytest.fixture
def repo(tmp_path):
    git(tmp_path, "init", "-q")
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "logic.py").write_text(LOGIC_OLD)
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "start")
    return tmp_path


def test_select_compares_the_working_tree_with_the_map_commit(repo):
    commit = impact.head_commit(repo)
    make_map(repo / ".impact", commit=commit)
    (repo / "a" / "logic.py").write_text(LOGIC_OLD.replace("return 2", "return 5"))
    (repo / "a" / "test_new.py").write_text("def test_new():\n    pass\n")
    sel = impact.select(repo, repo / ".impact" / "map.json.gz", also=["x/test_y.py"])
    assert not sel.full
    assert sel.ids == {"a/tests/test_a.py::test_two"}
    assert sel.files == {"a/test_new.py", "x/test_y.py"}
    assert "progress signal" in sel.summary[-1]
    assert (repo / impact.WHY_FILE).exists()


def test_select_runs_everything_without_a_usable_map(repo):
    sel = impact.select(repo, repo / "missing.json.gz")
    assert sel.full and "no map" in sel.summary[0]
    make_map(repo / ".impact", commit="0" * 40)
    sel = impact.select(repo, repo / ".impact" / "map.json.gz")
    assert sel.full and "not in this clone" in sel.summary[0]


def test_recording_credits_a_module_scoped_fixture_to_every_test_that_uses_it(tmp_path):
    (tmp_path / "helper.py").write_text("def load():\n    return 1\n")
    (tmp_path / "test_m.py").write_text(
        textwrap.dedent(
            """\
            import pytest
            import helper

            @pytest.fixture(scope="module")
            def loaded():
                return helper.load()

            def test_one(loaded):
                assert loaded == 1

            def test_two(loaded):
                assert loaded == 1

            def test_three():
                assert True
            """
        )
    )
    root = Path(__file__).resolve().parent.parent
    done = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            "-p",
            "no:django",
            "-p",
            "tests.impact_plugin",
            "--impact-record",
            "--impact-map",
            "map.json.gz",
            "--impact-commit",
            "abc",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        env={**os.environ, "PYTHONPATH": f"{root}{os.pathsep}{tmp_path}"},
    )
    assert done.returncode == 0, done.stdout[-500:] + done.stderr[-500:]
    loaded = impact.ImpactMap.load(tmp_path / "map.json.gz")
    assert loaded.tests_for_key("helper.py::load") == {"test_m.py::test_one", "test_m.py::test_two"}


def test_function_called_at_start_up_counts_as_module_level(tmp_path):
    new = LOGIC_OLD.replace("return 1", "return 3")
    apps = "class Config:\n    def ready(self):\n        plain()\n"
    sources = {"a/apps.py": apps, "a/views.py": "from a import logic\n"}
    sel, tests = decide(
        tmp_path, impact.FileChange("a/logic.py", LOGIC_OLD, new, {2}, {2}), sources=sources
    )
    assert sel.ids == set(tests)  # the importer's tests too, not only those that ran `plain`
    sel, tests = decide(
        tmp_path,
        impact.FileChange("a/logic.py", LOGIC_OLD, new, {2}, {2}),
        sources={"a/views.py": "from a import logic\n"},
    )
    assert sel.ids == {tests[0]}


def run_script(tmp_path, base_files):
    """impact-run.sh in a repo whose base commit has `base_files` and no plugin; the commit on
    top adds the plugin through conftest.py. Returns the finished run and the base commit."""
    real = Path(__file__).resolve().parent.parent
    repo, bin_dir = tmp_path / "repo", tmp_path / "bin"
    repo.mkdir()
    bin_dir.mkdir()
    (bin_dir / "uv").write_text(
        f'#!/bin/sh\nshift 3  # run -q python\nexec {sys.executable} "$@"\n'
    )
    (bin_dir / "uv").chmod(0o755)
    git(repo, "init", "-q")
    for name, text in base_files.items():
        (repo / name).write_text(text)
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "base")
    base = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True, check=True
    ).stdout.strip()
    (repo / "tests").mkdir()
    for name in ("impact.py", "impact_plugin.py", "impact_rules.toml"):
        (repo / "tests" / name).write_text((real / "tests" / name).read_text())
    (repo / "conftest.py").write_text('pytest_plugins = ["tests.impact_plugin"]\n')
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "add the plugin")
    env = {k: v for k, v in os.environ.items() if k not in ("DJANGO_SETTINGS_MODULE", "PYTHONPATH")}
    env |= {
        "PATH": f"{bin_dir}{os.pathsep}{env['PATH']}",
        "IMPACT_CACHE": str(tmp_path / "cache"),
        "IMPACT_WORKERS": "1",
        "IMPACT_WAIT": "0",  # the pytest running this test is one
    }
    done = subprocess.run(
        ["bash", str(real / "scripts" / "impact-run.sh"), base],
        cwd=repo,
        capture_output=True,
        text=True,
        env=env,
    )
    return done, base


TEST_X = {"test_x.py": "def test_x():\n    pass\n"}


def test_script_records_a_base_that_predates_the_plugin(tmp_path):
    # The checkout has the plugin (in conftest.py), the base it records at does not: the
    # recording needs `-p impact_plugin` all the same.
    done, base = run_script(tmp_path, TEST_X)
    assert done.returncode == 0, done.stdout[-800:] + done.stderr[-800:]
    recorded = impact.ImpactMap.load(tmp_path / "cache" / "maps" / f"{base}.json.gz")
    assert recorded.tests == ["test_x.py::test_x"]
    assert "1 passed" in done.stdout


def test_script_rejects_a_recording_that_pytest_failed(tmp_path):
    # The plugin writes the map even when the session ends in an error; pytest's exit status
    # tells the script not to keep it.
    conftest = "def pytest_sessionfinish(session):\n    session.exitstatus = 3\n"
    done, base = run_script(tmp_path, TEST_X | {"conftest.py": conftest})
    assert done.returncode == 2
    assert "recording failed (exit 3)" in done.stderr
    assert not (tmp_path / "cache" / "maps" / f"{base}.json.gz").exists()
