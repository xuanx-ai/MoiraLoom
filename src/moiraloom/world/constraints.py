"""Validate the final candidate, never intermediate transaction states."""

from graphlib import CycleError, TopologicalSorter

from .records import WorldError


def validate(root, catalog, affected, cycles, check_edges):
    # The base is valid. Only new edges and edges whose endpoint lost a
    # component can violate structural constraints. Restore checks every edge.
    for rid in sorted(check_edges):
        edge = root.relation(rid)
        if edge is None:
            continue
        spec = catalog.relations[edge.kind]
        if edge.source == edge.target and not spec.self_loop:
            raise WorldError("SELF_LOOP")
        if (
            not spec.parallel
            and len(root.members("pair", edge.kind, edge.source, edge.target)) > 1
        ):
            raise WorldError("DUPLICATE_PAIR")
        for side, eid, required, limit in (
            ("out", edge.source, spec.source_requires, spec.max_out),
            ("in", edge.target, spec.target_requires, spec.max_in),
        ):
            if not set(required) <= root.members("types", eid):
                raise WorldError("ENDPOINT_TYPE")
            if limit is not None and len(root.members(side, eid, edge.kind)) > limit:
                raise WorldError("CARDINALITY")

    for kind in sorted(cycles):
        graph = TopologicalSorter()
        for edge in root.records("relation"):
            if edge.kind == kind:
                graph.add(edge.target, edge.source)
        try:
            graph.prepare()
        except CycleError as exc:
            raise WorldError("CYCLE") from exc

    for constraint in catalog.constraints:
        constraint(root, frozenset(affected))
