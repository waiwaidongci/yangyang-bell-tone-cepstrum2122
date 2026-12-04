"""Business orchestration for lost style-label issuance.

Every state-changing operation runs in one Postgres transaction guarded by a
per-box advisory lock so claim retries and inventory corrections cannot race.
"""
from __future__ import annotations

import hashlib
import json
import secrets
from datetime import datetime
from uuid import UUID, uuid4

from psycopg.types.json import Jsonb

from src.database import pool
from src.domain import labeling
from src.errors import Problem
from src.models import audit, datasets, labeling as label_model


# ---------------------------------------------------------------------------
# Serialization
# ---------------------------------------------------------------------------

def _iso(value):
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    return value


def serialize_label(row) -> dict:
    return {
        "id": str(row["id"]),
        "code": row["code"],
        "box_id": str(row["box_id"]),
        "bell_id": row["bell_id"],
        "style": row["style"],
        "component_id": row["component_id"],
        "generation": row["generation"],
        "status": row["status"],
        "claim_key": row["claim_key"],
        "claimed_by": _iso(row["claimed_by"]),
        "claimed_at": _iso(row["claimed_at"]),
        "receipt_no": row["receipt_no"],
        "receipt": row["receipt"],
        "receipted_at": _iso(row["receipted_at"]),
        "voided_at": _iso(row["voided_at"]),
        "void_reason": row["void_reason"],
    }


def serialize_component(row) -> dict:
    plan = row["plan"] if isinstance(row["plan"], dict) else json.loads(row["plan"] or "{}")
    return {
        "component_id": row["component_id"],
        "styles": row["styles"],
        "bell_ids": row["bell_ids"],
        "bell_count": row["bell_count"],
        "status": row["status"],
        "reason": row["reason"],
        "generation": row["generation"],
        "feasible": plan.get("feasible"),
        "quota_total": plan.get("quota_total"),
        "forced": plan.get("forced", {}),
        "ambiguous": plan.get("ambiguous", []),
        "plan": plan,
        "updated_at": _iso(row["updated_at"]),
    }


def serialize_bell(row) -> dict:
    verdict = row["verdict"] if isinstance(row["verdict"], dict) else json.loads(row["verdict"] or "{}")
    evidence = row["evidence"] if isinstance(row["evidence"], dict) else json.loads(row["evidence"] or "{}")
    return {
        "bell_id": row["bell_id"],
        "component_id": row["component_id"],
        "generation": row["generation"],
        "candidates": verdict.get("candidates", evidence.get("candidates", [])),
        "distances": evidence.get("distances", {}),
        "bell_vector": evidence.get("vector"),
        "possible_styles": verdict.get("possible_styles", []),
        "forced_style": verdict.get("forced_style"),
        "unique": bool(verdict.get("unique")),
        "feasible": bool(verdict.get("feasible", True)),
        "recordings": evidence.get("recordings", []),
        "evidence_source": evidence.get("source", "recordings"),
        "updated_at": _iso(row["updated_at"]),
    }


def serialize_revision(row) -> dict:
    result = row["result"] if isinstance(row["result"], dict) else json.loads(row["result"] or "{}")
    return {
        "revision": row["revision"],
        "request_key": row["request_key"],
        "counts": row["counts"],
        "reason": row["reason"],
        "actor": row["actor"] if "actor" in row.keys() else None,
        "result": result,
        "created_at": _iso(row["created_at"]),
    }


def _summary(analysis: dict) -> dict:
    verdicts = analysis["bells"]
    return {
        "feasible": analysis["feasible"],
        "bell_count": len(verdicts),
        "component_count": len(analysis["components"]),
        "forced_count": len(analysis["forced_labels"]),
        "ambiguous_count": sum(1 for v in verdicts.values() if v["feasible"] and not v["unique"]),
        "unresolved_count": sum(1 for v in verdicts.values() if not v["feasible"]),
    }


def assemble_detail(conn, box_id) -> dict:
    box = label_model.get_box(conn, box_id)
    if box is None:
        raise Problem(404, "label_box_missing", "Label box was not found.")
    components = [serialize_component(row) for row in label_model.list_components(conn, box_id)]
    bells = [serialize_bell(row) for row in label_model.list_bell_rows(conn, box_id)]
    labels = [serialize_label(row) for row in label_model.list_labels(conn, box_id, limit=5000)]
    revisions = [serialize_revision(row) for row in label_model.list_revisions(conn, box_id)]
    active = [l for l in labels if l["status"] != "voided"]
    return {
        "id": str(box["id"]),
        "name": box["name"],
        "status": "open",
        "source": box["source"],
        "dataset_id": _iso(box["dataset_id"]),
        "dataset_sha256": box["dataset_sha256"],
        "created_by": _iso(box["created_by"]),
        "parameters": box["parameters"],
        "inventory": box["inventory"],
        "inventory_revision": box["inventory_revision"],
        "plan": box["plan"],
        "created_at": _iso(box["created_at"]),
        "updated_at": _iso(box["updated_at"]),
        "counts": {
            **(box["plan"].get("summary", {}) if isinstance(box["plan"], dict) else {}),
            "labels_total": len(labels),
            "labels_active": len(active),
            "labels_voided": len(labels) - len(active),
            "styles": len(box["inventory"] or {}),
        },
        "components": components,
        "bells": bells,
        "labels": labels,
        "inventory_revisions": revisions,
    }


# ---------------------------------------------------------------------------
# Payload normalization
# ---------------------------------------------------------------------------

def _model_to_dict(data) -> dict:
    if isinstance(data, dict):
        return data
    dumped = data.model_dump()
    extra = getattr(data, "model_extra", None)
    if extra:
        dumped.update({k: v for k, v in extra.items() if k not in dumped or dumped[k] is None})
    return dumped


def _uuid(value, code="invalid_id") -> UUID:
    if isinstance(value, UUID):
        return value
    try:
        return UUID(str(value))
    except (ValueError, AttributeError) as error:
        raise Problem(422, code, f"Expected a UUID, got {value!r}.") from error


def _normalize_parameters(payload: dict) -> dict:
    raw = labeling.first_present(payload, "parameters", "params", "options", default={})
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise Problem(422, "invalid_parameters", "parameters must be an object.")
    try:
        terms = int(labeling.first_present(raw, "cepstral_terms", "terms", default=6))
        distance = float(labeling.first_present(
            raw, "candidate_distance", "distance_threshold", "max_distance",
            "candidate_threshold", default=0.6))
        margin_raw = labeling.first_present(raw, "candidate_margin", "margin", default=None)
        margin = None if margin_raw is None else float(margin_raw)
    except (TypeError, ValueError) as error:
        raise Problem(422, "invalid_parameters", str(error)) from error
    if not 3 <= terms <= 10:
        raise Problem(422, "invalid_parameters", "cepstral_terms must be between 3 and 10.")
    if not 0.0 <= distance <= 5.0:
        raise Problem(422, "invalid_parameters", "candidate_distance must be between 0 and 5.")
    if margin is not None and not 0.0 <= margin <= 2.0:
        raise Problem(422, "invalid_parameters", "candidate_margin must be between 0 and 2.")
    return {"cepstral_terms": terms, "candidate_distance": distance, "candidate_margin": margin}


def normalize_create(data) -> dict:
    payload = _model_to_dict(data)
    name = labeling.first_present(payload, "name", "box_name", "title", "box")
    if not name or not isinstance(name, str) or not name.strip():
        raise Problem(422, "invalid_label_box", "A box name is required.")
    name = name.strip()[:120]

    try:
        inventory = labeling.as_int_counts(labeling.first_present(
            payload, "inventory", "counts", "quotas", "quota", "stock",
            "inventory_counts", "actual_counts", "实盘", default={}))
    except ValueError as error:
        raise Problem(422, "invalid_inventory", str(error)) from error
    if not inventory:
        raise Problem(422, "invalid_inventory", "Provide the physically counted style counts (inventory).")

    parameters = _normalize_parameters(payload)

    dataset_id = labeling.first_present(payload, "dataset_id", "dataset", "datasetId", "batch_id", "window_id")
    dataset_id = _uuid(dataset_id, "invalid_dataset_id") if dataset_id else None

    inline_rows = labeling.first_present(payload, "rows", "observations", "recordings")
    if inline_rows is not None and not isinstance(inline_rows, list):
        raise Problem(422, "invalid_recordings", "rows/observations must be a list.")

    distances = labeling.first_present(payload, "distances", "distance_matrix", "distance_map")
    if distances is not None and not isinstance(distances, dict):
        raise Problem(422, "invalid_distances", "distances must be an object keyed by bell id.")

    candidates = labeling.first_present(payload, "candidates", "candidate_styles", "candidate_map")
    if candidates is not None and not isinstance(candidates, dict):
        raise Problem(422, "invalid_candidates", "candidates must be an object keyed by bell id.")
    if candidates:
        candidates = {str(b): [str(s) for s in styles] for b, styles in candidates.items()}

    bell_ids = labeling.first_present(payload, "bell_ids", "bells", "bellIds", "bell_list")
    if bell_ids is not None:
        if not isinstance(bell_ids, list) or not all(isinstance(b, str) for b in bell_ids):
            raise Problem(422, "invalid_bell_list", "bell_ids must be a list of strings.")
        bell_ids = [b for b in bell_ids if b]

    auto_issue = bool(labeling.first_present(payload, "auto_issue", "issue", "auto_issue_labels", default=False))
    request_key = labeling.first_present(payload, "request_key", "idempotency_key", "claim_key", "key")
    request_key = str(request_key)[:96] if request_key else None

    if not dataset_id and inline_rows is None and distances is None:
        raise Problem(422, "missing_recording_source",
                      "Provide dataset_id, inline rows/observations, or a distances matrix.")

    spec = {
        "name": name, "dataset_id": dataset_id, "inventory": inventory, "parameters": parameters,
        "bell_ids": bell_ids, "inline_rows": inline_rows, "distances": distances,
        "candidates": candidates, "auto_issue": auto_issue, "request_key": request_key,
    }
    spec["content_hash"] = hashlib.sha256(json.dumps(
        {k: v for k, v in spec.items() if k != "request_key"},
        sort_keys=True, separators=(",", ":"), default=str, allow_nan=False,
    ).encode()).hexdigest()
    return spec


def normalize_correction(data, header_key: str | None = None) -> dict:
    payload = _model_to_dict(data)
    raw_counts = labeling.first_present(
        payload, "counts", "inventory", "quotas", "quota", "inventory_counts", "actual_counts", "实盘")
    if raw_counts is None:
        raise Problem(422, "invalid_inventory", "Correction must include the corrected style counts.")
    try:
        counts = labeling.as_int_counts(raw_counts)
    except ValueError as error:
        raise Problem(422, "invalid_inventory", str(error)) from error
    if not counts:
        raise Problem(422, "invalid_inventory", "Correction counts must not be empty.")
    reason = labeling.first_present(payload, "reason", "note", "correction_reason")
    reason = str(reason)[:600] if reason else None
    key = header_key or labeling.first_present(
        payload, "request_key", "idempotency_key", "correction_key", "key")
    return {"counts": counts, "reason": reason, "request_key": str(key)[:96] if key else None}


def normalize_claim(data, header_key: str | None = None) -> dict:
    payload = _model_to_dict(data)
    bell_id = labeling.first_present(payload, "bell_id", "bell", "bellId", "item_id", "铃")
    if not bell_id or not isinstance(bell_id, str):
        raise Problem(422, "invalid_claim", "A bell_id is required to claim its label.")
    style = labeling.first_present(payload, "style", "profile", "款")
    key = header_key or labeling.first_present(
        payload, "request_key", "idempotency_key", "claim_key", "key")
    box_id = labeling.first_present(payload, "box_id", "box", "label_box_id")
    return {
        "bell_id": bell_id[:48],
        "style": str(style)[:32] if style else None,
        "request_key": str(key)[:96] if key else None,
        "box_id": _uuid(box_id, "invalid_box_id") if box_id else None,
    }


def normalize_receipt(data) -> dict:
    payload = _model_to_dict(data)
    label_id = labeling.first_present(payload, "label_id", "label", "labelId")
    label_code = labeling.first_present(payload, "label_code", "code", "sign_code", "签号", "label_code")
    receipt_no = labeling.first_present(
        payload, "receipt_no", "receipt_number", "receipt", "receipt_id", "回执号", "回执编号")
    bell_id = labeling.first_present(payload, "bell_id", "bell")
    style = labeling.first_present(payload, "style", "profile")
    note = labeling.first_present(payload, "note", "memo")
    box_id = labeling.first_present(payload, "box_id", "box")
    extra_payload = payload.get("payload") if isinstance(payload.get("payload"), dict) else {}
    receipt_payload = {**extra_payload}
    if note is not None:
        receipt_payload["note"] = str(note)[:600]
    if bell_id is not None:
        receipt_payload["bell_id"] = str(bell_id)
    if style is not None:
        receipt_payload["style"] = str(style)
    return {
        "label_id": _uuid(label_id, "invalid_label_id") if label_id else None,
        "label_code": str(label_code)[:64] if label_code else None,
        "receipt_no": str(receipt_no)[:96] if receipt_no else None,
        "box_id": _uuid(box_id, "invalid_box_id") if box_id else None,
        "payload": receipt_payload,
    }


# ---------------------------------------------------------------------------
# Plan construction from a normalized create spec
# ---------------------------------------------------------------------------

def _per_recording_distances(strike_vectors, centers):
    out = {}
    for strike in strike_vectors:
        vector = strike.get("vector")
        if vector is None:
            out[strike["row_id"]] = {s: None for s in centers}
        else:
            arr = np_asarray(vector)
            out[strike["row_id"]] = {
                s: round(float(((arr - np_asarray(c)) ** 2).sum() ** 0.5), 8)
                for s, c in centers.items()
            }
    return out


def np_asarray(values):
    import numpy as np
    return np.asarray(values, dtype=float)


def build_plan(spec: dict):
    """Resolve recordings/distances, run the solver and persist-ready structures."""
    parameters = spec["parameters"]
    inventory = spec["inventory"]
    explicit = spec["candidates"]

    if spec["distances"] is not None:
        distances_by_bell = {str(b): {str(s): (None if d is None else float(d))
                                      for s, d in styles.items()}
                             for b, styles in spec["distances"].items()}
        bell_ids = list(spec["bell_ids"] or list(distances_by_bell))
        unknown = [b for b in (spec["bell_ids"] or []) if b not in distances_by_bell]
        if unknown:
            raise Problem(422, "invalid_bell_list", f"Unknown bells in distances: {unknown}")
        styles = sorted(set(inventory) | {s for d in distances_by_bell.values() for s in d}
                        | {s for cs in (explicit or {}).values() for s in cs})
        candidate_map = labeling.build_candidate_map(
            bell_ids, distances_by_bell, styles, parameters, explicit)
        evidence_by_bell = {
            b: {
                "source": "provided_distances",
                "recordings": [],
                "vector": None,
                "distances": distances_by_bell.get(b, {}),
                "candidates": candidate_map[b],
            }
            for b in bell_ids
        }
        source = "distances"
        dataset_id = None
        dataset_sha = None
    else:
        if spec["dataset_id"] is not None:
            with pool.connection() as conn:
                dataset = datasets.retrieve(conn, spec["dataset_id"])
            if dataset is None:
                raise Problem(404, "dataset_missing", "Observation batch was not found.")
            rows = dataset["rows"]
            dataset_sha = dataset["checksum"]
            dataset_id = dataset["id"]
            source = "dataset"
        else:
            rows = spec["inline_rows"]
            dataset_id = None
            dataset_sha = hashlib.sha256(
                json.dumps(rows, sort_keys=True, separators=(",", ":"), default=str).encode()
            ).hexdigest()
            source = "rows"

        try:
            evidence = labeling.extract_evidence(rows, parameters["cepstral_terms"])
        except (ValueError, KeyError, TypeError) as error:
            raise Problem(422, "invalid_recording_rows", str(error)[:300]) from error

        centers = evidence["centers"]
        distances_by_bell = labeling.distance_matrix(evidence["bell_vectors"], centers)
        styles = sorted(set(centers) | set(inventory))
        all_bells = sorted(evidence["recordings"])
        if spec["bell_ids"]:
            missing = [b for b in spec["bell_ids"] if b not in evidence["recordings"]]
            if missing:
                raise Problem(422, "invalid_bell_list",
                              f"Bell ids not present in recordings: {missing[:5]}")
            bell_ids = list(spec["bell_ids"])
        else:
            bell_ids = all_bells

        candidate_map = labeling.build_candidate_map(
            bell_ids, distances_by_bell, styles, parameters, explicit)
        evidence_by_bell = {}
        for bell in bell_ids:
            strikes = evidence["recordings"].get(bell, [])
            recording_distances = _per_recording_distances(strikes, centers)
            enriched_recordings = []
            for strike in strikes:
                enriched = dict(strike)
                enriched["distances"] = recording_distances.get(strike["row_id"], {})
                enriched_recordings.append(enriched)
            evidence_by_bell[bell] = {
                "source": "cepstral_recordings",
                "recordings": enriched_recordings,
                "vector": evidence["bell_vectors"].get(bell),
                "distances": distances_by_bell.get(bell, {s: None for s in centers}),
                "candidates": candidate_map[bell],
            }

    analysis = labeling.analyze(bell_ids, candidate_map, inventory, styles)

    component_rows = []
    for component in analysis["components"]:
        feasible = component["feasible"]
        component_rows.append({
            **component,
            "status": "issuing" if feasible else "paused",
            "reason": None if feasible else "no_feasible_matching",
            "generation": 1,
            "plan": dict(component),
        })

    bell_rows = []
    for bell in bell_ids:
        verdict = analysis["bells"][bell]
        bell_rows.append({
            "bell_id": bell,
            "component_id": verdict["component_id"],
            "evidence": evidence_by_bell[bell],
            "verdict": verdict,
            "generation": 1,
        })

    plan_summary = _summary(analysis)
    box_plan = {"summary": plan_summary, "components": [
        {"component_id": c["component_id"], "feasible": c["feasible"],
         "forced": c["forced"], "ambiguous": c["ambiguous"]}
        for c in analysis["components"]
    ]}
    return {
        "source": source, "dataset_id": dataset_id, "dataset_sha256": dataset_sha,
        "analysis": analysis, "component_rows": component_rows, "bell_rows": bell_rows,
        "box_plan": box_plan, "candidate_map": candidate_map, "bell_ids": bell_ids,
    }


def _new_label_code() -> str:
    for _ in range(5):
        code = f"QZ-{uuid4().hex[:12].upper()}"
        return code
    return f"QZ-{secrets.token_hex(8).upper()}"


def _insert_label(conn, *, box_id, bell_id, style, component_id, generation,
                  actor_id, claim_key):
    code = _new_label_code()
    try:
        return label_model.insert_label(
            conn, code=code, box_id=box_id, bell_id=bell_id, style=style,
            component_id=component_id, generation=generation,
            claim_key=claim_key, claimed_by=actor_id)
    except Exception as error:  # unique code collision is astronomically unlikely; retry once
        if getattr(error, "sqlstate", None) == "23505" and "code" in str(error):
            return label_model.insert_label(
                conn, code=_new_label_code(), box_id=box_id, bell_id=bell_id, style=style,
                component_id=component_id, generation=generation,
                claim_key=claim_key, claimed_by=actor_id)
        raise


# ---------------------------------------------------------------------------
# Public operations
# ---------------------------------------------------------------------------

def create_box(data, actor_id):
    spec = normalize_create(data)
    built = build_plan(spec)
    with pool.connection() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                    (f"label-box-name:{spec['name']}",))
        existing = label_model.get_box_by_name(conn, spec["name"])
        if existing is not None:
            if existing["content_hash"] == spec["content_hash"]:
                return assemble_detail(conn, existing["id"]), False
            raise Problem(409, "box_name_conflict",
                          "That box name already identifies a different labeling specification.")
        box = label_model.insert_box(conn, {
            "name": spec["name"], "dataset_id": built["dataset_id"],
            "dataset_sha256": built["dataset_sha256"], "created_by": actor_id,
            "source": built["source"], "parameters": spec["parameters"],
            "inventory": spec["inventory"], "content_hash": spec["content_hash"],
            "plan": built["box_plan"],
        })
        box_id = box["id"]
        label_model.replace_component_plans(conn, box_id, built["component_rows"])
        label_model.upsert_bell_verdicts(conn, box_id, built["bell_rows"])
        audit.record(conn, actor_id, "label.box_created", box_id, {
            "source": built["source"], "bells": len(built["bell_ids"]),
            "inventory": spec["inventory"],
            "feasible": built["analysis"]["feasible"],
            "forced": len(built["analysis"]["forced_labels"]),
        })
        issued = []
        if spec["auto_issue"]:
            issued = _issue_forced(conn, box_id, actor_id, built["analysis"])
        detail = assemble_detail(conn, box_id)
    detail["auto_issued"] = [serialize_label(l) for l in issued]
    return detail, True


def list_boxes(limit, offset):
    with pool.connection() as conn:
        return label_model.list_boxes(conn, limit, offset)


def get_detail(box_id):
    with pool.connection() as conn:
        return assemble_detail(conn, box_id)


def get_evidence(box_id):
    detail = get_detail(box_id)
    return {
        "box_id": detail["id"], "name": detail["name"], "source": detail["source"],
        "dataset_id": detail["dataset_id"], "dataset_sha256": detail["dataset_sha256"],
        "parameters": detail["parameters"], "inventory": detail["inventory"],
        "inventory_revision": detail["inventory_revision"],
        "recordings": [
            {"bell_id": b["bell_id"], "component_id": b["component_id"],
             "vector": b["bell_vector"], "distances": b["distances"],
             "candidates": b["candidates"], "recording_rows": b["recordings"],
             "evidence_source": b["evidence_source"]}
            for b in detail["bells"]
        ],
        "inventory_revisions": detail["inventory_revisions"],
    }


def get_plan(box_id):
    detail = get_detail(box_id)
    return {
        "box_id": detail["id"], "inventory": detail["inventory"],
        "inventory_revision": detail["inventory_revision"], "plan": detail["plan"],
        "components": detail["components"],
        "bells": [
            {"bell_id": b["bell_id"], "component_id": b["component_id"],
             "candidates": b["candidates"], "possible_styles": b["possible_styles"],
             "forced_style": b["forced_style"], "unique": b["unique"],
             "feasible": b["feasible"]}
            for b in detail["bells"]
        ],
    }


def recompute(box_id, actor_id):
    with pool.connection() as conn:
        box = label_model.get_box(conn, box_id)
        if box is None:
            raise Problem(404, "label_box_missing", "Label box was not found.")
        bell_rows = label_model.list_bell_rows(conn, box_id)
        candidate_map = {b["bell_id"]: list(b["evidence"].get("candidates", [])) for b in bell_rows}
        analysis = labeling.analyze([b["bell_id"] for b in bell_rows], candidate_map,
                                    dict(box["inventory"]))
        for component in analysis["components"]:
            feasible = component["feasible"]
            label_model.update_component_state(
                conn, box_id, component["component_id"],
                "issuing" if feasible else "paused",
                None if feasible else "no_feasible_matching",
                int(label_model.get_component(conn, box_id, component["component_id"])["generation"]),
                dict(component))
        for bell in bell_rows:
            verdict = analysis["bells"][bell["bell_id"]]
            label_model.upsert_bell_verdicts(conn, box_id, [{
                "bell_id": bell["bell_id"], "component_id": verdict["component_id"],
                "evidence": bell["evidence"], "verdict": verdict,
                "generation": bell["generation"]}])
        label_model.update_box_inventory(conn, box_id, dict(box["inventory"]),
                                         box["inventory_revision"], {"summary": _summary(analysis)})
        audit.record(conn, actor_id, "label.recomputed", box_id,
                     {"feasible": analysis["feasible"], "forced": len(analysis["forced_labels"])})
        return assemble_detail(conn, box_id)


def _issue_forced(conn, box_id, actor_id, analysis=None, bell_ids=None):
    """Create labels for every currently forced bell in issuing groups."""
    box = label_model.get_box(conn, box_id, lock=True)
    if box is None:
        raise Problem(404, "label_box_missing", "Label box was not found.")
    if analysis is None:
        bell_rows = label_model.list_bell_rows(conn, box_id)
        candidate_map = {b["bell_id"]: list(b["evidence"].get("candidates", [])) for b in bell_rows}
        analysis = labeling.analyze([b["bell_id"] for b in bell_rows], candidate_map,
                                    dict(box["inventory"]))
    components = {c["component_id"]: c for c in label_model.list_components(conn, box_id)}
    inventory = dict(box["inventory"])
    created = []
    reused = []
    skipped = []
    target_bells = set(bell_ids) if bell_ids else None
    for bell_id, style in sorted(analysis["forced_labels"].items()):
        if target_bells is not None and bell_id not in target_bells:
            continue
        verdict = analysis["bells"][bell_id]
        cid = verdict["component_id"]
        component = components.get(cid)
        if component is None or component["status"] != "issuing":
            skipped.append({"bell_id": bell_id, "reason": "component_paused", "component_id": cid})
            continue
        existing = label_model.get_active_label_for_bell(conn, box_id, bell_id)
        if existing is not None:
            reused.append(serialize_label(existing))
            continue
        counts = label_model.active_style_counts(conn, box_id)
        if counts.get(style, 0) >= int(inventory.get(style, 0)):
            skipped.append({"bell_id": bell_id, "reason": "quota_exhausted", "style": style})
            continue
        label = _insert_label(conn, box_id=box_id, bell_id=bell_id, style=style,
                              component_id=cid, generation=int(component["generation"]),
                              actor_id=actor_id, claim_key=None)
        audit.record(conn, actor_id, "label.issued", label["id"],
                     {"box_id": str(box_id), "bell_id": bell_id, "style": style,
                      "component_id": cid, "via": "bulk_issue"})
        created.append(label)
    return created


def issue_all(box_id, actor_id, bell_ids=None):
    with pool.connection() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                     (f"label-box:{box_id}",))
        created = _issue_forced(conn, box_id, actor_id, bell_ids=bell_ids)
        detail = assemble_detail(conn, box_id)
    issued = [serialize_label(l) for l in created]
    return {**detail, "issued": issued, "issued_count": len(issued),
            "replayed_count": sum(1 for l in detail["labels"] if l["status"] != "voided")}


def claim(box_id, data, actor_id, header_key=None):
    spec = normalize_claim(data, header_key)
    if spec["box_id"] is not None and str(spec["box_id"]) != str(box_id):
        raise Problem(422, "box_mismatch", "box_id in the body does not match the URL box.")
    bell_id = spec["bell_id"]
    with pool.connection() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                     (f"label-box:{box_id}",))
        box = label_model.get_box(conn, box_id, lock=True)
        if box is None:
            raise Problem(404, "label_box_missing", "Label box was not found.")

        key = spec["request_key"]
        if key:
            prior = label_model.get_label_by_claim_key(conn, box_id, key)
            if prior is not None:
                if prior["bell_id"] != bell_id:
                    raise Problem(409, "idempotency_key_conflict",
                                  "That idempotency key was used for a different bell.")
                return serialize_label(prior), False

        active = label_model.get_active_label_for_bell(conn, box_id, bell_id, lock=True)
        if active is not None:
            return serialize_label(active), False

        bell_row = label_model.get_bell_row(conn, box_id, bell_id)
        if bell_row is None:
            raise Problem(404, "bell_missing", f"Bell {bell_id!r} is not part of this box.")
        verdict = bell_row["verdict"]
        cid = bell_row["component_id"]
        component = label_model.get_component(conn, box_id, cid, lock=True)
        if component is None:
            raise Problem(409, "component_missing", "The bell's candidate group is missing.")
        if component["status"] != "issuing":
            raise Problem(409, "component_paused",
                          f"Candidate group {cid} is paused after an inventory conflict; "
                          "its labels are recomputed before issuance resumes.", )
        forced = verdict.get("forced_style")
        if not forced:
            if not verdict.get("feasible", True):
                raise Problem(409, "no_feasible_matching",
                              "The corrected inventory admits no complete assignment for this box.")
            raise Problem(409, "assignment_not_unique",
                          "All feasible assignments must judge the same style for this bell.")
        if spec["style"] and spec["style"] != forced:
            raise Problem(409, "style_not_forced",
                          f"The unique determination for {bell_id} is {forced!r}, not {spec['style']!r}.")

        inventory = dict(box["inventory"])
        counts = label_model.active_style_counts(conn, box_id)
        if counts.get(forced, 0) >= int(inventory.get(forced, 0)):
            raise Problem(409, "quota_exhausted",
                          f"All {inventory.get(forced, 0)} slots for style {forced!r} are occupied.")

        label = _insert_label(conn, box_id=box_id, bell_id=bell_id, style=forced,
                              component_id=cid, generation=int(component["generation"]),
                              actor_id=actor_id, claim_key=key)
        audit.record(conn, actor_id, "label.claimed", label["id"],
                     {"box_id": str(box_id), "bell_id": bell_id, "style": forced,
                      "component_id": cid, "idempotency_key": key})
        return serialize_label(label), True


def record_receipt(box_id, data, actor_id):
    spec = normalize_receipt(data)
    with pool.connection() as conn:
        if box_id is None:
            if spec["label_id"] is None and not spec["label_code"]:
                raise Problem(422, "invalid_receipt", "Provide label_id or label_code for the receipt.")
            label = (label_model.get_label(conn, label_id=spec["label_id"]) if spec["label_id"]
                     else label_model.get_label(conn, code=spec["label_code"]))
            if label is None:
                raise Problem(404, "label_missing", "The receipt refers to an unknown label.")
            box_id = label["box_id"]
        else:
            if label_model.get_box(conn, box_id) is None:
                raise Problem(404, "label_box_missing", "Label box was not found.")
            if spec["label_id"] is not None:
                label = label_model.get_label(conn, label_id=spec["label_id"])
            elif spec["label_code"]:
                label = label_model.get_label(conn, box_id=box_id, code=spec["label_code"])
            else:
                raise Problem(422, "invalid_receipt", "Provide label_id or label_code for the receipt.")
        if label is None or str(label["box_id"]) != str(box_id):
            raise Problem(404, "label_missing", "The receipt refers to a label outside this box.")

        receipt_no = spec["receipt_no"] or f"RC-{label['code']}"
        existing_receipt = label_model.get_receipt_by_no(conn, box_id, receipt_no)
        if existing_receipt is not None:
            if existing_receipt["label_id"] != label["id"]:
                raise Problem(409, "receipt_number_conflict",
                              f"Receipt number {receipt_no} was already used for another label.")
            current = label_model.get_label(conn, label_id=label["id"])
            return _receipt_response(existing_receipt, current, True)

        receipt_row = label_model.attach_receipt(
            conn, label["id"], receipt_no, spec["payload"], actor_id)
        current = label_model.get_label(conn, label_id=label["id"])
        late = current["status"] == "voided"
        audit.record(conn, actor_id, "label.receipted", current["id"],
                     {"receipt_no": receipt_no, "late_after_void": late,
                      "original_code": current["code"]})
        return _receipt_response(receipt_row, current, False)


def _receipt_response(receipt_row, label_row, replayed: bool) -> dict:
    label_dict = serialize_label(label_row)
    return {
        **label_dict,
        "receipt": _serialize_receipt(receipt_row),
        "label": label_dict,
        "replayed": replayed,
        "late_after_void": label_dict["status"] == "voided",
    }


def _serialize_receipt(row) -> dict:
    return {
        "id": row["id"], "box_id": str(row["box_id"]), "label_id": str(row["label_id"]),
        "receipt_no": row["receipt_no"], "payload": row["payload"],
        "actor_id": _iso(row["actor_id"]), "received_at": _iso(row["received_at"]),
    }


def apply_correction(box_id, data, actor_id, header_key=None):
    spec = normalize_correction(data, header_key)
    with pool.connection() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                     (f"label-box:{box_id}",))
        box = label_model.get_box(conn, box_id, lock=True)
        if box is None:
            raise Problem(404, "label_box_missing", "Label box was not found.")

        key = spec["request_key"]
        if key:
            prior = label_model.get_revision_by_key(conn, box_id, key)
            if prior is not None:
                detail = assemble_detail(conn, box_id)
                return {**detail, "correction": prior["result"], "replayed": True}, False

        old_inventory = {k: int(v) for k, v in dict(box["inventory"]).items()}
        new_inventory = dict(old_inventory)
        for style, count in spec["counts"].items():
            new_inventory[style] = count

        bell_rows = label_model.list_bell_rows(conn, box_id)
        candidate_map = {b["bell_id"]: list(b["evidence"].get("candidates", [])) for b in bell_rows}
        bell_ids = [b["bell_id"] for b in bell_rows]
        analysis = labeling.analyze(bell_ids, candidate_map, new_inventory)
        analysis_by_signature = {}
        for component in analysis["components"]:
            analysis_by_signature[component["component_id"]] = component
            analysis_by_signature[frozenset(component["styles"])] = component

        component_rows = label_model.list_components(conn, box_id)
        outcomes = []
        voided_labels = []
        reissued_labels = []
        changed_styles = sorted(
            s for s, count in spec["counts"].items() if old_inventory.get(s, -1) != count)

        for comp_row in component_rows:
            cid = comp_row["component_id"]
            comp = analysis_by_signature.get(cid) or analysis_by_signature.get(
                frozenset(comp_row["styles"]))
            if comp is None:
                continue
            comp_styles = list(comp_row["styles"])
            comp_bells = list(comp_row["bell_ids"])
            touched = any(new_inventory.get(s, 0) != old_inventory.get(s, 0) for s in comp_styles)
            active = label_model.list_component_labels(conn, box_id, cid, active_only=True)
            fixed = [(l["bell_id"], l["style"]) for l in active]
            extendable = (labeling.active_labels_extendable(
                comp_bells, candidate_map, new_inventory, fixed) if active else True)
            plan_feasible = bool(comp["feasible"])
            conflict = touched and (not plan_feasible or not extendable)

            outcome = {
                "component_id": cid, "styles": comp_styles, "bell_ids": comp_bells,
                "status_before": comp_row["status"], "generation_before": comp_row["generation"],
                "touched": touched, "active_labels": len(active),
                "existing_labels_still_extendable": extendable,
                "plan_feasible": plan_feasible, "conflict": conflict,
                "voided_label_ids": [], "reissued_label_ids": [],
                "status_after": comp_row["status"], "reason_after": comp_row["reason"],
            }

            if conflict:
                ids = [l["id"] for l in active]
                label_model.void_labels(conn, ids, "inventory_correction")
                for old in active:
                    voided = serialize_label(old)
                    voided.update({"status": "voided", "void_reason": "inventory_correction"})
                    voided_labels.append(voided)
                    outcome["voided_label_ids"].append(str(old["id"]))
                    audit.record(conn, actor_id, "label.voided", old["id"], {
                        "box_id": str(box_id), "component_id": cid,
                        "reason": "inventory_correction", "request_key": key})

                new_generation = int(comp_row["generation"]) + 1
                status_after = "issuing" if plan_feasible else "paused"
                reason_after = None if plan_feasible else "corrected_inventory_has_no_solution"
                label_model.update_component_state(
                    conn, box_id, cid, status_after, reason_after, new_generation, dict(comp))
                for bell in bell_rows:
                    if bell["component_id"] != cid:
                        continue
                    verdict = analysis["bells"][bell["bell_id"]]
                    label_model.upsert_bell_verdicts(conn, box_id, [{
                        "bell_id": bell["bell_id"], "component_id": cid,
                        "evidence": bell["evidence"], "verdict": verdict,
                        "generation": new_generation}])

                if plan_feasible:
                    for bell_id, style in sorted(comp["forced"].items()):
                        label = _insert_label(
                            conn, box_id=box_id, bell_id=bell_id, style=style,
                            component_id=cid, generation=new_generation,
                            actor_id=actor_id, claim_key=None)
                        audit.record(conn, actor_id, "label.reissued", label["id"], {
                            "box_id": str(box_id), "component_id": cid,
                            "bell_id": bell_id, "style": style,
                            "reason": "inventory_conflict_recompute"})
                        reissued = serialize_label(label)
                        reissued_labels.append(reissued)
                        outcome["reissued_label_ids"].append(str(label["id"]))
                outcome["status_after"] = status_after
                outcome["reason_after"] = reason_after
            elif touched:
                status_after = "issuing" if plan_feasible else "paused"
                reason_after = None if plan_feasible else "no_feasible_matching"
                label_model.update_component_state(
                    conn, box_id, cid, status_after, reason_after,
                    int(comp_row["generation"]), dict(comp))
                for bell in bell_rows:
                    if bell["component_id"] != cid:
                        continue
                    verdict = analysis["bells"][bell["bell_id"]]
                    label_model.upsert_bell_verdicts(conn, box_id, [{
                        "bell_id": bell["bell_id"], "component_id": cid,
                        "evidence": bell["evidence"], "verdict": verdict,
                        "generation": int(comp_row["generation"])}])
                outcome["status_after"] = status_after
                outcome["reason_after"] = reason_after

            outcomes.append(outcome)

        revision = label_model.next_revision(conn, box_id)
        result = {
            "revision": revision,
            "request_key": key,
            "counts": new_inventory,
            "reason": spec["reason"],
            "changed_styles": changed_styles,
            "components": outcomes,
            "conflict_groups": [o["component_id"] for o in outcomes if o["conflict"]],
            "voided_label_ids": [l["id"] for l in voided_labels],
            "reissued_label_ids": [l["id"] for l in reissued_labels],
            "voided_count": len(voided_labels),
            "reissued_count": len(reissued_labels),
            "resumed_groups": [o["component_id"] for o in outcomes
                               if o["conflict"] and o["plan_feasible"]],
            "paused_groups": [o["component_id"] for o in outcomes
                             if o["status_after"] == "paused"],
        }
        label_model.insert_revision(conn, box_id, revision, key, new_inventory,
                                    spec["reason"], actor_id, result)
        label_model.update_box_inventory(conn, box_id, new_inventory, revision,
                                         {"summary": _summary(analysis)})
        audit.record(conn, actor_id, "label.inventory_corrected", box_id, {
            "revision": revision, "changed_styles": changed_styles,
            "conflict_groups": result["conflict_groups"],
            "voided": result["voided_count"], "reissued": result["reissued_count"]})
        detail = assemble_detail(conn, box_id)

    return {**detail, "correction": result,
            "voided_labels": voided_labels, "reissued_labels": reissued_labels,
            "replayed": False}, True
