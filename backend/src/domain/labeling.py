"""Lost style labels for one box of bronze bells.

The warehouse rule set encoded here is deliberately pure (no database or
HTTP imports) so the matching semantics can be unit tested directly:

1. Each bell's recording is turned into the same gain-normalized real
   cepstrum used by the observation pipeline, and its distance to every
   style's reference cepstrum center is computed.
2. Candidate styles are retained from those distances (absolute cutoff and
   optional relative margin).  A caller may also supply candidate sets or
   a distance matrix directly for deterministic scenarios.
3. The whole box is matched against the physically counted style quotas
   (``inventory``).  Feasibility and per-bell uniqueness are decided with
   exact bipartite b-matching (Dinic max-flow with quota nodes).
4. A bell earns a label only when a complete matching exists *and* every
   feasible matching assigns the same style to that bell.
5. The candidate graph splits into connected groups; inventory corrections
   only roll back and recompute the conflicting group.
"""
from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass
from typing import Any, Iterable, Sequence

import numpy as np

from src.domain.signal_frame import transform

DEFAULT_TERMS = 6
DEFAULT_CANDIDATE_DISTANCE = 0.60
DEFAULT_CANDIDATE_MARGIN: float | None = None

# ---------------------------------------------------------------------------
# Cepstral evidence
# ---------------------------------------------------------------------------


def extract_evidence(rows: Sequence[dict[str, Any]], terms: int = DEFAULT_TERMS):
    """Build style centers and per-bell aggregate cepstra from observation rows.

    Reference rows (``reading_kind == 'reference'``) define one center per
    ``profile`` from every valid reference strike.  Rows of any other kind
    belong to the box; strikes of the same ``bell`` are averaged.  A strike
    whose RMS is below the floor yields no vector (the signal is too weak to
    force a cepstrum), matching the upstream transform contract.
    """
    features: dict[str, tuple[list[float] | None, float]] = {}
    for row in rows:
        mapped, rms = transform(row, terms)
        features[row["id"]] = (
            None if mapped is None else [round(float(v), 10) for v in mapped],
            round(float(rms), 8),
        )

    reference_vectors: dict[str, list[np.ndarray]] = defaultdict(list)
    for row in rows:
        if row.get("reading_kind") == "reference":
            vector, _rms = features[row["id"]]
            if vector is None:
                raise ValueError(f"Re-record faint reference strike {row['id']}.")
            reference_vectors[str(row["profile"])].append(np.asarray(vector, dtype=float))

    centers = {
        style: [round(float(v), 8) for v in np.mean(vectors, axis=0)]
        for style, vectors in sorted(reference_vectors.items())
    }

    recordings: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        if row.get("reading_kind") == "reference":
            continue
        vector, rms = features[row["id"]]
        recordings[str(row["bell"])].append({
            "row_id": row["id"],
            "profile": row.get("profile"),
            "striker": row.get("striker"),
            "reading_kind": row.get("reading_kind"),
            "rms": rms,
            "vector": vector,
        })

    bell_vectors: dict[str, list[float] | None] = {}
    for bell, strikes in recordings.items():
        valid = [np.asarray(s["vector"], dtype=float) for s in strikes if s["vector"] is not None]
        bell_vectors[bell] = (
            [round(float(v), 8) for v in np.mean(valid, axis=0)] if valid else None
        )

    return {"features": features, "centers": centers, "recordings": dict(recordings),
            "bell_vectors": bell_vectors}


def distance_matrix(
    bell_vectors: dict[str, list[float] | None],
    centers: dict[str, list[float]],
) -> dict[str, dict[str, float | None]]:
    """Euclidean distance from each bell's aggregate cepstrum to each center."""
    matrix: dict[str, dict[str, float | None]] = {}
    for bell, vector in bell_vectors.items():
        if vector is None:
            matrix[bell] = {style: None for style in centers}
            continue
        arr = np.asarray(vector, dtype=float)
        matrix[bell] = {
            style: round(float(np.linalg.norm(arr - np.asarray(center, dtype=float))), 8)
            for style, center in centers.items()
        }
    return matrix


def select_candidates(
    distances: dict[str, float | None],
    styles: Sequence[str],
    max_distance: float = DEFAULT_CANDIDATE_DISTANCE,
    margin: float | None = DEFAULT_CANDIDATE_MARGIN,
) -> list[str]:
    """Retain candidate styles ordered by distance (ties broken by style code)."""
    ranked = sorted(
        (s for s in styles if distances.get(s) is not None),
        key=lambda s: (float(distances[s]), s),
    )
    if not ranked:
        return []
    best = float(distances[ranked[0]])
    chosen = []
    for style in ranked:
        distance = float(distances[style])
        if distance > max_distance:
            continue
        if margin is not None and distance > best + float(margin):
            continue
        chosen.append(style)
    return chosen


def build_candidate_map(
    bell_ids: Sequence[str],
    distances_by_bell: dict[str, dict[str, float | None]],
    styles: Sequence[str],
    parameters: dict[str, Any] | None = None,
    explicit: dict[str, Sequence[str]] | None = None,
) -> dict[str, list[str]]:
    parameters = parameters or {}
    max_distance = float(parameters.get("candidate_distance", DEFAULT_CANDIDATE_DISTANCE))
    margin = parameters.get("candidate_margin", DEFAULT_CANDIDATE_MARGIN)
    margin = None if margin is None else float(margin)
    candidate_map: dict[str, list[str]] = {}
    for bell in bell_ids:
        if explicit and bell in explicit:
            candidate_map[bell] = [str(s) for s in explicit[bell]]
            continue
        distances = distances_by_bell.get(bell, {})
        candidate_map[bell] = select_candidates(distances, styles, max_distance, margin)
    return candidate_map


# ---------------------------------------------------------------------------
# Exact quota-constrained matching
# ---------------------------------------------------------------------------


class _Dinic:
    """Small Dinic max-flow on integer capacities."""

    def __init__(self, n: int):
        self.n = n
        self.graph: list[list[list[int]]] = [[] for _ in range(n)]

    def add_edge(self, u: int, v: int, cap: int) -> None:
        forward = [v, cap, len(self.graph[v])]
        backward = [u, 0, len(self.graph[u])]
        self.graph[u].append(forward)
        self.graph[v].append(backward)

    def max_flow(self, source: int, sink: int) -> int:
        total = 0
        while True:
            level = [-1] * self.n
            level[source] = 0
            queue = deque([source])
            while queue:
                u = queue.popleft()
                for v, cap, _rev in self.graph[u]:
                    if cap > 0 and level[v] < 0:
                        level[v] = level[u] + 1
                        queue.append(v)
            if level[sink] < 0:
                return total
            it = [0] * self.n

            def dfs(u: int, pushed: int) -> int:
                if u == sink:
                    return pushed
                while it[u] < len(self.graph[u]):
                    edge = self.graph[u][it[u]]
                    v, cap, rev = edge
                    if cap > 0 and level[v] == level[u] + 1:
                        sent = dfs(v, min(pushed, cap))
                        if sent:
                            edge[1] -= sent
                            self.graph[v][rev][1] += sent
                            return sent
                    it[u] += 1
                return 0

            while True:
                pushed = dfs(source, 10**9)
                if not pushed:
                    break
                total += pushed


def matching_feasible(
    bell_ids: Sequence[str],
    candidate_map: dict[str, Sequence[str]],
    quota: dict[str, int],
) -> bool:
    """Whether every bell can be assigned to a candidate style with quotas.

    Network: source -> style (capacity ``quota[style]``), style -> bell
    (capacity 1 for each candidate edge), bell -> sink (capacity 1).  A
    complete matching exists iff the max flow reaches the number of bells.
    """
    bells = list(bell_ids)
    if not bells:
        return True
    styles = sorted({s for b in bells for s in candidate_map.get(b, ())} | set(quota))
    style_index = {s: i for i, s in enumerate(styles)}
    bell_index = {b: len(styles) + i for i, b in enumerate(bells)}
    source = len(styles) + len(bells)
    sink = source + 1
    flow = _Dinic(sink + 1)
    for style in styles:
        capacity = max(0, int(quota.get(style, 0)))
        if capacity:
            flow.add_edge(source, style_index[style], capacity)
    for bell in bells:
        flow.add_edge(bell_index[bell], sink, 1)
        for style in candidate_map.get(bell, ()):  # type: ignore[arg-type]
            if style in style_index:
                flow.add_edge(style_index[style], bell_index[bell], 1)
    return flow.max_flow(source, sink) == len(bells)


def connected_components(
    bell_ids: Sequence[str],
    candidate_map: dict[str, Sequence[str]],
    styles: Sequence[str] | None = None,
) -> list[dict[str, Any]]:
    """Connected components of the bipartite bell/style candidate graph."""
    style_universe = set(styles or ())
    for bell in bell_ids:
        style_universe.update(candidate_map.get(bell, ()))  # type: ignore[arg-type]
    adjacency: dict[tuple[str, str], set[tuple[str, str]]] = defaultdict(set)
    for bell in bell_ids:
        b_node = ("b", bell)
        for style in candidate_map.get(bell, ()):  # type: ignore[arg-type]
            s_node = ("s", str(style))
            adjacency[b_node].add(s_node)
            adjacency[s_node].add(b_node)
    for style in style_universe:
        adjacency.setdefault(("s", style), set())
    for bell in bell_ids:
        adjacency.setdefault(("b", bell), set())

    seen: set[tuple[str, str]] = set()
    components: list[dict[str, Any]] = []
    for start in list(adjacency):
        if start in seen:
            continue
        stack = [start]
        seen.add(start)
        nodes: set[tuple[str, str]] = set()
        while stack:
            node = stack.pop()
            nodes.add(node)
            for neighbor in adjacency[node]:
                if neighbor not in seen:
                    seen.add(neighbor)
                    stack.append(neighbor)
        comp_bells = [n[1] for n in nodes if n[0] == "b"]
        comp_styles = sorted(n[1] for n in nodes if n[0] == "s")
        components.append({"bell_ids": comp_bells, "styles": comp_styles})

    # Stable, human-readable group ids ordered by the first style/bell.
    components.sort(key=lambda c: (c["styles"][0] if c["styles"] else "~",
                                   c["bell_ids"][0] if c["bell_ids"] else "~"))
    for index, component in enumerate(components):
        component["component_id"] = f"group-{index}"
    return components


def _forced_styles_for_component(
    component: dict[str, Any],
    candidate_map: dict[str, list[str]],
    quota: dict[str, int],
) -> dict[str, dict[str, Any]]:
    bells = component["bell_ids"]
    styles = component["styles"]
    component_quota = {s: int(quota.get(s, 0)) for s in styles}
    feasible = matching_feasible(bells, candidate_map, component_quota)
    verdicts: dict[str, dict[str, Any]] = {}
    if not feasible:
        for bell in bells:
            verdicts[bell] = {
                "component_id": component["component_id"],
                "candidates": list(candidate_map.get(bell, [])),
                "possible_styles": [],
                "forced_style": None,
                "unique": False,
                "feasible": False,
            }
        return verdicts

    for bell in bells:
        possible: list[str] = []
        for style in candidate_map.get(bell, []):
            remaining_bells = [b for b in bells if b != bell]
            remaining_quota = dict(component_quota)
            remaining_quota[style] = remaining_quota.get(style, 0) - 1
            if remaining_quota[style] < 0:
                continue
            if matching_feasible(remaining_bells, candidate_map, remaining_quota):
                possible.append(style)
        forced = possible[0] if len(possible) == 1 else None
        verdicts[bell] = {
            "component_id": component["component_id"],
            "candidates": list(candidate_map.get(bell, [])),
            "possible_styles": possible,
            "forced_style": forced,
            "unique": forced is not None,
            "feasible": True,
        }
    return verdicts


def analyze(
    bell_ids: Sequence[str],
    candidate_map: dict[str, Sequence[str]],
    quota: dict[str, int],
    styles: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Solve the whole box and return group-scoped uniqueness verdicts.

    The result is the single source of truth for label issuance: a bell is
    issuable exactly when ``verdicts[bell]['forced_style']`` is non-null.
    """
    candidate_map = {b: [str(s) for s in candidate_map.get(b, ())] for b in bell_ids}
    components = connected_components(bell_ids, candidate_map, styles)
    bell_verdicts: dict[str, dict[str, Any]] = {}
    component_reports: list[dict[str, Any]] = []
    all_feasible = True
    forced_labels: dict[str, str] = {}

    for component in components:
        verdicts = _forced_styles_for_component(component, candidate_map, quota)
        bell_verdicts.update(verdicts)
        feasible = all(v["feasible"] for v in verdicts.values()) if verdicts else True
        all_feasible = all_feasible and feasible
        forced = {b: v["forced_style"] for b, v in verdicts.items() if v["forced_style"]}
        ambiguous = [b for b, v in verdicts.items() if v["feasible"] and v["forced_style"] is None]
        component["feasible"] = feasible
        component["quota_total"] = sum(max(0, int(quota.get(s, 0))) for s in component["styles"])
        component["forced"] = forced
        component["ambiguous"] = ambiguous
        component_reports.append(component)
        forced_labels.update(forced)

    return {
        "feasible": all_feasible,
        "components": component_reports,
        "bells": bell_verdicts,
        "forced_labels": forced_labels,
    }


def active_labels_extendable(
    bell_ids: Sequence[str],
    candidate_map: dict[str, Sequence[str]],
    quota: dict[str, int],
    fixed_assignments: Sequence[tuple[str, str]],
) -> bool:
    """Whether existing claimed labels remain extendable under new quotas.

    Forces every already-claimed (bell, style) edge and checks the residual
    problem.  Used by inventory correction to detect a genuine squeeze-out
    rather than merely a changed count.
    """
    remaining_bells = [b for b in bell_ids if b not in {b for b, _ in fixed_assignments}]
    remaining_quota = dict(quota)
    fixed_bells: set[str] = set()
    for bell, style in fixed_assignments:
        if bell in fixed_bells:
            return False
        fixed_bells.add(bell)
        remaining_quota[style] = remaining_quota.get(style, 0) - 1
        if remaining_quota[style] < 0:
            return False
    return matching_feasible(remaining_bells, candidate_map, remaining_quota)


# ---------------------------------------------------------------------------
# Request normalization helpers
# ---------------------------------------------------------------------------

def as_int_counts(value: Any) -> dict[str, int]:
    """Normalize several inventory spellings into ``{style: count}``."""
    if value is None:
        return {}
    if isinstance(value, dict):
        items = value.items()
    elif isinstance(value, (list, tuple)):
        items = []
        for item in value:
            if isinstance(item, dict):
                style = item.get("style", item.get("profile", item.get("name", item.get("款"))))
                count = item.get("count", item.get("quota", item.get("qty",
                              item.get("number", item.get("数量", item.get("款数"))))))
                items.append((style, count))
            elif isinstance(item, (list, tuple)) and len(item) == 2:
                items.append((item[0], item[1]))
            else:
                raise ValueError("Inventory entries must be style/count pairs.")
    else:
        raise ValueError("Inventory must be an object or a list of {style, count}.")
    counts: dict[str, int] = {}
    for style, count in items:
        if style is None:
            raise ValueError("Inventory style is required.")
        if isinstance(count, bool) or not isinstance(count, int):
            try:
                count = int(count)
            except (TypeError, ValueError) as error:
                raise ValueError(f"Inventory count for {style!r} must be an integer.") from error
        if count < 0 or count > 10000:
            raise ValueError(f"Inventory count for {style!r} must be between 0 and 10000.")
        counts[str(style)] = count
    return counts


def first_present(payload: dict[str, Any], *names: str, default: Any = None) -> Any:
    for name in names:
        if name in payload and payload[name] is not None:
            return payload[name]
    return default
