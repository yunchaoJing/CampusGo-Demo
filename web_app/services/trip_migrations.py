import secrets

from ..storage import now

MIGRATION_1 = """
CREATE TABLE trip_signing_key (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    secret TEXT NOT NULL
);
CREATE TABLE trip_plans (
    id TEXT PRIMARY KEY NOT NULL,
    user_id INTEGER NOT NULL REFERENCES users(id),
    current_revision INTEGER NOT NULL CHECK (current_revision >= 1),
    status TEXT NOT NULL CHECK (status IN ('active', 'deleted')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (id, user_id),
    FOREIGN KEY (id, current_revision) REFERENCES trip_plan_revisions(plan_id, revision_number)
        DEFERRABLE INITIALLY DEFERRED
);
CREATE INDEX trip_plans_owner ON trip_plans(user_id, status, updated_at, id);
CREATE TABLE trip_plan_proposals (
    id TEXT PRIMARY KEY NOT NULL,
    user_id INTEGER NOT NULL REFERENCES users(id),
    trip_id TEXT,
    kind TEXT NOT NULL CHECK (kind IN ('create', 'edit', 'restore')),
    base_revision_no INTEGER,
    restored_from_revision_no INTEGER,
    status TEXT NOT NULL CHECK (status IN ('pending', 'applied', 'discarded')),
    candidate_json TEXT NOT NULL,
    diff_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    decided_at TEXT,
    applied_trip_id TEXT,
    applied_revision_no INTEGER,
    CHECK (
        (kind = 'create' AND trip_id IS NULL AND base_revision_no IS NULL)
        OR (kind IN ('edit', 'restore') AND trip_id IS NOT NULL AND base_revision_no IS NOT NULL)
    ),
    CHECK ((kind = 'restore') = (restored_from_revision_no IS NOT NULL)),
    CHECK ((status = 'applied' AND applied_trip_id IS NOT NULL AND applied_revision_no IS NOT NULL)
        OR (status != 'applied' AND applied_trip_id IS NULL AND applied_revision_no IS NULL)),
    FOREIGN KEY (trip_id, user_id) REFERENCES trip_plans(id, user_id),
    FOREIGN KEY (applied_trip_id, user_id) REFERENCES trip_plans(id, user_id),
    FOREIGN KEY (trip_id, base_revision_no) REFERENCES trip_plan_revisions(plan_id, revision_number),
    FOREIGN KEY (trip_id, restored_from_revision_no) REFERENCES trip_plan_revisions(plan_id, revision_number),
    FOREIGN KEY (applied_trip_id, applied_revision_no) REFERENCES trip_plan_revisions(plan_id, revision_number),
    UNIQUE (id, user_id)
);
CREATE INDEX trip_proposals_owner ON trip_plan_proposals(user_id, created_at, id);
CREATE TABLE trip_plan_revisions (
    id TEXT NOT NULL UNIQUE,
    plan_id TEXT NOT NULL REFERENCES trip_plans(id),
    revision_number INTEGER NOT NULL CHECK (revision_number >= 1),
    parent_revision_no INTEGER,
    restored_from_revision_no INTEGER,
    reason TEXT NOT NULL CHECK (reason IN ('create', 'edit', 'restore')),
    applied_proposal_id TEXT NOT NULL UNIQUE REFERENCES trip_plan_proposals(id),
    created_at TEXT NOT NULL,
    change_summary TEXT NOT NULL,
    snapshot_fields_json TEXT NOT NULL,
    PRIMARY KEY (plan_id, revision_number),
    CHECK ((revision_number = 1 AND parent_revision_no IS NULL)
        OR (revision_number > 1 AND parent_revision_no IS NOT NULL AND parent_revision_no = revision_number - 1)),
    FOREIGN KEY (plan_id, parent_revision_no) REFERENCES trip_plan_revisions(plan_id, revision_number),
    FOREIGN KEY (plan_id, restored_from_revision_no) REFERENCES trip_plan_revisions(plan_id, revision_number)
);
CREATE TABLE trip_stops (
    plan_id TEXT NOT NULL,
    revision_number INTEGER NOT NULL,
    id TEXT NOT NULL,
    sequence INTEGER NOT NULL CHECK (sequence BETWEEN 1 AND 20),
    data_json TEXT NOT NULL,
    PRIMARY KEY (plan_id, revision_number, id),
    UNIQUE (plan_id, revision_number, sequence),
    FOREIGN KEY (plan_id, revision_number) REFERENCES trip_plan_revisions(plan_id, revision_number)
);
CREATE TABLE trip_legs (
    plan_id TEXT NOT NULL,
    revision_number INTEGER NOT NULL,
    id TEXT NOT NULL,
    from_stop_id TEXT NOT NULL,
    to_stop_id TEXT NOT NULL,
    route_status TEXT NOT NULL CHECK (route_status IN ('pending', 'available', 'unavailable')),
    data_json TEXT NOT NULL,
    PRIMARY KEY (plan_id, revision_number, id),
    UNIQUE (plan_id, revision_number, from_stop_id, to_stop_id),
    CHECK (from_stop_id != to_stop_id),
    FOREIGN KEY (plan_id, revision_number, from_stop_id) REFERENCES trip_stops(plan_id, revision_number, id),
    FOREIGN KEY (plan_id, revision_number, to_stop_id) REFERENCES trip_stops(plan_id, revision_number, id)
);
CREATE TABLE trip_alerts (
    plan_id TEXT NOT NULL,
    revision_number INTEGER NOT NULL,
    id TEXT NOT NULL,
    leg_id TEXT NOT NULL,
    data_json TEXT NOT NULL,
    PRIMARY KEY (plan_id, revision_number, id),
    FOREIGN KEY (plan_id, revision_number, leg_id) REFERENCES trip_legs(plan_id, revision_number, id)
);
CREATE TABLE trip_proposal_requests (
    user_id INTEGER NOT NULL,
    scope TEXT NOT NULL,
    request_key TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    proposal_id TEXT NOT NULL,
    PRIMARY KEY (user_id, scope, request_key),
    FOREIGN KEY (proposal_id, user_id) REFERENCES trip_plan_proposals(id, user_id)
);
"""


def migrate(conn):
    conn.execute(
        "CREATE TABLE IF NOT EXISTS trip_schema_migrations ("
        "version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
    )
    if conn.execute("SELECT 1 FROM trip_schema_migrations WHERE version = 1").fetchone():
        return
    for statement in MIGRATION_1.strip().rstrip(";").split(";"):
        conn.execute(statement)
    conn.execute("INSERT INTO trip_signing_key VALUES (1, ?)", (secrets.token_hex(32),))
    conn.execute("INSERT INTO trip_schema_migrations VALUES (1, ?)", (now(),))
