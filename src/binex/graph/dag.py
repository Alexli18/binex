"""DAG construction, topological sort, and cycle detection."""

from __future__ import annotations

from collections import deque

from binex.models.workflow import WorkflowSpec


class CycleError(Exception):
    """Raised when a cycle is detected in the workflow DAG."""


class DAG:
    """Directed acyclic graph built from a WorkflowSpec."""

    def __init__(
        self,
        nodes: set[str],
        forward: dict[str, set[str]],
        backward: dict[str, set[str]],
    ) -> None:
        self._nodes = nodes
        self._forward = forward  # node -> set of dependents
        self._backward = backward  # node -> set of dependencies
        self._declared: dict[str, list[str]] = {}  # node -> its depends_on, in order
        self._loop_ends: dict[str, set[str]] = {}  # node -> loops it waits for
        self._waiting: dict[str, set[str]] = {}  # the same, reversed

    @classmethod
    def from_workflow(cls, spec: WorkflowSpec) -> DAG:
        node_ids = set(spec.nodes.keys())
        forward: dict[str, set[str]] = {nid: set() for nid in node_ids}
        backward: dict[str, set[str]] = {nid: set() for nid in node_ids}

        for node_id, node in spec.nodes.items():
            for dep in node.depends_on:
                if dep not in node_ids:
                    raise ValueError(f"Node '{node_id}' depends on unknown node '{dep}'")
                forward[dep].add(node_id)
                backward[node_id].add(dep)

        dag = cls(nodes=node_ids, forward=forward, backward=backward)
        dag._declared = {nid: list(node.depends_on) for nid, node in spec.nodes.items()}
        order = dag.topological_order()  # validates acyclicity
        for node_id in order:
            edge = spec.nodes[node_id].back_edge
            if edge is not None:
                loop = spec.nodes[node_id].config.get("_pattern_loop")
                targets = loop["targets"] if isinstance(loop, dict) else [edge.target]
                dag._wait_for_loop(targets, node_id)
        return dag

    def _wait_for_loop(self, targets: list[str], last: str) -> None:
        """Let nodes next to a loop start only when the loop is over (#273).

        A node that uses the output of a repeated node, but is not part of the
        loop, ran once, on the first round. Its other inputs then came from the
        last round. These edges only order the start; they carry no artifacts.
        """
        repeated = self.path_nodes(targets, last)
        for node in sorted(repeated - {last}):
            for dependent in sorted(self._forward[node] - repeated):
                # Two loops can each be next to the other: then keep the order
                if self.is_ancestor(dependent, last, with_loops=True):
                    continue
                self._loop_ends.setdefault(dependent, set()).add(last)
                self._waiting.setdefault(last, set()).add(dependent)

    def path_nodes(self, sources: list[str], target: str) -> set[str]:
        """Nodes on any path from one of *sources* to *target*, both included."""
        def reach(start: list[str], end: set[str], edges: dict[str, set[str]]) -> set[str]:
            found: set[str] = set()
            queue = deque(start)
            while queue:
                current = queue.popleft()
                if current not in found:
                    found.add(current)
                    if current not in end:
                        queue.extend(edges.get(current, set()))
            return found

        return (
            reach(sources, {target}, self._forward)
            & reach([target], set(sources), self._backward)
        )

    def prerequisites(self, node_id: str) -> set[str]:
        """What must be over before *node_id* starts: dependencies and loops."""
        return self.dependencies(node_id) | self._loop_ends.get(node_id, set())

    def unlocks(self, node_id: str) -> set[str]:
        """Nodes that have *node_id* among their prerequisites."""
        return self.dependents(node_id) | self._waiting.get(node_id, set())

    @property
    def nodes(self) -> set[str]:
        return self._nodes

    def add_node(self, node_id: str, depends_on: set[str]) -> None:
        """Insert a node (with its dependency edges) at runtime — dynamic fan-out (#77).

        The scheduler stays static in shape; this simply makes "more nodes appear".
        Callers must ensure ``depends_on`` references existing nodes and that no
        cycle is introduced (fan-out adds only forward edges, so it cannot).
        """
        self._nodes.add(node_id)
        self._forward.setdefault(node_id, set())
        self._backward.setdefault(node_id, set())
        for dep in depends_on:
            self._backward[node_id].add(dep)
            self._forward.setdefault(dep, set()).add(node_id)

    def remove_nodes(self, node_ids: set[str]) -> None:
        """Take out nodes that were added at runtime; nothing may depend on them."""
        for node_id in node_ids:
            self._nodes.discard(node_id)
            for dep in self._backward.pop(node_id, set()):
                self._forward.get(dep, set()).discard(node_id)
            self._forward.pop(node_id, None)

    def rewire_dependents(self, old_dep: str, new_dep: str) -> None:
        """Redirect every dependent of ``old_dep`` to depend on ``new_dep`` instead.

        Used when a ``foreach`` placeholder is replaced by its aggregator: nodes
        that depended on the placeholder must now wait for the aggregator.
        """
        for dependent in list(self._forward.get(old_dep, set())):
            self._backward[dependent].discard(old_dep)
            self._backward[dependent].add(new_dep)
            self._declared[dependent] = [
                new_dep if dep == old_dep else dep for dep in self._declared.get(dependent, [])
            ]
            self._forward.setdefault(new_dep, set()).add(dependent)
        self._forward[old_dep] = set()

    def dependencies(self, node_id: str) -> set[str]:
        return self._backward.get(node_id, set())

    def ordered_dependencies(self, node_id: str) -> list[str]:
        """Dependencies in the order of ``depends_on``.

        A set of strings has another order in every process; inputs in that order
        change the prompt and the cache key from run to run (#209).
        """
        deps = self.dependencies(node_id)
        declared = [d for d in dict.fromkeys(self._declared.get(node_id, [])) if d in deps]
        return declared + sorted(deps.difference(declared))

    def dependents(self, node_id: str) -> set[str]:
        return self._forward.get(node_id, set())

    def descendants(self, node_id: str) -> set[str]:
        """Return all nodes transitively reachable via forward edges (exclusive)."""
        result: set[str] = set()
        queue = deque(self._forward.get(node_id, set()))
        while queue:
            current = queue.popleft()
            if current in result:
                continue
            result.add(current)
            queue.extend(self._forward.get(current, set()))
        return result

    def entry_nodes(self) -> list[str]:
        return sorted(nid for nid in self._nodes if not self._backward[nid])

    def is_ancestor(
        self, ancestor: str, descendant: str, *, with_loops: bool = False,
    ) -> bool:
        """Check if ancestor is reachable from descendant via backward edges."""
        visited: set[str] = set()
        queue = deque([descendant])
        while queue:
            current = queue.popleft()
            if current == ancestor:
                return True
            if current in visited:
                continue
            visited.add(current)
            queue.extend(
                self.prerequisites(current) if with_loops
                else self._backward.get(current, set())
            )
        return False

    def topological_order(self) -> list[str]:
        """Kahn's algorithm for topological sort with cycle detection."""
        in_degree = {nid: len(self._backward[nid]) for nid in self._nodes}
        queue: deque[str] = deque(sorted(
            nid for nid, deg in in_degree.items() if deg == 0
        ))
        order: list[str] = []

        while queue:
            current = queue.popleft()
            order.append(current)
            for neighbor in sorted(self._forward[current]):
                in_degree[neighbor] -= 1
                if in_degree[neighbor] == 0:
                    queue.append(neighbor)

        if len(order) != len(self._nodes):
            cycle_nodes = sorted(nid for nid, deg in in_degree.items() if deg > 0)
            raise CycleError(
                f"Dependency cycle detected involving nodes: {', '.join(cycle_nodes)}"
            )
        return order
