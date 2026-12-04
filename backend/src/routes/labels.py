"""HTTP surface for the lost style-label (款签) workflow.

The canonical resource is ``/api/label-boxes``.  The same handlers are also
mounted under the warehouse-vocabulary prefixes and action aliases so the
handoff contract can be driven through either naming.  Mutations require the
analyst role (the workshop's import/computation operator); reads accept any
authenticated account, matching the rest of the API.
"""
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Response

from src.enums import Role
from src.errors import Problem
from src.security import current_user, require
from src.schemas.labels import (
    ClaimInput,
    InventoryCorrectionInput,
    IssueInput,
    LabelBoxCreate,
    ReceiptInput,
)
from src.services import labeling as service

router = APIRouter(tags=["Style label issuance (款签)"])

WriteUser = Depends(require(Role.ANALYST))
ReadUser = Depends(current_user)
KeyHeader = Annotated[str | None, Header(alias="Idempotency-Key", min_length=1, max_length=96)]

# Resource prefixes the handoff narrative might use; the canonical one is first.
PREFIXES = ("/label-boxes", "/bell-label-boxes", "/bell-labels",
            "/style-label-boxes", "/labeling-boxes", "/boxes")


def mount(handler, suffixes, methods, *, status_code=200):
    """Register one handler on every resource prefix x action-suffix alias."""
    for prefix in PREFIXES:
        for suffix in suffixes:
            router.add_api_route(
                f"{prefix}{suffix}", handler, methods=list(methods), status_code=status_code,
            )


# ---------------------------------------------------------------------------
# Collection
# ---------------------------------------------------------------------------

def list_label_boxes(
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    offset: Annotated[int, Query(ge=0)] = 0,
    _user=ReadUser,
):
    return service.list_boxes(limit, offset)


mount(list_label_boxes, [""], ("GET",))


def create_label_box(data: LabelBoxCreate, response: Response, user=WriteUser):
    detail, created = service.create_box(data, user["id"])
    if not created:
        response.status_code = 200
    return detail


mount(create_label_box, [""], ("POST",), status_code=201)


# ---------------------------------------------------------------------------
# Box read-back / plan / recompute
# ---------------------------------------------------------------------------

def get_label_box(box_id: UUID, _user=ReadUser):
    return service.get_detail(box_id)


mount(get_label_box, ["/{box_id}"], ("GET",))


def label_box_evidence(box_id: UUID, _user=ReadUser):
    return service.get_evidence(box_id)


mount(label_box_evidence,
      ["/{box_id}/evidence", "/{box_id}/readback", "/{box_id}/recordings", "/{box_id}/trace"],
      ("GET",))


def label_box_plan(box_id: UUID, _user=ReadUser):
    return service.get_plan(box_id)


mount(label_box_plan, ["/{box_id}/plan", "/{box_id}/match", "/{box_id}/evaluation"], ("GET",))


def recompute_label_box(box_id: UUID, user=WriteUser):
    return service.recompute(box_id, user["id"])


mount(recompute_label_box,
      ["/{box_id}/recompute", "/{box_id}/plan", "/{box_id}/evaluate",
       "/{box_id}/match", "/{box_id}/recalculate"],
      ("POST",))


# ---------------------------------------------------------------------------
# Labels: list / claim / bulk issue / detail
# ---------------------------------------------------------------------------

def list_box_labels(
    box_id: UUID,
    response: Response,
    status: str | None = Query(default=None, pattern="^(issued|affixed|voided)$"),
    limit: Annotated[int, Query(ge=1, le=5000)] = 200,
    offset: Annotated[int, Query(ge=0)] = 0,
    _user=ReadUser,
):
    detail = service.get_detail(box_id)
    labels = detail["labels"]
    if status:
        labels = [l for l in labels if l["status"] == status]
    response.headers["X-Total-Count"] = str(len(labels))
    return labels[offset:offset + limit]


mount(list_box_labels, ["/{box_id}/labels", "/{box_id}/signs"], ("GET",))


def list_all_labels(
    response: Response,
    limit: Annotated[int, Query(ge=1, le=5000)] = 200,
    offset: Annotated[int, Query(ge=0)] = 0,
    _user=ReadUser,
):
    from src.database import pool
    from src.models import labeling as label_model
    with pool.connection() as conn:
        rows = conn.execute(
            "SELECT * FROM labels ORDER BY claimed_at DESC, id DESC LIMIT %s OFFSET %s",
            (limit, offset),
        ).fetchall()
        total = conn.execute("SELECT count(*) AS n FROM labels").fetchone()["n"]
    response.headers["X-Total-Count"] = str(total)
    return [service.serialize_label(r) for r in rows]


router.add_api_route("/labels", list_all_labels, methods=["GET"])


def claim_label(box_id: UUID, data: ClaimInput, response: Response,
                key: KeyHeader = None, user=WriteUser):
    label, created = service.claim(box_id, data, user["id"], key)
    if not created:
        response.status_code = 200
    return {**label, "label": label, "created": created, "replayed": not created}


mount(claim_label,
      ["/{box_id}/labels", "/{box_id}/claims", "/{box_id}/claim", "/{box_id}/signs"],
      ("POST",), status_code=201)


def issue_forced_labels(box_id: UUID, data: IssueInput | None = None, user=WriteUser):
    bell_ids = data.bell_ids if data is not None else None
    return service.issue_all(box_id, user["id"], bell_ids)


mount(issue_forced_labels,
      ["/{box_id}/issue", "/{box_id}/issue-labels", "/{box_id}/issue-forced",
       "/{box_id}/dispatch", "/{box_id}/assign"],
      ("POST",))


def get_box_label(box_id: UUID, label_id: UUID, _user=ReadUser):
    detail = service.get_detail(box_id)
    for label in detail["labels"]:
        if label["id"] == str(label_id):
            return label
    raise Problem(404, "label_missing", "Label was not found in this box.")


mount(get_box_label, ["/{box_id}/labels/{label_id}"], ("GET",))


def get_label_global(label_id: UUID, _user=ReadUser):
    from src.database import pool
    from src.models import labeling as label_model
    with pool.connection() as conn:
        row = label_model.get_label(conn, label_id=label_id)
    if row is None:
        raise Problem(404, "label_missing", "Label was not found.")
    return service.serialize_label(row)


router.add_api_route("/labels/{label_id}", get_label_global, methods=["GET"])


def claim_label_global(data: ClaimInput, response: Response, key: KeyHeader = None,
                       user=WriteUser):
    if data.box_id is None:
        raise Problem(422, "invalid_claim", "box_id is required for the global claim route.")
    label, created = service.claim(data.box_id, data, user["id"], key)
    if not created:
        response.status_code = 200
    return {**label, "label": label, "created": created, "replayed": not created}


router.add_api_route("/labels/claim", claim_label_global, methods=["POST"], status_code=201)
router.add_api_route("/labels", claim_label_global, methods=["POST"], status_code=201)

# 签 vocabulary aliases (签 = style label/sign)
router.add_api_route("/signs", list_all_labels, methods=["GET"])
router.add_api_route("/signs/claim", claim_label_global, methods=["POST"], status_code=201)
router.add_api_route("/signs", claim_label_global, methods=["POST"], status_code=201)


# ---------------------------------------------------------------------------
# Affixing receipts (贴签回执)
# ---------------------------------------------------------------------------

def post_receipt(box_id: UUID, data: ReceiptInput, response: Response, user=WriteUser):
    result = service.record_receipt(box_id, data, user["id"])
    if result.get("replayed"):
        response.status_code = 200
    return result


mount(post_receipt,
      ["/{box_id}/receipts", "/{box_id}/receipt", "/{box_id}/label-receipts"],
      ("POST",), status_code=201)


def post_label_receipt(box_id: UUID, label_id: UUID, data: ReceiptInput,
                       response: Response, user=WriteUser):
    data.label_id = label_id
    result = service.record_receipt(box_id, data, user["id"])
    if result.get("replayed"):
        response.status_code = 200
    return result


mount(post_label_receipt, ["/{box_id}/labels/{label_id}/receipts"], ("POST",), status_code=201)


def post_receipt_global(data: ReceiptInput, response: Response, user=WriteUser):
    result = service.record_receipt(data.box_id, data, user["id"])
    if result.get("replayed"):
        response.status_code = 200
    return result


router.add_api_route("/label-receipts", post_receipt_global, methods=["POST"], status_code=201)
router.add_api_route("/sign-receipts", post_receipt_global, methods=["POST"], status_code=201)


# ---------------------------------------------------------------------------
# Inventory correction (盘点更正) and conflict reconciliation
# ---------------------------------------------------------------------------

def correct_inventory(box_id: UUID, data: InventoryCorrectionInput,
                      key: KeyHeader = None, user=WriteUser):
    result, _created = service.apply_correction(box_id, data, user["id"], key)
    return result


mount(correct_inventory,
      ["/{box_id}/inventory", "/{box_id}/inventory-correction",
       "/{box_id}/inventory-corrections", "/{box_id}/corrections", "/{box_id}/reconcile"],
      ("PUT", "POST"))


def correct_inventory_global(data: InventoryCorrectionInput, key: KeyHeader = None,
                            user=WriteUser):
    if data.box_id is None:
        raise Problem(422, "invalid_inventory", "box_id is required for the correction route.")
    result, _created = service.apply_correction(data.box_id, data, user["id"], key)
    return result


router.add_api_route("/inventory-corrections", correct_inventory_global,
                     methods=["POST"], status_code=201)


# ---------------------------------------------------------------------------
# Run-scoped creation: reuse a completed computation's dataset and parameters
# ---------------------------------------------------------------------------

def create_label_box_for_run(run_id: UUID, data: LabelBoxCreate, response: Response,
                             user=WriteUser):
    from src.database import pool
    from src.models import runs as runs_model
    with pool.connection() as conn:
        run = runs_model.require_run(conn, run_id)
    data.dataset_id = run["dataset_id"]
    if data.parameters is None:
        run_params = run["parameters"] if isinstance(run["parameters"], dict) else {}
        terms = run_params.get("cepstral_terms", 6)
        data.parameters = {"cepstral_terms": terms}
    if not data.name or not data.name.strip():
        data.name = f"run-{str(run_id)[:8]}-label-box"
    detail, created = service.create_box(data, user["id"])
    if not created:
        response.status_code = 200
    return detail


router.add_api_route("/runs/{run_id}/label-boxes", create_label_box_for_run,
                     methods=["POST"], status_code=201)
