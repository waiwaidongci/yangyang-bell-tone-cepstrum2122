"""Unit tests for the pure label-matching semantics (no database or HTTP)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.domain import labeling as L
from src.domain.fixture import sample_rows


# ---------------------------------------------------------------------------
# Candidate retention
# ---------------------------------------------------------------------------

def test_select_candidates_uses_distance_cutoff_and_order():
    distances = {"A": 0.05, "B": 0.40, "C": 0.90}
    assert L.select_candidates(distances, ["A", "B", "C"], max_distance=0.5) == ["A", "B"]
    assert L.select_candidates(distances, ["C", "B", "A"], max_distance=0.5) == ["A", "B"]


def test_select_candidates_relative_margin():
    distances = {"A": 0.10, "B": 0.20, "C": 0.50}
    # absolute cutoff is generous; margin keeps only within 0.1 of the best
    assert L.select_candidates(distances, ["A", "B", "C"], max_distance=2.0, margin=0.1) == ["A", "B"]
    assert L.select_candidates(distances, ["A", "B", "C"], max_distance=2.0, margin=None) == ["A", "B", "C"]


def test_select_candidates_empty_when_all_too_far_or_missing():
    assert L.select_candidates({"A": None}, ["A"], max_distance=0.5) == []
    assert L.select_candidates({"A": 1.0}, ["A"], max_distance=0.5) == []


# ---------------------------------------------------------------------------
# Exact quota matching and the uniqueness rule
# ---------------------------------------------------------------------------

def test_feasible_simple_forced_chain():
    bells = ["a1", "b1", "a2"]
    candidates = {"a1": ["A"], "b1": ["B"], "a2": ["A", "B"]}
    quota = {"A": 2, "B": 1}
    assert L.matching_feasible(bells, candidates, quota)
    result = L.analyze(bells, candidates, quota, ["A", "B"])
    assert result["feasible"] is True
    # a2 is forced to A: forcing a2->B leaves b1 (only B) without a slot
    assert result["bells"]["a1"]["forced_style"] == "A"
    assert result["bells"]["b1"]["forced_style"] == "B"
    assert result["bells"]["a2"]["forced_style"] == "A"
    assert result["forced_labels"] == {"a1": "A", "b1": "B", "a2": "A"}


def test_two_swing_bells_are_ambiguous_no_label():
    bells = ["a1", "b1", "x1", "x2"]
    candidates = {"a1": ["A"], "b1": ["B"], "x1": ["A", "B"], "x2": ["A", "B"]}
    quota = {"A": 2, "B": 2}
    result = L.analyze(bells, candidates, quota, ["A", "B"])
    assert result["feasible"] is True
    assert result["bells"]["a1"]["forced_style"] == "A"
    assert result["bells"]["b1"]["forced_style"] == "B"
    for swing in ("x1", "x2"):
        verdict = result["bells"][swing]
        assert verdict["forced_style"] is None
        assert set(verdict["possible_styles"]) == {"A", "B"}
        assert verdict["unique"] is False
    assert set(result["forced_labels"]) == {"a1", "b1"}


def test_infeasible_when_quota_short():
    bells = ["p", "q"]
    candidates = {"p": ["A"], "q": ["A"]}
    result = L.analyze(bells, candidates, {"A": 1}, ["A"])
    assert result["feasible"] is False
    component = result["components"][0]
    assert component["feasible"] is False
    for bell in ("p", "q"):
        assert result["bells"][bell]["forced_style"] is None
        assert result["bells"][bell]["feasible"] is False


def test_quota_total_mismatch_is_infeasible():
    bells = ["p"]
    candidates = {"p": ["A"]}
    assert not L.matching_feasible(bells, candidates, {"A": 0})
    assert L.matching_feasible([], {}, {})


# ---------------------------------------------------------------------------
# Connected groups partition the candidate graph
# ---------------------------------------------------------------------------

def test_connected_components_split_independent_groups():
    bells = ["g1a", "g1b", "g2c", "g2d"]
    candidates = {
        "g1a": ["A", "B"], "g1b": ["B"],
        "g2c": ["C"], "g2d": ["C", "D"],
    }
    components = L.connected_components(bells, candidates, ["A", "B", "C", "D"])
    groups = [sorted(c["styles"]) for c in components]
    assert groups == [["A", "B"], ["C", "D"]]
    # A/B group balances exactly (2 bells, A1 B1). C/D group has C1 D0 but two
    # bells and g2c only accepts C -> no complete matching.
    result = L.analyze(bells, candidates, {"A": 1, "B": 1, "C": 1, "D": 0},
                       ["A", "B", "C", "D"])
    by_styles = {tuple(c["styles"]): c for c in result["components"]}
    assert by_styles[("A", "B")]["feasible"] is True
    assert by_styles[("C", "D")]["feasible"] is False


def test_correction_squeeze_detected_via_extendability():
    # Old issued labels a1->A, a2->A, b1->B under A2 B1.
    bells = ["a1", "b1", "a2"]
    candidates = {"a1": ["A"], "b1": ["B"], "a2": ["A", "B"]}
    old_quota = {"A": 2, "B": 1}
    assert L.active_labels_extendable(
        bells, candidates, old_quota, [("a1", "A"), ("a2", "A"), ("b1", "B")])
    # Recount A1 B2: the two old A labels overflow slot A.
    new_quota = {"A": 1, "B": 2}
    assert not L.active_labels_extendable(
        bells, candidates, new_quota, [("a1", "A"), ("a2", "A"), ("b1", "B")])
    # After voiding everything, the fresh unique determination flips a2 to B.
    result = L.analyze(bells, candidates, new_quota, ["A", "B"])
    assert result["forced_labels"] == {"a1": "A", "b1": "B", "a2": "B"}


def test_existing_labels_still_extendable_after_count_increase():
    bells = ["a1", "b1", "a2"]
    candidates = {"a1": ["A"], "b1": ["B"], "a2": ["A", "B"]}
    new_quota = {"A": 2, "B": 2}
    assert L.active_labels_extendable(
        bells, candidates, new_quota, [("a1", "A"), ("a2", "A"), ("b1", "B")])


# ---------------------------------------------------------------------------
# Cepstral evidence on the deterministic synthetic sample
# ---------------------------------------------------------------------------

def test_fixture_evidence_produces_centers_and_distances():
    rows = sample_rows()
    evidence = L.extract_evidence(rows, 6)
    assert set(evidence["centers"]) == {"short", "rounded", "open"}
    assert len(evidence["centers"]["short"]) == 6
    # 42 replica bells grouped from the 126 non-reference strikes
    assert len(evidence["recordings"]) == 42
    matrix = L.distance_matrix(evidence["bell_vectors"], evidence["centers"])
    assert all(set(d) == {"short", "rounded", "open"} for d in matrix.values())
    # Strongly separated bells are candidates for their acoustically closest style
    close = min(matrix["rep-1-7"].items(), key=lambda kv: kv[1])
    assert close[0] == "rounded" and close[1] < 0.05


def test_as_int_counts_accepts_warehouse_spellings():
    assert L.as_int_counts({"A": 2, "B": 1}) == {"A": 2, "B": 1}
    assert L.as_int_counts([{"style": "A", "count": 3}, {"profile": "B", "quota": 2}]) == {"A": 3, "B": 2}
    assert L.as_int_counts([["A", 4]]) == {"A": 4}
    try:
        L.as_int_counts({"A": -1})
        assert False, "negative counts must fail"
    except ValueError:
        pass
