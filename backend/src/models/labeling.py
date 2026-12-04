"""SQL access for label boxes, component plans, labels and receipts."""
from uuid import uuid4

from psycopg.types.json import Jsonb


BOX_SUMMARY = (
    "id, name, dataset_id, dataset_sha256, created_by, source, parameters, "
    "inventory, inventory_revision, content_hash, plan, created_at, updated_at"
)


def insert_box(conn, payload):
    return conn.execute(
        """INSERT INTO label_boxes
           (id,name,dataset_id,dataset_sha256,created_by,source,parameters,inventory,
            inventory_revision,content_hash,plan)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,1,%s,%s)
           RETURNING """ + BOX_SUMMARY,
        (
            uuid4(), payload["name"], payload.get("dataset_id"), payload.get("dataset_sha256"),
            payload.get("created_by"), payload["source"], Jsonb(payload["parameters"]),
            Jsonb(payload["inventory"]), payload["content_hash"], Jsonb(payload.get("plan", {})),
        ),
    ).fetchone()


def get_box(conn, box_id, *, lock=False):
    clause = "SELECT * FROM label_boxes WHERE id=%s"
    if lock:
        clause += " FOR UPDATE"
    return conn.execute(clause, (box_id,)).fetchone()


def get_box_by_name(conn, name):
    return conn.execute("SELECT * FROM label_boxes WHERE name=%s", (name,)).fetchone()


def list_boxes(conn, limit, offset):
    return conn.execute(
        """SELECT b.id, b.name, b.source, b.dataset_id, b.inventory, b.inventory_revision,
                  b.created_at, b.updated_at,
                  (SELECT count(*) FROM labels l WHERE l.box_id=b.id) AS label_count,
                  (SELECT count(*) FROM labels l WHERE l.box_id=b.id AND l.status<>'voided') AS active_label_count
           FROM label_boxes b ORDER BY b.created_at DESC, b.id DESC LIMIT %s OFFSET %s""",
        (limit, offset),
    ).fetchall()


def replace_component_plans(conn, box_id, components):
    for component in components:
        conn.execute(
            """INSERT INTO label_components
               (box_id,component_id,styles,bell_ids,bell_count,status,reason,generation,plan,updated_at)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,now())
               ON CONFLICT (box_id,component_id) DO UPDATE SET
                 styles=EXCLUDED.styles, bell_ids=EXCLUDED.bell_ids, bell_count=EXCLUDED.bell_count,
                 status=EXCLUDED.status, reason=EXCLUDED.reason, generation=EXCLUDED.generation,
                 plan=EXCLUDED.plan, updated_at=now()""",
            (
                box_id, component["component_id"], Jsonb(component["styles"]),
                Jsonb(component["bell_ids"]), len(component["bell_ids"]),
                component["status"], component.get("reason"), component.get("generation", 1),
                Jsonb(component["plan"]),
            ),
        )


def list_components(conn, box_id):
    return conn.execute(
        "SELECT * FROM label_components WHERE box_id=%s ORDER BY component_id", (box_id,),
    ).fetchall()


def get_component(conn, box_id, component_id, *, lock=False):
    clause = "SELECT * FROM label_components WHERE box_id=%s AND component_id=%s"
    if lock:
        clause += " FOR UPDATE"
    return conn.execute(clause, (box_id, component_id)).fetchone()


def update_component_state(conn, box_id, component_id, status, reason, generation, plan):
    conn.execute(
        """UPDATE label_components SET status=%s, reason=%s, generation=%s, plan=%s, updated_at=now()
           WHERE box_id=%s AND component_id=%s""",
        (status, reason, generation, Jsonb(plan), box_id, component_id),
    )


def upsert_bell_verdicts(conn, box_id, bells):
    for bell in bells:
        conn.execute(
            """INSERT INTO label_box_bells (box_id,bell_id,component_id,evidence,verdict,generation,updated_at)
               VALUES (%s,%s,%s,%s,%s,%s,now())
               ON CONFLICT (box_id,bell_id) DO UPDATE SET
                 component_id=EXCLUDED.component_id, evidence=EXCLUDED.evidence,
                 verdict=EXCLUDED.verdict, generation=EXCLUDED.generation, updated_at=now()""",
            (
                box_id, bell["bell_id"], bell["component_id"], Jsonb(bell["evidence"]),
                Jsonb(bell["verdict"]), bell.get("generation", 1),
            ),
        )


def list_bell_rows(conn, box_id):
    return conn.execute(
        "SELECT * FROM label_box_bells WHERE box_id=%s", (box_id,),
    ).fetchall()


def get_bell_row(conn, box_id, bell_id):
    return conn.execute(
        "SELECT * FROM label_box_bells WHERE box_id=%s AND bell_id=%s", (box_id, bell_id),
    ).fetchone()


def insert_revision(conn, box_id, revision, request_key, counts, reason, actor_id, result):
    row_id = uuid4()
    conn.execute(
        """INSERT INTO label_inventory_revisions
           (id,box_id,revision,request_key,counts,reason,actor_id,result)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
        (row_id, box_id, revision, request_key, Jsonb(counts), reason, actor_id, Jsonb(result)),
    )
    return row_id


def next_revision(conn, box_id):
    row = conn.execute(
        "SELECT COALESCE(max(revision),0)+1 AS next FROM label_inventory_revisions WHERE box_id=%s",
        (box_id,),
    ).fetchone()
    return int(row["next"])


def get_revision_by_key(conn, box_id, request_key):
    return conn.execute(
        "SELECT * FROM label_inventory_revisions WHERE box_id=%s AND request_key=%s",
        (box_id, request_key),
    ).fetchone()


def list_revisions(conn, box_id):
    return conn.execute(
        """SELECT r.*, u.username AS actor FROM label_inventory_revisions r
           LEFT JOIN users u ON u.id=r.actor_id WHERE r.box_id=%s ORDER BY r.revision DESC""",
        (box_id,),
    ).fetchall()


def update_box_inventory(conn, box_id, inventory, revision, plan):
    conn.execute(
        """UPDATE label_boxes SET inventory=%s, inventory_revision=%s, plan=%s, updated_at=now()
           WHERE id=%s""",
        (Jsonb(inventory), revision, Jsonb(plan), box_id),
    )


def insert_label(conn, *, code, box_id, bell_id, style, component_id, generation,
                 claim_key, claimed_by):
    row = conn.execute(
        """INSERT INTO labels
           (id,code,box_id,bell_id,style,component_id,generation,status,claim_key,claimed_by)
           VALUES (%s,%s,%s,%s,%s,%s,%s,'issued',%s,%s)
           RETURNING *""",
        (uuid4(), code, box_id, bell_id, style, component_id, generation, claim_key, claimed_by),
    ).fetchone()
    return row


def get_label(conn, label_id=None, code=None, box_id=None):
    if label_id is not None:
        return conn.execute("SELECT * FROM labels WHERE id=%s", (label_id,)).fetchone()
    if box_id is not None:
        return conn.execute("SELECT * FROM labels WHERE box_id=%s AND code=%s", (box_id, code)).fetchone()
    return conn.execute("SELECT * FROM labels WHERE code=%s", (code,)).fetchone()


def get_label_by_claim_key(conn, box_id, claim_key):
    return conn.execute(
        "SELECT * FROM labels WHERE box_id=%s AND claim_key=%s", (box_id, claim_key),
    ).fetchone()


def get_active_label_for_bell(conn, box_id, bell_id, *, lock=False):
    locking = " FOR UPDATE" if lock else ""
    return conn.execute(
        "SELECT * FROM labels WHERE box_id=%s AND bell_id=%s AND status<>'voided' "
        "ORDER BY claimed_at DESC, id DESC LIMIT 1" + locking,
        (box_id, bell_id),
    ).fetchone()


def list_labels(conn, box_id, status=None, limit=200, offset=0):
    if status:
        return conn.execute(
            "SELECT * FROM labels WHERE box_id=%s AND status=%s ORDER BY claimed_at DESC, id DESC LIMIT %s OFFSET %s",
            (box_id, status, limit, offset),
        ).fetchall()
    return conn.execute(
        "SELECT * FROM labels WHERE box_id=%s ORDER BY claimed_at DESC, id DESC LIMIT %s OFFSET %s",
        (box_id, limit, offset),
    ).fetchall()


def list_component_labels(conn, box_id, component_id, active_only=True):
    sql = "SELECT * FROM labels WHERE box_id=%s AND component_id=%s"
    if active_only:
        sql += " AND status<>'voided'"
    return conn.execute(sql + " ORDER BY claimed_at, id", (box_id, component_id)).fetchall()


def active_style_counts(conn, box_id):
    return dict(conn.execute(
        "SELECT style, count(*) AS n FROM labels WHERE box_id=%s AND status<>'voided' GROUP BY style",
        (box_id,),
    ).fetchall())


def void_labels(conn, label_ids, reason):
    if not label_ids:
        return 0
    conn.execute(
        "UPDATE labels SET status='voided', voided_at=now(), void_reason=%s WHERE id = ANY(%s)",
        (reason, [str(i) for i in label_ids]),
    )
    return len(label_ids)


def attach_receipt(conn, label_id, receipt_no, payload, actor_id):
    conn.execute(
        """INSERT INTO label_receipts (box_id,label_id,receipt_no,payload,actor_id)
           SELECT box_id, id, %s, %s, %s FROM labels WHERE id=%s
           ON CONFLICT (box_id, receipt_no) DO NOTHING""",
        (receipt_no, Jsonb(payload), actor_id, label_id),
    )
    row = conn.execute("SELECT * FROM label_receipts WHERE label_id=%s ORDER BY id DESC LIMIT 1",
                       (label_id,)).fetchone()
    conn.execute(
        """UPDATE labels SET receipt_no=%s, receipt=%s, receipted_at=now(),
           status=CASE WHEN status='issued' THEN 'affixed' ELSE status END
           WHERE id=%s RETURNING *""",
        (receipt_no, Jsonb(payload), label_id),
    ).fetchone()
    return row


def get_receipt_by_no(conn, box_id, receipt_no):
    return conn.execute(
        "SELECT * FROM label_receipts WHERE box_id=%s AND receipt_no=%s", (box_id, receipt_no),
    ).fetchone()
