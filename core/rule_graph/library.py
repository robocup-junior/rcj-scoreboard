"""A site library of rule graphs: Rescue rule sets and scoring graphs."""

from core.library import Library
from core.rule_graph.check import errors
from core.rule_graph.dryrun import graph_problems


class GraphLibrary(Library):
    """The rows hold a rule graph in ``definition``. The bundled ones are found by name, so a row
    someone makes must not take a bundled name."""

    #: What messages call a row, and a bundled one.
    noun = bundled_noun = ""
    live = {"archived": False}

    def check(self, entry) -> None:
        if found := errors(graph_problems(entry["definition"])):
            raise ValueError(f"{entry['name']}: {found[0].message}")

    def refusal(self, name: str, owner=None) -> str:
        """Why a new row of ``owner`` (None: the library) cannot be called ``name``; "" when it can."""
        if owner is None and name in {entry["name"] for entry in self.bundled()}:
            return f"{name} is a bundled {self.bundled_noun}'s name. Choose another name."
        if self.rows(owner).filter(name=name).exists():
            return f"There is already a {self.noun} called {name}."
        return ""
