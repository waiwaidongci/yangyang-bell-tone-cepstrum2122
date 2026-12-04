-- 款签发放：发签箱、候选/配法计划、款签、盘点更正与贴签回执。
CREATE TABLE label_boxes (
    id uuid PRIMARY KEY,
    name text NOT NULL UNIQUE,
    dataset_id uuid REFERENCES datasets(id),
    dataset_sha256 char(64),
    created_by uuid REFERENCES users(id),
    source text NOT NULL DEFAULT 'dataset' CHECK (source IN ('dataset','rows','distances')),
    parameters jsonb NOT NULL,
    inventory jsonb NOT NULL,
    inventory_revision integer NOT NULL DEFAULT 1 CHECK (inventory_revision >= 1),
    content_hash char(64) NOT NULL,
    plan jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE label_components (
    box_id uuid NOT NULL REFERENCES label_boxes(id) ON DELETE CASCADE,
    component_id text NOT NULL,
    styles jsonb NOT NULL,
    bell_ids jsonb NOT NULL,
    bell_count integer NOT NULL CHECK (bell_count >= 0),
    status text NOT NULL CHECK (status IN ('issuing','paused')),
    reason text,
    generation integer NOT NULL DEFAULT 1 CHECK (generation >= 1),
    plan jsonb NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (box_id, component_id)
);

CREATE TABLE label_box_bells (
    box_id uuid NOT NULL REFERENCES label_boxes(id) ON DELETE CASCADE,
    bell_id text NOT NULL,
    component_id text NOT NULL,
    evidence jsonb NOT NULL,
    verdict jsonb NOT NULL,
    generation integer NOT NULL DEFAULT 1 CHECK (generation >= 1),
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (box_id, bell_id)
);

CREATE TABLE label_inventory_revisions (
    id uuid PRIMARY KEY,
    box_id uuid NOT NULL REFERENCES label_boxes(id) ON DELETE CASCADE,
    revision integer NOT NULL,
    request_key text,
    counts jsonb NOT NULL,
    reason text,
    actor_id uuid REFERENCES users(id),
    result jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (box_id, revision),
    UNIQUE (box_id, request_key)
);

CREATE TABLE labels (
    id uuid PRIMARY KEY,
    code text NOT NULL UNIQUE,
    box_id uuid NOT NULL REFERENCES label_boxes(id) ON DELETE CASCADE,
    bell_id text NOT NULL,
    style text NOT NULL,
    component_id text NOT NULL,
    generation integer NOT NULL CHECK (generation >= 1),
    status text NOT NULL DEFAULT 'issued' CHECK (status IN ('issued','affixed','voided')),
    claim_key text,
    claimed_by uuid REFERENCES users(id),
    claimed_at timestamptz NOT NULL DEFAULT now(),
    receipt_no text,
    receipt jsonb,
    receipted_at timestamptz,
    voided_at timestamptz,
    void_reason text,
    UNIQUE (box_id, claim_key)
);

-- A bell holds at most one live (issued or affixed) label; voided labels stay as history.
CREATE UNIQUE INDEX labels_active_bell ON labels(box_id, bell_id) WHERE status <> 'voided';
CREATE INDEX labels_box_status ON labels(box_id, status);
CREATE INDEX labels_box_bell ON labels(box_id, bell_id);
CREATE INDEX labels_component ON labels(box_id, component_id, status);

CREATE TABLE label_receipts (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    box_id uuid NOT NULL REFERENCES label_boxes(id) ON DELETE CASCADE,
    label_id uuid NOT NULL REFERENCES labels(id) ON DELETE CASCADE,
    receipt_no text NOT NULL,
    payload jsonb NOT NULL,
    actor_id uuid REFERENCES users(id),
    received_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (box_id, receipt_no)
);

CREATE INDEX label_receipts_label ON label_receipts(label_id);
CREATE INDEX label_revisions_box ON label_inventory_revisions(box_id, revision DESC);
