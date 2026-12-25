"""The wires of a rule graph: which end feeds which, and every walk along them.

The walks are loops, not recursion: a graph can be thousands of nodes deep.
"""


class Wiring:
    """The ``links`` of a graph by their ends, each list in link order: ``into[(node id, port id)]``
    and ``out[node id]`` hold links; ``feeders[node id]`` and ``targets[node id]`` hold the node at
    the other end of each link into and out of a node."""

    def __init__(self, links):
        self.into: dict[tuple[str, str], list[dict]] = {}
        self.out: dict[str, list[dict]] = {}
        self.feeders: dict[str, list[str]] = {}
        self.targets: dict[str, list[str]] = {}
        for link in links:
            a, b = link["from"], link["to"]
            self.into.setdefault((b["node"], b["port"]), []).append(link)
            self.out.setdefault(a["node"], []).append(link)
            self.feeders.setdefault(b["node"], []).append(a["node"])
            self.targets.setdefault(a["node"], []).append(b["node"])

    def order(self, ids) -> list[str]:
        """``ids`` with every node after the ones that feed it. The nodes of a loop, and what they
        feed, are left out. Links from or to other nodes do not count."""
        ids = dict.fromkeys(ids)
        waiting = {i: sum(f in ids for f in self.feeders.get(i, ())) for i in ids}
        ordered = [i for i, count in waiting.items() if not count]
        for node_id in ordered:  # grows while we go
            for target in self.targets.get(node_id, ()):
                if target in waiting:
                    waiting[target] -= 1
                    if not waiting[target]:
                        ordered.append(target)
        return ordered

    def loop(self, ids) -> list[str]:
        """One loop among ``ids``, its first node again at the end; empty when there is none."""
        ordered = set(self.order(ids))
        left = dict.fromkeys(i for i in ids if i not in ordered)
        if not left:
            return []
        node_id, path = next(iter(left)), {}
        while node_id not in path:  # a node left out has a feeder that was left out
            path[node_id] = None
            node_id = next(f for f in self.feeders[node_id] if f in left)
        nodes = list(path)
        return [node_id, *reversed(nodes[nodes.index(node_id) :])]

    def reach(self, starts, *, back=False) -> set[str]:
        """``starts`` and every node they lead to, or with ``back`` every node that leads to them."""
        step = self.feeders if back else self.targets
        seen = set(starts)
        stack = list(seen)
        while stack:
            for other in step.get(stack.pop(), ()):
                if other not in seen:
                    seen.add(other)
                    stack.append(other)
        return seen
