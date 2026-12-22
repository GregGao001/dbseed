"""Table dependency graph derived from foreign keys.

Rows of a table can only reference rows that already exist, so every table
must be generated after all tables referenced by its foreign keys.  This
module turns that rule into a deterministic generation order and reports
cycles with a readable path.
"""

from __future__ import annotations

import heapq

from dbseed.errors import SchemaError
from dbseed.schema import Schema, Table


def direct_dependencies(table: Table) -> set[str]:
    """Tables that must be generated before ``table`` (self references ignored)."""
    parents: set[str] = set()
    for column in table.columns:
        fk = column.foreign_key
        if fk is not None and fk.table != table.name:
            parents.add(fk.table)
    return parents


def dependencies(schema: Schema) -> dict[str, set[str]]:
    """Map every table name to the set of tables it depends on."""
    return {name: direct_dependencies(table) for name, table in schema.tables.items()}


def table_order(schema: Schema) -> list[str]:
    """Return table names in a deterministic topological order (parents first).

    Kahn's algorithm with a min-heap of ready tables is used, so the result
    depends only on table names and foreign keys, never on the order in which
    tables appear in the YAML file.

    Raises:
        SchemaError: if the foreign keys form a cycle.
    """
    deps = dependencies(schema)
    children: dict[str, list[str]] = {name: [] for name in schema.tables}
    indegree: dict[str, int] = {}
    for name, parents in deps.items():
        indegree[name] = len(parents)
        for parent in parents:
            children[parent].append(name)

    ready = [name for name, degree in indegree.items() if degree == 0]
    heapq.heapify(ready)
    order: list[str] = []
    while ready:
        name = heapq.heappop(ready)
        order.append(name)
        for child in sorted(children[name]):
            indegree[child] -= 1
            if indegree[child] == 0:
                heapq.heappush(ready, child)

    if len(order) != len(schema.tables):
        cycle = find_cycle(schema)
        raise SchemaError("circular foreign key dependency: " + " -> ".join(cycle))
    return order


def find_cycle(schema: Schema) -> list[str]:
    """Return one dependency cycle as ``[a, b, ..., a]``, or ``[]`` when acyclic.

    ``a -> b`` means "a depends on b".  The search starts from the
    alphabetically smallest table and visits dependencies in sorted order, so
    the reported cycle is stable.
    """
    deps = dependencies(schema)
    white, gray, black = 0, 1, 2
    state = dict.fromkeys(deps, white)
    stack: list[str] = []

    def visit(node: str) -> list[str] | None:
        state[node] = gray
        stack.append(node)
        for parent in sorted(deps[node]):
            if state[parent] == gray:
                start = stack.index(parent)
                return [*stack[start:], parent]
            if state[parent] == white:
                found = visit(parent)
                if found is not None:
                    return found
        stack.pop()
        state[node] = black
        return None

    for name in sorted(deps):
        if state[name] == white:
            cycle = visit(name)
            if cycle is not None:
                return cycle
    return []
