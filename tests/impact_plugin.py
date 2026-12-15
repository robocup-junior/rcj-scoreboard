"""pytest side of ``tests/impact.py``: record the map, or keep only the affected tests.

    pytest --impact-record -n auto     # record .impact/map.json.gz (slow: coverage per test)
    pytest --impact -n auto            # run the tests affected by changes since the map
    pytest --impact --with-sweeps      # ... including the route sweeps and migration tests

Works with pytest-xdist: workers record their part and send it to the controller, which
writes the map; for a selected run the controller decides once and hands the result to the
workers. Without ``--impact``/``--impact-record`` this plugin does nothing.
"""

import json
import os
import sys
from collections import defaultdict
from pathlib import Path

import pytest

try:
    from tests import impact
except ImportError:  # loaded with -p impact_plugin from outside the checkout (impact-run.sh)
    import impact


def pytest_addoption(parser):
    group = parser.getgroup("impact", "run only the tests affected by a change (tests/impact.py)")
    group.addoption(
        "--impact",
        action="store_true",
        help="run only the tests affected by changes since the map's commit (a progress signal; "
        "the full suite in CI is the gate)",
    )
    group.addoption(
        "--impact-map",
        metavar="FILE",
        help=f"map file (default {impact.DEFAULT_MAP}, or $IMPACT_MAP)",
    )
    group.addoption("--impact-base", metavar="COMMIT", help="compare with COMMIT, not the map's")
    group.addoption(
        "--impact-also",
        action="append",
        default=[],
        metavar="TEST",
        help="also run this test file, folder or node id (repeatable; see also .impact/extra.txt)",
    )
    group.addoption(
        "--impact-also-k", action="append", default=[], metavar="EXPR", help="also run -k EXPR"
    )
    group.addoption(
        "--impact-selection",
        metavar="FILE",
        help="apply a selection written by `python -m tests.impact select --out FILE`",
    )
    group.addoption(
        "--with-sweeps",
        action="store_true",
        help="with --impact: keep the sweep tests (route sweeps, migrations), skipped by default",
    )
    group.addoption(
        "--impact-record",
        action="store_true",
        help=f"record which code and templates each test uses into the map ({impact.DEFAULT_MAP})",
    )
    group.addoption(
        "--impact-commit", metavar="SHA", help="label the recorded map with SHA (default: git HEAD)"
    )


def _map_path(config):
    chosen = config.getoption("impact_map") or os.environ.get("IMPACT_MAP")
    return Path(chosen) if chosen else config.rootpath / impact.DEFAULT_MAP


def pytest_configure(config):
    selecting = config.getoption("impact") or config.getoption("impact_selection")
    if selecting and config.getoption("impact_record"):
        raise pytest.UsageError("--impact and --impact-record do not go together")
    worker_input = getattr(config, "workerinput", None)
    if config.getoption("impact_record"):
        config.pluginmanager.register(Recorder(config), "impact-recorder")
    elif worker_input is not None and "impact_selection" in worker_input:
        config.pluginmanager.register(Selector(config, worker_input["impact_selection"]))
    elif selecting and worker_input is None:
        if config.getoption("impact_selection"):
            data = json.loads(Path(config.getoption("impact_selection")).read_text("utf-8"))
            data["files"] += config.getoption("impact_also")
            data["also_k"] += config.getoption("impact_also_k")
        else:
            data = impact.select(
                config.rootpath,
                _map_path(config),
                base=config.getoption("impact_base"),
                also=config.getoption("impact_also"),
                also_k=config.getoption("impact_also_k"),
                with_sweeps=config.getoption("with_sweeps"),
            ).to_json()
        data["with_sweeps"] = data.get("with_sweeps") or config.getoption("with_sweeps")
        config.pluginmanager.register(Selector(config, data), "impact-selector")


class Selector:
    def __init__(self, config, data):
        self.data = data
        self.known = set(data["known"])
        self.ids = set(data["ids"])
        self.keywords = [_keyword_matcher(expr) for expr in data["also_k"]]

    # Not pytest_report_header: -q hides the header, and this must show.
    def pytest_sessionstart(self, session):
        reporter = session.config.pluginmanager.get_plugin("terminalreporter")
        for line in self.data["summary"] if reporter else ():
            reporter.write_line(line)

    def pytest_terminal_summary(self, terminalreporter):
        terminalreporter.write_line(self.data["summary"][0])
        terminalreporter.write_line(f"impact: {impact.GATE_NOTE}")

    @pytest.hookimpl(optionalhook=True)
    def pytest_configure_node(self, node):
        node.workerinput["impact_selection"] = self.data

    def keep(self, item):
        nodeid = item.nodeid
        if self.data["full"] or nodeid not in self.known or nodeid in self.ids:
            return True
        if impact.matches_prefix(nodeid, self.data["files"]):
            return True
        return any(match(item) for match in self.keywords)

    @pytest.hookimpl(trylast=True)  # after conftest.py marks the sweeps
    def pytest_collection_modifyitems(self, config, items):
        sweeps = self.data["with_sweeps"]
        kept, dropped = [], []
        for item in items:
            wanted = (sweeps or not item.get_closest_marker("sweep")) and self.keep(item)
            (kept if wanted else dropped).append(item)
        if dropped:
            config.hook.pytest_deselected(items=dropped)
            items[:] = kept


def _keyword_matcher(expr):
    # pytest's own -k matching; private API, but stable since pytest 7.
    from _pytest.mark import KeywordMatcher
    from _pytest.mark.expression import Expression

    compiled = Expression.compile(expr)
    return lambda item: compiled.evaluate(KeywordMatcher.from_item(item))


def _fixture_context(fixturedef):
    return f"fixture:{fixturedef.baseid}:{fixturedef.argname}"


class Recorder:
    """Per-test coverage contexts plus the templates each test renders.

    Runs in every process that runs tests (each xdist worker, or the only process). On Python
    3.12+ coverage.py's default ``sysmon`` core credits a line only to the first context that
    runs it, so the recorder forces the ``ctrace`` core.
    """

    def __init__(self, config):
        self.config = config
        self.root = config.rootpath
        self.parts = []
        self.cov = None
        self.current = None
        self.ran = []
        self.failed = set()
        # Skipped here (PostgreSQL only, RUN_SLOW_TESTS, no node) says nothing about the code a
        # test needs where it runs: left out of the map, it counts as unknown and always runs.
        self.skipped = set()
        self.sweeps = set()
        self.templates = defaultdict(set)
        self.uses = defaultdict(set)  # test -> scoped (not per-test) fixtures it requests

    def _runs_tests(self):
        return not self.config.pluginmanager.hasplugin("dsession")  # dsession: xdist controller

    def pytest_sessionstart(self, session):
        if not self._runs_tests():
            return
        import coverage
        from django.test.signals import template_rendered

        # This file is left out: its hooks run inside every test and would tie all tests to it.
        omit = [str(self.root / p) for p in (".venv/*", "tests/impact_plugin.py")]
        omit += ["*/migrations/*", "*/node_modules/*"]
        self.cov = coverage.Coverage(
            data_file=None, source=[str(self.root)], omit=omit, config_file=False
        )
        self.cov.set_option("run:core", "ctrace")
        # pytest turns warnings into errors here; a worker that ran no test collects no data.
        self.cov.set_option("run:disable_warnings", ["no-data-collected", "module-not-measured"])
        template_rendered.connect(self._rendered, weak=False)
        self.cov.start()

    def _rendered(self, sender, template, **kwargs):
        if self.current and template.name:
            # A plain str: xdist cannot send Django's SafeString (whose str() is itself).
            self.templates[self.current].add(template.name.encode().decode())

    @pytest.hookimpl(hookwrapper=True)
    def pytest_runtest_protocol(self, item, nextitem):
        if self.cov is None:
            yield
            return
        self.current = item.nodeid
        self.ran.append(item.nodeid)
        if item.get_closest_marker("sweep"):
            self.sweeps.add(item.nodeid)
        info = getattr(item, "_fixtureinfo", None)
        for defs in (info.name2fixturedefs if info else {}).values():
            if defs and defs[-1].scope != "function":
                self.uses[item.nodeid].add(_fixture_context(defs[-1]))
        self.cov.switch_context(item.nodeid)
        yield
        self.cov.switch_context("")
        self.current = None

    @pytest.hookimpl(hookwrapper=True)
    def pytest_fixture_setup(self, fixturedef, request):
        # A module- or session-scoped fixture runs once, inside whichever test asked first. Its
        # code is recorded under its own context and credited to every test that requests it.
        if self.cov is None or fixturedef.scope == "function":
            yield
            return
        self.cov.switch_context(_fixture_context(fixturedef))
        yield
        self.cov.switch_context(self.current or "")

    def pytest_runtest_logreport(self, report):
        if report.failed:
            self.failed.add(report.nodeid)
        elif report.skipped and not hasattr(report, "wasxfail"):
            self.skipped.add(report.nodeid)

    def _part(self):
        """This process's recording, compact enough to send from a worker."""
        self.cov.stop()
        data = self.cov.get_data()
        keys, key_ids, used, outside = [], {}, defaultdict(set), set()
        for filename in data.measured_files():
            try:
                rel = Path(filename).resolve().relative_to(self.root).as_posix()
            except ValueError:
                continue
            index = impact._index(Path(filename).read_text(encoding="utf-8"))
            for line, contexts in data.contexts_by_lineno(filename).items():
                key = f"{rel}::{index.body_function_at(line) if index else impact.MODULE}"
                for context in contexts:
                    if not context:
                        outside.add(key)  # ran at import or collection time, outside any test
                        continue
                    if key not in key_ids:
                        key_ids[key] = len(keys)
                        keys.append(key)
                    used[context].add(key_ids[key])
        for test, fixtures in self.uses.items():
            for fixture in fixtures:
                used[test] |= used.get(fixture, set())
        return {
            "keys": keys,
            "tests": {t: sorted(used.get(t, ())) for t in self.ran if t not in self.skipped},
            "templates": {t: sorted(names) for t, names in self.templates.items()},
            "failed": sorted(self.failed),
            "sweeps": sorted(self.sweeps),
            "outside": sorted(outside),
        }

    @pytest.hookimpl(optionalhook=True)
    def pytest_testnodedown(self, node, error):
        part = getattr(node, "workeroutput", {}).get("impact")
        if part:
            self.parts.append(part)

    @pytest.hookimpl(trylast=True)
    def pytest_sessionfinish(self, session):
        worker_output = getattr(self.config, "workeroutput", None)
        if self.cov is not None:
            part = self._part()
            if worker_output is not None:
                worker_output["impact"] = part
                return
            self.parts.append(part)
        if worker_output is None:
            self._write()

    def _write(self):
        tests, code, templates = set(), defaultdict(set), defaultdict(set)
        failed, sweeps, outside = set(self.failed), set(), set()
        for part in self.parts:
            for test, key_ids in part["tests"].items():
                tests.add(test)
                for key_id in key_ids:
                    code[part["keys"][key_id]].add(test)
            for test, names in part["templates"].items():
                for name in names:
                    templates[name].add(test)
            failed.update(part["failed"])
            sweeps.update(part["sweeps"])
            outside.update(part["outside"])
        commit = self.config.getoption("impact_commit") or impact.head_commit(self.root)
        if not commit:
            sys.stderr.write("impact: no git commit; pass --impact-commit SHA. Map not written.\n")
            return
        path = _map_path(self.config)
        impact.write_map(
            path,
            commit=commit,
            tests=sorted(tests),
            code=code,
            templates=templates,
            failed=failed,
            sweeps=sweeps,
            outside=outside,
            dirty=bool(
                self.config.getoption("impact_commit") is None and impact.is_dirty(self.root)
            ),
        )
        reporter = self.config.pluginmanager.get_plugin("terminalreporter")
        message = (
            f"impact: map of {len(tests)} tests ({len(failed)} failed, always selected)"
            f" at {commit[:12]} written to {path} ({path.stat().st_size // 1024} KiB)"
        )
        if reporter:
            reporter.write_line(message)
        else:
            sys.stderr.write(message + "\n")
