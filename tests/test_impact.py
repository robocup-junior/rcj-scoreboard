"""The test selector (tests/impact.py, tests/impact_plugin.py): pure rules, no database."""

import gzip
import json
import os
import shutil
import signal
import subprocess
import sys
import textwrap
import time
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
    assert (result.functions, result.decorated) == ({"decorated"}, {"decorated"})
    assert result.level is None
    new = SOURCE.replace("return x + LIMIT", "return x - LIMIT")
    assert not change(SOURCE, new, ["return x + LIMIT"], ["return x - LIMIT"]).decorated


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


def test_decorator_change_runs_the_files_of_the_tests_that_ran_the_function(tmp_path):
    # A test the old decorator turned away never reached the body, so the map does not tie
    # it to the function; it sits in a file with a test that did.
    old = "@require_safe\ndef show():\n    return 1\n"
    new = "def show():\n    return 1\n"
    refused = "b/tests/test_b.py::test_post_is_refused"
    _, tests = make_map(tmp_path)
    sel, _ = decide(
        tmp_path,
        impact.FileChange("a/views.py", old, new, {1}, set()),
        map={"tests": [*tests, refused]},
    )
    assert sel.files == {"b/tests/test_b.py"}
    assert impact.matches_prefix(refused, sel.files)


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


def test_static_change_reaches_the_python_test_that_runs_its_node_script(tmp_path):
    sel, _ = decide(
        tmp_path,
        impact.FileChange("static/js/picklist.js", new_source=""),
        test_files={
            "core/tests/js/picklist_progressive.cjs": "require('static/js/picklist.js')",
            "core/tests/test_picklist_progressive.py": 'run_node("picklist_progressive.cjs")',
            "core/tests/test_other.py": "",
        },
    )
    assert "core/tests/test_picklist_progressive.py" in sel.files
    assert "core/tests/test_other.py" not in sel.files


def test_node_script_named_by_a_helper_module_reaches_the_tests_that_import_the_helper(tmp_path):
    # wizard_navigation.cjs is named only by a helper, which the wizard tests import (one of
    # them through another module).
    direct = "core/tests/test_wizard_api_save.py"
    indirect = "core/tests/test_wizard_confirmation_save.py"
    test_files = {
        "core/tests/js/wizard_navigation.cjs": "require('static/js/wizard.js')",
        direct: "from core.tests.wizard_navigation_save_helpers import run_wizard\n",
        indirect: "from core.tests import wizard_flow\n",
        "core/tests/test_other.py": "",
    }
    sources = {
        "core/tests/wizard_navigation_save_helpers.py": 'SCRIPT = "js/wizard_navigation.cjs"\n',
        "core/tests/wizard_flow.py": "from core.tests import wizard_navigation_save_helpers\n",
        **{f: text for f, text in test_files.items() if f.endswith(".py")},
    }
    sel, _ = decide(
        tmp_path,
        impact.FileChange("static/js/wizard.js", new_source=""),
        test_files=test_files,
        sources=sources,
    )
    assert {direct, indirect} <= sel.files
    assert "core/tests/test_other.py" not in sel.files
    sel, _ = decide(
        tmp_path,
        impact.FileChange("core/tests/js/wizard_navigation.cjs", new_source=""),
        rules=impact.Rules([impact.Rule(paths=["**/tests/js/**"], mentions=True)]),
        test_files=test_files,
        sources=sources,
    )
    assert sel.files == {direct, indirect}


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
    catigoal = rules.first("soccer/tests/fixtures/catigoal/RCJI25.json")
    assert catigoal.code == ["soccer/tests/catigoal_fixtures.py"]
    assert rules.first("docs/deploy.md").mentions
    assert rules.first("scripts/browser-tests.sh").mentions
    assert rules.first("scripts/impact-run.sh").tests == ["tests/test_impact.py"]
    assert rules.first("core/views/team.py") is None
    assert rules.unmatched == "all"


def test_a_doc_or_deploy_file_selects_the_tests_that_read_it(tmp_path):
    rules = impact.Rules.load(Path(__file__).resolve().parent / "impact_rules.toml")
    texts = {
        "a/tests/test_glossary.py": 'GLOSSARY = ROOT / "docs" / "GLOSSARY.md"\n',
        "a/tests/test_other.py": "def test_x():\n    pass\n",
    }
    sel, _ = decide(
        tmp_path,
        impact.FileChange("docs/GLOSSARY.md", new_source=""),
        rules=rules,
        test_files=texts,
    )
    assert (sel.full, sel.files) == (False, {"a/tests/test_glossary.py"})


def test_catigoal_payload_change_selects_the_tests_that_loaded_payloads(tmp_path):
    # The payloads are read by slug, so no test file names RCJI25.json.
    planner = "soccer/tests/test_catigoal_planner.py::test_plan"
    rules = impact.Rules.load(Path(__file__).resolve().parent / "impact_rules.toml")
    sel, _ = decide(
        tmp_path,
        impact.FileChange("soccer/tests/fixtures/catigoal/RCJI25.json", new_source="{}"),
        rules=rules,
        map={
            "tests": [planner],
            "code": {"soccer/tests/catigoal_fixtures.py::load_payload": {planner}},
            "templates": {},
        },
        test_files={"soccer/tests/test_catigoal_planner.py": "load_payload('RCJE26', 'matches')"},
    )
    assert (sel.full, sel.ids) == (False, {planner})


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
    raw = ":100644 100644 a b M\0x.py\0:000000 100644 0 c A\0new.html\0\0"
    assert impact.parse_diff(raw + text) == {
        "x.py": ({3, 4}, {3, 10, 11}),
        "new.html": (set(), set()),
    }
    with pytest.raises(ValueError):
        impact.parse_diff(raw + text.split("diff --git a/new.html")[0])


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
    selector = Selector(data)
    kept = [n for n in ["a.py::t1", "a.py::t2", "b.py::t3", "c.py::new"] if selector.keep(item(n))]
    assert kept == ["a.py::t1", "b.py::t3", "c.py::new"]
    selector = Selector(data | {"full": True})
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
def repo(tmp_path, monkeypatch):
    monkeypatch.delenv("IMPACT_DIR", raising=False)
    git(tmp_path, "init", "-q")
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "logic.py").write_text(LOGIC_OLD)
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "start")
    return tmp_path


def test_changes_use_git_paths_even_with_quotes_and_custom_prefixes(repo):
    name = 'a/á "notice"\t b/log\ric.py'
    path = repo / name
    path.parent.mkdir()
    path.write_text(LOGIC_OLD)
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "add quoted path")
    path.write_text(LOGIC_OLD.replace("return 2", "return 5"))
    new = "a/test_súbor.py"
    (repo / new).write_text("def test_one(): pass\n")
    changes = {c.path: c for c in impact.collect_changes(repo, "HEAD")}
    assert set(changes) == {name, new}
    assert changes[name].new_lines == changes[name].old_lines
    assert len(changes[name].new_lines) == 1


def test_select_compares_the_working_tree_with_the_map_commit(repo):
    git(repo, "config", "diff.noprefix", "true")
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
    assert sel.full and sel.no_map and "no map" in sel.summary[0]
    make_map(repo / ".impact", commit="0" * 40)
    sel = impact.select(repo, repo / ".impact" / "map.json.gz")
    assert sel.full and "not in this clone" in sel.summary[0]
    assert not sel.no_map  # a fetch fixes this one, not a new recording


def test_select_asks_for_a_new_recording_only_when_the_map_cannot_be_read(repo):
    make_map(repo / ".impact", commit=impact.head_commit(repo))
    path = repo / ".impact" / "map.json.gz"
    whole = path.read_bytes()
    path.write_bytes(whole[: len(whole) // 2])  # an interrupted copy
    sel = impact.select(repo, path)
    assert sel.full and sel.no_map and "cannot read" in sel.summary[0]
    data = json.loads(gzip.decompress(whole)) | {"python": "2.7"}
    path.write_bytes(gzip.compress(json.dumps(data).encode()))
    sel = impact.select(repo, path)
    assert sel.full and "Python 2.7" in sel.summary[0]
    assert not sel.no_map  # recorded again at the same base, it would be the same Python


def test_select_reads_the_worktree_extra_file_when_state_lives_elsewhere(repo, monkeypatch):
    # impact-run.sh keeps its state outside the worktree; extra.txt is still the worktree's.
    monkeypatch.setenv("IMPACT_DIR", str(repo.parent / "state"))
    make_map(repo / ".impact", commit=impact.head_commit(repo))
    (repo / ".impact" / "extra.txt").write_text("x/test_y.py\n-k matrix\n")
    sel = impact.select(repo, repo / ".impact" / "map.json.gz")
    assert "x/test_y.py" in sel.files
    assert sel.also_k == ["matrix"]


def record(tmp_path, test_source):
    """Record a map of ``test_m.py`` (which may import ``helper``) and load it."""
    (tmp_path / "helper.py").write_text("def load():\n    return 1\n")
    (tmp_path / "test_m.py").write_text(textwrap.dedent(test_source))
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
    return impact.ImpactMap.load(tmp_path / "map.json.gz")


def test_recording_credits_a_module_scoped_fixture_to_every_test_that_uses_it(tmp_path):
    loaded = record(
        tmp_path,
        """\
        from types import SimpleNamespace
        import pytest
        from django.test.signals import template_rendered
        import helper

        @pytest.fixture(scope="module")
        def loaded():
            template_rendered.send(sender=None, template=SimpleNamespace(name="notice.html"))
            return helper.load()

        def test_one(loaded):
            assert loaded == 1

        def test_two(loaded):
            assert loaded == 1

        def test_dynamic(request):
            assert request.getfixturevalue("loaded") == 1

        def test_three():
            assert True
        """,
    )
    users = {"test_m.py::test_one", "test_m.py::test_two", "test_m.py::test_dynamic"}
    assert loaded.tests_for_key("helper.py::load") == users
    assert loaded.tests_for_template("notice.html") == users


def test_test_skipped_while_recording_stays_unknown_and_runs(tmp_path):
    # Skipped on SQLite, it may run on PostgreSQL: the map knows nothing of its code.
    loaded = record(
        tmp_path,
        """\
        from types import SimpleNamespace

        import pytest
        from django.test.signals import template_rendered
        import helper

        def render(name):  # what Django's test instrumentation sends for each template
            template_rendered.send(sender=None, template=SimpleNamespace(name=name), context={})

        def test_runs():
            render("page.html")
            assert helper.load() == 1

        @pytest.mark.skip(reason="PostgreSQL only")
        def test_skipped():
            assert helper.load() == 1

        def test_renders_then_skips():  # as the node tests do without node
            render("page.html")
            pytest.skip("no node")

        @pytest.mark.xfail(reason="known")
        def test_xfail():
            assert False
        """,
    )
    assert "test_m.py::test_skipped" not in loaded.tests
    assert "test_m.py::test_renders_then_skips" not in loaded.tests
    assert loaded.tests_for_template("page.html") == {"test_m.py::test_runs"}
    assert "test_m.py::test_xfail" in loaded.tests
    data = {"full": False, "known": loaded.tests, "ids": [], "files": [], "also_k": []}
    selector = Selector(data | {"summary": []})  # nothing selected: only unknown tests run
    assert selector.keep(item("test_m.py::test_skipped"))
    assert not selector.keep(item("test_m.py::test_runs"))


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


REAL = Path(__file__).resolve().parent.parent
SCRIPT = REAL / "scripts" / "impact-run.sh"
TOOL_FILES = ("impact.py", "impact_plugin.py", "impact_rules.toml")


def script_repo(tmp_path, base_files, uv=None):
    """A repo whose base commit has `base_files` (paths may name folders), so no plugin unless
    they bring one; the commit on top adds this plugin through conftest.py. `uv` is the fake
    uv's body (default: run the python command). Returns the repo, the base commit and the
    environment for impact-run.sh."""
    repo, bin_dir = tmp_path / "repo", tmp_path / "bin"
    repo.mkdir()
    bin_dir.mkdir()
    uv = uv or f'shift 3  # run -q python\nexec {sys.executable} "$@"\n'
    (bin_dir / "uv").write_text(f"#!/bin/sh\n{uv}")
    (bin_dir / "uv").chmod(0o755)
    git(repo, "init", "-q")
    for name, text in base_files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text)
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "base")
    base = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True, check=True
    ).stdout.strip()
    (repo / "tests").mkdir(exist_ok=True)
    for name in TOOL_FILES:
        (repo / "tests" / name).write_text((REAL / "tests" / name).read_text())
    (repo / "conftest.py").write_text('pytest_plugins = ["tests.impact_plugin"]\n')
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "add the plugin")
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("DJANGO_SETTINGS_MODULE", "PYTHONPATH", "DATABASE_URL")
    }
    env |= {
        "PATH": f"{bin_dir}{os.pathsep}{env['PATH']}",
        "DATABASE_URL": "postgres://impact-test/db",  # the recording refuses SQLite; nothing connects
        "IMPACT_CACHE": "../cache",
        "IMPACT_WORKERS": "1",
        "IMPACT_WAIT": "0",  # the pytest running this test is one
        "IMPACT_TEST": str(tmp_path),  # for the fake uv
    }
    return repo, base, env


def run_script(tmp_path, base_files):
    """impact-run.sh on `script_repo`; returns the finished run and the base commit."""
    repo, base, env = script_repo(tmp_path, base_files)
    done = subprocess.run(
        ["bash", str(SCRIPT), base], cwd=repo, capture_output=True, text=True, env=env
    )
    return done, base


def wait_for(condition, timeout=30):
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.05)


TEST_X = {"test_x.py": "def test_x():\n    pass\n"}

# Each script test below starts a nested pytest (2-3 s); they check the dev-side tool, not the app, so
# only the happy path (records_a_base_that_predates_the_plugin) and the cheap refusals run per push.


def test_script_records_a_base_that_predates_the_plugin(tmp_path):
    # The checkout has the plugin (in conftest.py), the base it records at does not: the
    # recording needs `-p impact_plugin` all the same.
    done, base = run_script(
        tmp_path,
        {
            "test_x.py": "import os\ndef test_x():\n    assert os.getenv('PYTEST_XDIST_WORKER_COUNT') == '1'\n"
        },
    )
    assert done.returncode == 0, done.stdout[-800:] + done.stderr[-800:]
    assert "1 passed" in (tmp_path / "cache" / "maps" / f"{base}.log").read_text()
    recorded = impact.ImpactMap.load(tmp_path / "cache" / "maps" / f"{base}.json.gz")
    assert recorded.tests == ["test_x.py::test_x"]
    assert "1 passed" in done.stdout
    # The plugin prints the summary when the session starts; the script must not print it too.
    assert (done.stdout + done.stderr).count("impact: details in") == 1


@pytest.mark.sweep
def test_script_rejects_a_recording_that_pytest_failed(tmp_path):
    # The plugin writes the map even when the session ends in an error; pytest's exit status
    # tells the script not to keep it.
    conftest = "def pytest_sessionfinish(session):\n    session.exitstatus = 3\n"
    done, base = run_script(tmp_path, TEST_X | {"conftest.py": conftest})
    assert done.returncode == 2
    assert "recording failed (exit 3)" in done.stderr
    assert not (tmp_path / "cache" / "maps" / f"{base}.json.gz").exists()


@pytest.mark.parametrize("env_file", [None, "DATABASE_URL=sqlite:///db.sqlite3\n"])
def test_script_refuses_to_record_without_postgres(tmp_path, env_file):
    repo, base, env = script_repo(tmp_path, TEST_X)
    if env_file:
        (repo / ".env").write_text(env_file)
    del env["DATABASE_URL"]
    done = subprocess.run(
        ["bash", str(SCRIPT), base], cwd=repo, capture_output=True, text=True, env=env
    )
    assert done.returncode == 2
    assert "needs PostgreSQL" in done.stderr
    assert not (tmp_path / "cache" / "maps" / f"{base}.json.gz").exists()


@pytest.mark.sweep
def test_script_takes_the_recording_database_from_the_checkout_s_env_file(tmp_path):
    repo, base, env = script_repo(tmp_path, TEST_X)
    (repo / ".env").write_text('DATABASE_URL="postgres://from-env-file/db"\n')
    del env["DATABASE_URL"]
    done = subprocess.run(
        ["bash", str(SCRIPT), base], cwd=repo, capture_output=True, text=True, env=env
    )
    assert done.returncode == 0, done.stderr[-800:]


@pytest.mark.sweep
def test_script_does_not_keep_a_map_where_most_tests_failed(tmp_path):
    # A broken set-up (every test erroring on the database) would make each later run select all.
    done, base = run_script(tmp_path, {"test_x.py": "def test_x():\n    assert False\n"})
    assert done.returncode == 2
    assert "most tests failed while recording" in done.stderr
    assert not (tmp_path / "cache" / "maps" / f"{base}.json.gz").exists()


@pytest.mark.sweep
def test_script_records_with_its_own_tool_when_the_base_has_an_older_one(tmp_path):
    # The base registers its own plugin, which writes an older map version: recorded with that
    # copy, the map would be one the selection cannot read.
    source = (REAL / "tests" / "impact.py").read_text()
    older = source.replace(
        f"MAP_VERSION = {impact.MAP_VERSION}\n", f"MAP_VERSION = {impact.MAP_VERSION - 1}\n"
    )
    assert older != source
    base_files = {f"tests/{name}": (REAL / "tests" / name).read_text() for name in TOOL_FILES}
    base_files |= TEST_X | {
        "tests/__init__.py": "",
        "tests/impact.py": older,
        # Not quite the checkout's: a conftest.py change runs everything, so test_x runs.
        "conftest.py": 'pytest_plugins = ("tests.impact_plugin",)\n',
    }
    done, base = run_script(tmp_path, base_files)
    assert done.returncode == 0, done.stdout[-800:] + done.stderr[-800:]
    recorded = impact.ImpactMap.load(tmp_path / "cache" / "maps" / f"{base}.json.gz")
    assert recorded.tests == ["test_x.py::test_x"]


@pytest.mark.sweep
def test_script_records_again_over_a_cached_map_it_cannot_use(tmp_path):
    repo, base, env = script_repo(tmp_path, TEST_X)
    cached = tmp_path / "cache" / "maps" / f"{base}.json.gz"
    cached.parent.mkdir(parents=True)
    cached.write_bytes(gzip.compress(json.dumps({"version": impact.MAP_VERSION - 1}).encode()))
    done = subprocess.run(
        ["bash", str(SCRIPT), base], cwd=repo, capture_output=True, text=True, env=env
    )
    assert done.returncode == 0, done.stdout[-800:] + done.stderr[-800:]
    assert impact.ImpactMap.load(cached).tests == ["test_x.py::test_x"]


@pytest.mark.sweep
def test_script_runs_everything_when_the_new_recording_is_unusable_too(tmp_path):
    uv = (  # the recording writes a map no version can read; other uv calls run python
        'case "$*" in *--impact-record*)\n  for a; do case "$a" in --impact-map=*)\n'
        '    echo garbage >"${a#--impact-map=}" ;; esac; done\n  exit 0 ;;\nesac\n'
        f'shift 3\nexec {sys.executable} "$@"\n'
    )
    repo, base, env = script_repo(tmp_path, TEST_X, uv=uv)
    done = subprocess.run(
        ["bash", str(SCRIPT), base], cwd=repo, capture_output=True, text=True, env=env
    )
    assert done.returncode == 0, done.stdout[-800:] + done.stderr[-800:]
    assert "cannot use the map just recorded" in done.stderr
    assert "1 passed" in done.stdout


HELD_UV = (  # a recording runs until the test releases it; other uv calls run python
    'case "$*" in *--impact-record*)\n  touch "$IMPACT_TEST/started"\n'
    '  while [ ! -e "$IMPACT_TEST/release" ]; do sleep 0.1; done\n  exit 1 ;;\nesac\n'
    f'shift 3\nexec {sys.executable} "$@"\n'
)


@pytest.mark.sweep
def test_script_waiting_for_the_lock_leaves_the_running_tool_files_alone(tmp_path):
    # Two checkouts share the cache: the second run must not swap the files the first imports.
    repo, base, env = script_repo(tmp_path, TEST_X, uv=HELD_UV)
    other = tmp_path / "other"
    (other / "scripts").mkdir(parents=True)
    (other / "tests").mkdir()
    shutil.copy(SCRIPT, other / "scripts")
    for name in TOOL_FILES:
        (other / "tests" / name).write_text("# another checkout's version\n")
    quiet = {"cwd": repo, "env": env, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    runs = [subprocess.Popen(["bash", str(SCRIPT), base], **quiet)]
    try:
        wait_for((tmp_path / "started").exists)  # the first run holds the lock, recording
        log = tmp_path / "second.log"
        with log.open("w") as err:
            runs.append(
                subprocess.Popen(
                    ["bash", other / "scripts" / "impact-run.sh", base], **(quiet | {"stderr": err})
                )
            )
            wait_for(lambda: "waiting for the cache lock" in log.read_text())
        for name in TOOL_FILES:
            copied = (tmp_path / "cache" / "tool" / name).read_text()
            assert copied == (REAL / "tests" / name).read_text(), name
    finally:
        (tmp_path / "release").touch()
        for run in runs:
            run.wait(timeout=60)


@pytest.mark.sweep
def test_script_stopped_while_recording_removes_its_worktree(tmp_path):
    repo, base, env = script_repo(tmp_path, TEST_X, uv=HELD_UV)
    (tmp_path / "tmp").mkdir()
    env["TMPDIR"] = str(tmp_path / "tmp")
    run = subprocess.Popen(
        ["bash", str(SCRIPT), base],
        cwd=repo,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        wait_for((tmp_path / "started").exists)
        os.killpg(run.pid, signal.SIGTERM)  # what Ctrl-C does, minus an ignored SIGINT
        run.wait(timeout=30)
    finally:
        if run.poll() is None:
            os.killpg(run.pid, signal.SIGKILL)
            run.wait()
    listed = subprocess.run(
        ["git", "worktree", "list"], cwd=repo, capture_output=True, text=True, check=True
    ).stdout
    assert "impact-record" not in listed
    assert not list((tmp_path / "tmp").iterdir())
