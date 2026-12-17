"""Run only the tests affected by a change (test impact analysis).

A recording run (``pytest --impact-record``, see ``tests/impact_plugin.py``) stores, per test,
the Python functions it executed (coverage.py contexts) and the templates it rendered, in a map
labelled with the commit it was recorded at. A selected run (``pytest --impact``) compares the
working tree with that commit and keeps the tests whose footprint touches a change, plus every
test the map does not know. ``tests/impact_rules.toml`` says what to do with files the map cannot
judge (settings, models, JS, data files).

A selected run is a progress signal while you work, not a gate: it misses what coverage cannot
see (code run at import time, behaviour reached by string, data files without a rule). CI runs
the full suite only at night on main, so run it yourself before a review.

This module needs only the standard library, so ``python -m tests.impact select`` runs without
Django. The pytest side lives in ``tests/impact_plugin.py``.
"""

import argparse
import ast
import functools
import gzip
import json
import os
import re
import subprocess
import sys
import tomllib
import zlib
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

MAP_VERSION = 2
DEFAULT_MAP = ".impact/map.json.gz"
EXTRA_FILE = ".impact/extra.txt"
RULES_FILE = "tests/impact_rules.toml"
WHY_FILE = ".impact/why.txt"
MODULE = "<module>"  # function key for code outside any function
RUN_ALL_SHARE = 0.6  # select more than this share of the mapped tests and everything runs
STALE_DAYS = 7
STALE_FILES = 40
GATE_NOTE = "A selected run is a progress signal only; run the full suite before a review."


# -- reading Python source ----------------------------------------------------------------------


class ModuleIndex:
    """Which function each line of a Python file belongs to.

    For a change, a function's lines include its decorators and signature (``function_at``).
    For a recording, only its body counts (``body_function_at``): the ``def`` line also runs when
    the module is imported, which says nothing about whether a test called the function. Lines in
    a class body outside its methods, and lines outside any function, belong to ``MODULE``.
    """

    def __init__(self, source):
        tree = ast.parse(source)
        lines = source.splitlines()
        self.blank = {n for n, text in enumerate(lines, 1) if text.strip()[:1] in ("", "#")}
        self.blank.update(_docstring_lines(tree))  # no code here reads __doc__
        self._func = {}
        self._body = {}
        self._decorator = {}
        self.functions = set()
        self.imports = set()  # lines of module-level import statements
        self.bindings = {}  # name -> what module-level imports bind it to
        self.toplevel = {}  # name -> (start, end, decorated) for module-level def/class
        self.names = set()  # every name bound at module level
        self.cached = False  # the file has a function memoised with functools.cache/lru_cache
        self._walk(tree.body, "", in_function=False)
        for node in tree.body:
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                self.toplevel[node.name] = (
                    _start(node),
                    node.end_lineno,
                    bool(node.decorator_list),
                )
            for target in _bound_names(node):
                self.names.add(target)

    def _walk(self, body, prefix, in_function):
        for node in body:
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                qual = prefix + node.name
                self.functions.add(qual)
                self.cached = self.cached or any(_is_memoiser(d) for d in node.decorator_list)
                for line in range(_start(node), node.end_lineno + 1):
                    self._func[line] = qual  # inner functions overwrite their parent's lines
                for line in range(_start(node), node.lineno):
                    self._decorator[line] = qual
                for line in range(node.body[0].lineno, node.end_lineno + 1):
                    self._body[line] = qual
                self._walk(node.body, qual + ".", in_function=True)
            elif isinstance(node, ast.ClassDef):
                self._walk(node.body, prefix + node.name + ".", in_function)
            else:
                if not in_function and isinstance(node, ast.Import | ast.ImportFrom):
                    self.imports.update(range(node.lineno, node.end_lineno + 1))
                    for name, target in _import_targets(node):
                        self.bindings.setdefault(name, set()).add(target)
                for name in ("body", "orelse", "finalbody", "handlers", "cases"):
                    self._walk(getattr(node, name, None) or [], prefix, in_function)

    def function_at(self, line):
        return self._func.get(line, MODULE)

    def body_function_at(self, line):
        return self._body.get(line, MODULE)

    def decorates(self, line):
        """The function whose decorator is on ``line``, else None."""
        return self._decorator.get(line)


def _docstring_lines(tree):
    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            first = node.body[0] if node.body else None
            if (
                isinstance(first, ast.Expr)
                and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)
            ):
                yield from range(first.lineno, first.end_lineno + 1)


def _import_targets(node):
    if isinstance(node, ast.Import):
        for alias in node.names:
            top = alias.name.split(".")[0]
            yield (alias.asname, alias.name) if alias.asname else (top, top)
    else:
        source = "." * node.level + (node.module or "")
        for alias in node.names:
            yield alias.asname or alias.name, f"{source}:{alias.name}"


def _rebinds(old, new):
    """Whether the import edits make a name that unchanged code may use mean something else.

    A name only added is used by changed code alone, and a removed one by none (ruff's F821
    fails a leftover use), so neither needs more tests."""
    old_bindings = old.bindings if old else {}
    old_names = old.names if old else set()
    new_names = new.names if new else set()
    new_bindings = new.bindings if new else {}
    if old_bindings.get("*") != new_bindings.get("*"):
        return True
    for name, targets in new_bindings.items():
        if name in old_bindings and old_bindings[name] != targets:
            return True
        if name not in old_bindings and name in old_names:
            return True  # an import now shadows (or is shadowed by) another definition
    return any(name in new_names for name in old_bindings.keys() - new_bindings.keys())


def _is_memoiser(decorator):
    node = decorator.func if isinstance(decorator, ast.Call) else decorator
    name = node.attr if isinstance(node, ast.Attribute) else getattr(node, "id", "")
    return name in ("cache", "lru_cache")


def _start(node):
    return min([node.lineno] + [d.lineno for d in getattr(node, "decorator_list", [])])


def _bound_names(node):
    if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
        return [node.name]
    if isinstance(node, ast.Assign):
        return [t.id for t in node.targets if isinstance(t, ast.Name)]
    if isinstance(node, ast.AnnAssign | ast.AugAssign) and isinstance(node.target, ast.Name):
        return [node.target.id]
    if isinstance(node, ast.Import | ast.ImportFrom):
        return [(a.asname or a.name).split(".")[0] for a in node.names]
    return []


def _index(source):
    try:
        return ModuleIndex(source)
    except SyntaxError, ValueError:
        return None


@dataclass
class PythonChange:
    functions: set = field(default_factory=set)  # qualified names whose code changed
    # Of those, the ones whose decorators changed: a decorator can turn a caller away before
    # the body runs, so the tests that ran the body are not all the tests it reaches.
    decorated: set = field(default_factory=set)
    imports: bool = False  # a module-level import line changed
    level: str | None = None  # None, "imports" or "module"

    def widen(self, level):
        order = [None, "imports", "module"]
        if order.index(level) > order.index(self.level):
            self.level = level


def python_change(old_source, new_source, old_lines, new_lines):
    """Classify the changed lines of one Python file.

    ``old_lines`` are changed line numbers in the old version (map side), ``new_lines`` in the
    working tree. Either source may be None (file added or deleted).
    """
    change = PythonChange()
    old = _index(old_source) if old_source is not None else None
    new = _index(new_source) if new_source is not None else None
    if (old_source is not None and old is None) or (new_source is not None and new is None):
        change.level = "module"  # does not parse: judge the whole file
        return change
    if old:
        for line in old_lines:
            if line in old.blank:
                continue
            qual = old.function_at(line)
            if qual != MODULE:
                change.functions.add(qual)
                if old.decorates(line) == qual:
                    change.decorated.add(qual)
            elif line in old.imports:
                change.imports = True
            else:
                change.widen("module")
    if new:
        known = old.functions if old else set()
        old_names = old.names if old else set()
        for line in new_lines:
            if line in new.blank:
                continue
            qual = new.function_at(line)
            while qual != MODULE and qual not in known and "." in qual:
                qual = qual.rsplit(".", 1)[0]  # a new inner function changes its parent
            if qual in known:
                change.functions.add(qual)
                if new.decorates(line) == qual:
                    change.decorated.add(qual)
            elif _inert_new_definition(new, line, old_names):
                continue  # a new, undecorated function or class does nothing until called
            elif line in new.imports:
                change.imports = True
            else:
                change.widen("module")
    if change.imports and _rebinds(old, new):
        change.widen("imports")
    if change.functions and ((old and old.cached) or (new and new.cached)):
        # A memoised function runs its body (and what it calls) in the first test only; later
        # tests get the stored result. A change in such a file reaches every test that used it.
        change.widen("imports")
    return change


def _inert_new_definition(index, line, old_names):
    for name, (start, end, decorated) in index.toplevel.items():
        if start <= line <= end:
            return not decorated and name not in old_names
    return False


def module_name(path):
    """Dotted module name for a repo-relative ``.py`` path (``core/views/__init__.py`` -> core.views)."""
    parts = list(PurePosixPath(path).with_suffix("").parts)
    if parts and parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def imported_modules(path, source):
    """Every module ``source`` imports (anywhere in the file), with their parent packages."""
    try:
        tree = ast.parse(source)
    except SyntaxError, ValueError:
        return set()
    package = module_name(path).split(".")
    if not path.endswith("__init__.py"):
        package = package[:-1]
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                parent = package[: len(package) - node.level + 1]
                base = ".".join([*parent, base] if base else parent)
            names = [base] + [f"{base}.{a.name}" for a in node.names if a.name != "*"]
        else:
            continue
        for name in names:
            parts = name.split(".")
            found.update(".".join(parts[:i]) for i in range(1, len(parts) + 1))
    return found


# -- reading the map ----------------------------------------------------------------------------


def encode_ids(ids):
    """Sorted ints as gaps: smaller numbers, much smaller gzip."""
    out, last = [], 0
    for value in sorted(ids):
        out.append(value - last)
        last = value
    return out


def decode_ids(gaps):
    out, last = [], 0
    for gap in gaps:
        last += gap
        out.append(last)
    return out


class ImpactMap:
    def __init__(self, data):
        if data.get("version") != MAP_VERSION:
            raise ValueError(f"map version {data.get('version')}, expected {MAP_VERSION}")
        self.data = data
        self.commit = data["commit"]
        self.tests = data["tests"]
        self.code = data["code"]
        self.templates = data["templates"]
        self.outside = set(data.get("outside", []))
        self.by_file = {}
        for key in self.code:
            self.by_file.setdefault(key.split("::", 1)[0], []).append(key)

    @classmethod
    def load(cls, path):
        with gzip.open(path, "rt", encoding="utf-8") as f:
            return cls(json.load(f))

    def tests_for_key(self, key):
        return {self.tests[i] for i in decode_ids(self.code.get(key, []))}

    def tests_for_file(self, path):
        found = set()
        for key in self.by_file.get(path, []):
            found |= self.tests_for_key(key)
        return found

    def tests_for_template(self, name):
        if name not in self.templates:
            return None
        return {self.tests[i] for i in decode_ids(self.templates[name])}


def write_map(path, *, commit, tests, code, templates, failed, outside, dirty):
    """``code``/``templates``: key -> set of test ids; ``outside``: keys run outside any test.

    Writes atomically."""
    index = {test: i for i, test in enumerate(tests)}
    data = {
        "version": MAP_VERSION,
        "commit": commit,
        "dirty": dirty,
        "recorded_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "python": f"{sys.version_info.major}.{sys.version_info.minor}",
        "tests": tests,
        "failed": sorted(failed),
        "outside": sorted(outside),
        "code": {k: encode_ids(index[t] for t in v) for k, v in sorted(code.items())},
        "templates": {k: encode_ids(index[t] for t in v) for k, v in sorted(templates.items())},
    }
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with gzip.open(tmp, "wt", encoding="utf-8", compresslevel=9) as f:
        json.dump(data, f, separators=(",", ":"))
    os.replace(tmp, path)


# -- rules --------------------------------------------------------------------------------------


@dataclass
class Rule:
    paths: list
    run: str = "listed"  # "all", "none" or "listed"
    tests: list = field(default_factory=list)
    code: list = field(default_factory=list)
    mentions: bool = False
    why: str = ""

    def matches(self, path):
        return any(PurePosixPath(path).full_match(glob) for glob in self.paths)


@dataclass
class Rules:
    rules: list
    unmatched: str = "all"

    @classmethod
    def load(cls, path):
        with open(path, "rb") as f:
            raw = tomllib.load(f)
        return cls([Rule(**r) for r in raw.get("rule", [])], raw.get("unmatched", "all"))

    def first(self, path):
        return next((rule for rule in self.rules if rule.matches(path)), None)


# -- selecting ----------------------------------------------------------------------------------


@dataclass
class FileChange:
    path: str
    old_source: str | None = None  # None: added (or not text)
    new_source: str | None = None  # None: deleted
    old_lines: set = field(default_factory=set)
    new_lines: set = field(default_factory=set)


@dataclass
class Selection:
    full: bool = False
    full_reason: str = ""
    reasons: list = field(default_factory=list)  # (changed file, what it selected)
    ids: set = field(default_factory=set)  # mapped test ids to keep
    files: set = field(default_factory=set)  # test files, folders and ids to keep whole
    known: set = field(default_factory=set)  # every test id in the map
    also_k: list = field(default_factory=list)
    summary: list = field(default_factory=list)
    no_map: bool = False  # no map, or one this version cannot use: `select` exits 3

    def run_all(self, path, why):
        if not self.full:
            self.full, self.full_reason = True, f"{path}: {why}"
        self.reasons.append((path, f"runs everything ({why})", None))

    def to_json(self):
        return {
            "full": self.full,
            "ids": sorted(self.ids),
            "files": sorted(self.files),
            "known": sorted(self.known),
            "also_k": self.also_k,
            "summary": self.summary,
        }


def is_test_file(path):
    name = PurePosixPath(path).name
    return name.startswith("test_") and name.endswith(".py")


def template_name(path):
    """``soccer/templates/x/y.html`` or ``templates/x/y.html`` -> ``x/y.html``; else None."""
    parts = PurePosixPath(path).parts
    if "templates" in parts[:-1]:
        return "/".join(parts[parts.index("templates") + 1 :])
    return None


def decide(changes, impact_map, rules, *, test_files=(), sources=None):
    """Pure core of the selection: which mapped tests and test files the changes need.

    ``test_files`` maps each test file path to its text (for ``mentions``); ``sources`` maps
    each Python path in the working tree to its text (for finding importers). Either may be a
    function returning that dict, so the files are only read when a change needs them.
    """
    sel = Selection(known=set(impact_map.tests))
    if not callable(test_files):
        test_files = (lambda files: lambda: files)(test_files)
    if not callable(sources):
        sources = (lambda files: lambda: files)(sources or {})

    @functools.cache
    def importers():
        return _importer_index(sources())

    @functools.cache
    def setup_names():
        return _setup_called_names(sources())

    def add(path, tests, what):
        sel.ids |= tests
        sel.reasons.append((path, what, len(tests)))

    def mentions(path):
        """Test files that name ``path``. A node script (``path`` itself, or one that names it)
        runs only through Python: the test files that name the script come too, and so do those
        that import, directly or through other modules, a helper module that names it."""
        texts = test_files()
        name = PurePosixPath(path).name
        found = {f for f, text in texts.items() if name in text}
        scripts = {PurePosixPath(f).name for f in found | {path} if f.endswith(".cjs")}
        if not scripts:
            return found
        found |= {
            f for f, text in texts.items() if f.endswith(".py") and any(s in text for s in scripts)
        }
        helpers = [
            module_name(f)
            for f, text in sources().items()
            if not is_test_file(f) and any(s in text for s in scripts)
        ]
        seen = set(helpers)
        while helpers:
            for user in importers().get(helpers.pop(), ()):
                if is_test_file(user):
                    found.add(user)
                elif module_name(user) not in seen:
                    seen.add(module_name(user))
                    helpers.append(module_name(user))
        return found

    for change in changes:
        path = change.path
        rule = rules.first(path)
        if rule is not None:
            if rule.run == "all":
                sel.run_all(path, rule.why or "rule")
                continue
            if rule.run == "none":
                sel.reasons.append((path, "cannot affect tests (rule)", 0))
                continue
            unmapped = [p for p in rule.code if not impact_map.tests_for_file(p)]
            if unmapped:  # moved or renamed since the rule was written: nothing to go by
                sel.run_all(path, f"its rule names {unmapped[0]}, which no mapped test ran")
                continue
            found = set(rule.tests)
            if rule.mentions:
                found |= mentions(path)
            sel.files |= found
            code_tests = set().union(*(impact_map.tests_for_file(p) for p in rule.code))
            add(path, code_tests, f"rule: {len(found)} test files/ids, code of {rule.code}")
            continue
        if is_test_file(path) and change.new_source is not None:
            sel.files.add(path)
            sel.reasons.append((path, "changed test file runs in full", None))
            # Still judged as Python below: other tests may use helpers defined in it.
        if path.endswith(".py"):
            pc = python_change(
                change.old_source, change.new_source, change.old_lines, change.new_lines
            )
            if change.new_source is None:
                pc.widen("module")  # deleted: whoever imported it breaks
            tests = set()
            for qual in sorted(pc.functions):
                key = f"{path}::{qual}"
                found = impact_map.tests_for_key(key)
                if key in impact_map.outside or qual.rsplit(".", 1)[-1] in setup_names():
                    # Runs at import or start-up time (the recording cannot see start-up, which
                    # Django does before the plugin loads): its effect reaches importers.
                    pc.widen("module")
                elif not found:
                    pc.widen("imports")  # no test ran it: judge the whole file
                tests |= found
            what = f"{len(pc.functions)} changed functions"
            if pc.decorated:
                reached = set().union(
                    *(impact_map.tests_for_key(f"{path}::{q}") for q in pc.decorated)
                )
                files = {test.split("::", 1)[0] for test in reached}
                sel.files |= files
                what += f", changed decorators: {len(files)} test files in full"
            if pc.level:
                tests |= impact_map.tests_for_file(path)
            if pc.level == "module":
                users = importers().get(module_name(path), set()) - {path}
                for user in users:
                    tests |= impact_map.tests_for_file(user)
                what += f", module-level code: whole file and {len(users)} importing files"
            elif pc.level == "imports":
                what += ", imports or untested code: whole file"
            add(path, tests, what)
            continue
        name = template_name(path)
        if name is not None:
            tests = impact_map.tests_for_template(name)
            if tests is not None:
                add(path, tests, f"template {name}")
            else:
                found = mentions(path)
                sel.files |= found
                sel.reasons.append(
                    (path, f"template not in the map: {len(found)} test files", None)
                )
            continue
        if rules.unmatched == "all":
            sel.run_all(path, f"no rule in {RULES_FILE}")
        else:
            sel.reasons.append((path, "no rule, ignored", 0))
    sel.ids |= set(impact_map.data.get("failed", []))
    return sel


def _importer_index(sources):
    """Module name -> paths of the files that import it."""
    index = {}
    for path, text in dict(sources).items():
        for name in imported_modules(path, text):
            index.setdefault(name, set()).add(path)
    return index


def _setup_called_names(sources):
    """Names called by module-level code or by an ``AppConfig.ready``: those calls run once at
    start-up, so a test that depends on their effect never ran them itself."""
    names = set()

    def collect(nodes):
        for node in nodes:
            for call in ast.walk(node):
                if isinstance(call, ast.Call):
                    func = call.func
                    names.add(
                        func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
                    )

    for text in dict(sources).values():
        try:
            tree = ast.parse(text)
        except SyntaxError, ValueError:
            continue
        stack = [tree.body]
        while stack:
            body = stack.pop()
            for node in body:
                if isinstance(node, ast.ClassDef):
                    stack.append(node.body)
                elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                    if node.name == "ready":
                        collect(node.body)
                else:
                    collect([node])
    names.discard("")
    return names


# -- git ----------------------------------------------------------------------------------------

HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def parse_diff(text):
    """Pair Git's NUL-delimited raw paths with its patches, in the same diff order.

    With renames disabled each raw entry has one path. Patch headers are for display:
    Git can quote the path, change the prefixes or omit them completely.
    """
    if not text:
        return {}
    raw, _, patch = text.partition("\0\0")
    fields = raw.split("\0")
    paths = iter(fields[1::2])
    files = {}
    current = None
    for line in patch.split("\n"):
        if line.startswith("diff --git "):
            current = next(paths, None)
            if current is None:
                raise ValueError("Git returned a patch without a path")
            files[current] = (set(), set())
        elif current is not None and (m := HUNK.match(line)):
            a, b, c, d = m.groups()
            old_count = 1 if b is None else int(b)
            new_count = 1 if d is None else int(d)
            files[current][0].update(range(int(a), int(a) + old_count))
            files[current][1].update(range(int(c), int(c) + new_count))
    if len(files) * 2 != len(fields):
        raise ValueError("Git returned a path without a matching patch")
    return files


def git(root, *args, check=True):
    # Text mode would translate carriage returns even inside NUL-delimited paths.
    result = subprocess.run(["git", *args], cwd=root, capture_output=True, check=False)
    result.stdout = result.stdout.decode()
    result.stderr = result.stderr.decode(errors="replace")
    if check and result.returncode:
        raise RuntimeError(f"git {' '.join(args)}: {result.stderr.strip()}")
    return result


def has_commit(root, commit):
    return git(root, "cat-file", "-e", f"{commit}^{{commit}}", check=False).returncode == 0


def head_commit(root):
    result = git(root, "rev-parse", "HEAD", check=False)
    return result.stdout.strip() if result.returncode == 0 else None


def is_dirty(root):
    result = git(root, "status", "--porcelain", "--untracked-files=no", check=False)
    return bool(result.stdout.strip())


def _read(path):
    try:
        return Path(path).read_text(encoding="utf-8")
    except OSError, UnicodeDecodeError:
        return None


def collect_changes(root, base):
    """Everything in the working tree that differs from ``base``: commits, edits, new files."""
    root = Path(root)
    diff = git(
        root,
        "diff",
        "--raw",
        "-z",
        "-U0",
        "--patch",
        "--no-renames",
        "--no-color",
        "--no-ext-diff",
        "--no-textconv",
        base,
        "--",
    )
    lines = parse_diff(diff.stdout)
    untracked = git(root, "ls-files", "-z", "--others", "--exclude-standard").stdout.split("\0")
    changes = []
    for path in sorted(set(lines) | set(filter(None, untracked))):
        if path.startswith(".impact/"):
            continue  # the selector's own files
        old_lines, new_lines = lines.get(path, (set(), set()))
        change = FileChange(path, old_lines=old_lines, new_lines=new_lines)
        if path.endswith(".py"):
            shown = git(root, "show", f"{base}:{path}", check=False)
            change.old_source = shown.stdout if shown.returncode == 0 else None
            change.new_source = _read(root / path)
            if change.old_source is None and change.new_source is not None:
                change.new_lines = set(range(1, len(change.new_source.splitlines()) + 1))
        else:
            change.new_source = "" if (root / path).exists() else None
        changes.append(change)
    return changes


def _texts(root, wanted):
    """Path -> text of the tracked and untracked files ``wanted`` accepts."""
    listed = git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard").stdout
    return {p: _read(Path(root) / p) or "" for p in listed.split("\0") if p and wanted(p)}


# -- the whole selection ------------------------------------------------------------------------


def select(root, map_path=None, *, base=None, also=(), also_k=()):
    """Compute the selection for the working tree at ``root``; never raises for a bad map."""
    root = Path(root)
    map_path = Path(map_path or os.environ.get("IMPACT_MAP") or root / DEFAULT_MAP)
    extra_ids, extra_k = read_extra(root / EXTRA_FILE)  # the worktree's, also under the script
    also, also_k = [*also, *extra_ids], [*also_k, *extra_k]

    def everything(why, no_map=True):
        sel = Selection(full=True, also_k=also_k, no_map=no_map)
        sel.summary = [f"impact: running everything: {why}", f"impact: {GATE_NOTE}"]
        return sel

    if not map_path.exists():
        return everything(
            f"no map at {map_path}. Record one (scripts/impact-run.sh, or "
            "pytest --impact-record on a clean checkout)."
        )
    try:
        impact_map = ImpactMap.load(map_path)
    except (OSError, EOFError, zlib.error, ValueError, KeyError) as exc:  # EOFError: truncated
        return everything(f"cannot read {map_path}: {exc}")
    python = f"{sys.version_info.major}.{sys.version_info.minor}"
    if impact_map.data.get("python") != python:  # recording again at the base would not help
        return everything(
            f"map recorded on Python {impact_map.data.get('python')}, this is {python}",
            no_map=False,
        )
    base = base or impact_map.commit
    if not has_commit(root, base):
        return everything(
            f"commit {base[:12]} is not in this clone (git fetch, then retry)", no_map=False
        )

    try:
        changes = collect_changes(root, base)
    except ValueError as exc:
        return everything(f"cannot read Git changes: {exc}", no_map=False)

    @functools.cache
    def test_files():
        return _texts(root, lambda p: is_test_file(p) or p.endswith(".cjs"))

    @functools.cache
    def sources():
        return _texts(root, lambda p: p.endswith(".py"))

    rules = Rules.load(rules_path(root))
    sel = decide(changes, impact_map, rules, test_files=test_files, sources=sources)
    sel.files |= set(also)
    sel.also_k = also_k

    chosen = (sel.ids & sel.known) | {t for t in sel.known if matches_prefix(t, sel.files)}
    share = len(chosen) / max(len(sel.known), 1)
    if not sel.full and share > RUN_ALL_SHARE:
        sel.run_all("(all changes)", f"they select {share:.0%} of the tests")
    sel.summary = _summary(sel, impact_map, base, changes, chosen)
    _write_why(state_path(root, WHY_FILE), sel, impact_map, base)
    return sel


def state_path(root, name):
    """``name`` (a ``.impact/`` file) in ``$IMPACT_DIR`` if set, else in the worktree."""
    folder = os.environ.get("IMPACT_DIR")
    return Path(folder) / Path(name).name if folder else Path(root) / name


def rules_path(root):
    """The worktree's rules file, or the one next to this module when the tree has none
    (the selector run from outside a checkout, see scripts/impact-run.sh)."""
    own = Path(root) / RULES_FILE
    return own if own.exists() else Path(__file__).with_name(Path(RULES_FILE).name)


def _summary(sel, impact_map, base, changes, chosen):
    since = f"{base[:8]}" + ("" if base == impact_map.commit else f" (map {impact_map.commit[:8]})")
    out = []
    if sel.full:
        out.append(
            f"impact: running everything ({sel.full_reason});"
            f" {len(changes)} files changed since {since}"
        )
    else:
        share = len(chosen) / max(len(sel.known), 1)
        out.append(
            f"impact: {len(chosen)} of {len(sel.known)} mapped tests selected ({share:.1%}),"
            f" plus tests new since the map; {len(changes)} files changed since {since}"
        )
    recorded = impact_map.data.get("recorded_at", "")
    try:
        age = (datetime.now(UTC) - datetime.fromisoformat(recorded)).days
    except ValueError:
        age = 0
    if age > STALE_DAYS or len(changes) > STALE_FILES:
        out.append(
            f"impact: the map is {age} days and {len(changes)} files away from this tree;"
            " record a fresh one"
        )
    if impact_map.data.get("dirty"):
        out.append("impact: the map was recorded with uncommitted changes")
    out.append(f"impact: details in {state_path('.', WHY_FILE)}. {GATE_NOTE}")
    return out


def _write_why(path, sel, impact_map, base):
    lines = [f"Changes since {base} (map {impact_map.commit}), and what each selects:", ""]
    for changed, what, count in sel.reasons:
        lines.append(f"{changed}: {what}" + (f" -> {count} tests" if count is not None else ""))
    if sel.files:
        lines += ["", "Run whole:", *sorted(sel.files)]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def read_extra(path):
    """``.impact/extra.txt``: one test file, folder or node id per line, or ``-k EXPR``."""
    ids, keywords = [], []
    text = _read(path) or ""
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip() if not raw.strip().startswith("-k") else raw.strip()
        if line.startswith("-k "):
            keywords.append(line[3:].strip())
        elif line:
            ids.append(line)
    return ids, keywords


def matches_prefix(nodeid, prefixes):
    """True if ``nodeid`` is, or lies inside, one of the files, folders or ids in ``prefixes``."""
    for prefix in prefixes:
        prefix = prefix.removeprefix("./").rstrip("/")
        if nodeid == prefix or nodeid.startswith((prefix + "::", prefix + "[", prefix + "/")):
            return True
    return False


# -- command line -------------------------------------------------------------------------------


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="python -m tests.impact", description=__doc__.split("\n\n")[0]
    )
    sub = parser.add_subparsers(dest="command", required=True)
    s = sub.add_parser(
        "select",
        help="print what `pytest --impact` would run; exit 3 if there is no map this can use",
    )
    s.add_argument("--map", help=f"map file (default {DEFAULT_MAP} or $IMPACT_MAP)")
    s.add_argument("--base", help="compare with this commit instead of the map's")
    s.add_argument("--also", action="append", default=[], help="also run this test file/id")
    s.add_argument("--also-k", action="append", default=[], help="also run tests matching -k EXPR")
    s.add_argument("--out", help="write the selection for `pytest --impact-selection FILE`")
    s.add_argument("--list", action="store_true", help="print the selected mapped test ids")
    args = parser.parse_args(argv)
    root = Path(git(".", "rev-parse", "--show-toplevel").stdout.strip())
    sel = select(root, args.map, base=args.base, also=args.also, also_k=args.also_k)
    if args.list:
        print("\n".join(sorted(sel.ids)))
    print("\n".join(sel.summary), file=sys.stderr)
    if args.out:
        Path(args.out).write_text(json.dumps(sel.to_json()), encoding="utf-8")
    if sel.no_map:
        sys.exit(3)  # scripts/impact-run.sh then records one


if __name__ == "__main__":
    main()
