"""Create the three local accounts, deterministic observations and a label box once."""
import json
import logging

from src.config import settings
from src.database import pool
from src.domain.contract import SAMPLE_FILE
from src.domain.fixture import sample_rows
from src.enums import Role
from src.models import datasets, users
from src.schemas.datasets import DatasetInput
from src.schemas.labels import LabelBoxCreate
from src.security import password_digest
from src.services.datasets import prepare
from src.services import labeling as label_service

logger = logging.getLogger(__name__)
LABEL_BOX_NAME = "qianzhou-bronze-chime-c11-label-box"
# The synthetic sample ships 3 styles with 14 replica bells each (42 lost labels).
DEMO_INVENTORY = {"short": 14, "rounded": 14, "open": 14}


def seed_label_box(dataset_id) -> dict | None:
    """Idempotently create the demonstration 款签 box; never blocks account/dataset seed."""
    try:
        detail, created = label_service.create_box(LabelBoxCreate(
            name=LABEL_BOX_NAME,
            dataset_id=dataset_id,
            inventory=DEMO_INVENTORY,
        ), None)
        logger.info("Demo label box %s (%s)", LABEL_BOX_NAME, "created" if created else "reused")
        return {"id": detail["id"], "created": created,
                "feasible": detail["plan"].get("summary", {}).get("feasible"),
                "forced": detail["counts"].get("forced_count")}
    except Exception:
        logger.exception("Demo label box seed failed")
        return None


def seed():
    if len(settings.demo_password) < 12:
        raise RuntimeError("Set DEMO_PASSWORD before seeding.")
    rows, checksum = prepare(DatasetInput(name=SAMPLE_FILE, rows=sample_rows()))
    with pool.connection() as conn:
        for role in Role:
            if users.by_username(conn, role.value) is None:
                users.insert(conn, role.value, role.value, password_digest(settings.demo_password))
        item, _created = datasets.insert(conn, SAMPLE_FILE, checksum, rows, None)
        dataset_id = item["id"]
        counts = conn.execute(
            "SELECT (SELECT count(*) FROM users) AS users, (SELECT count(*) FROM datasets) AS datasets"
        ).fetchone()
    label_box = seed_label_box(dataset_id)
    return {**counts, "label_box": label_box}


if __name__ == "__main__":
    pool.open(wait=True)
    try:
        print(json.dumps(seed(), default=str))
    finally:
        pool.close()
