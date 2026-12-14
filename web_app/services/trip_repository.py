import json
from contextlib import contextmanager
from uuid import uuid4

from .. import storage
from ..schemas.trips import TripSnapshot
from .trip_migrations import migrate


@contextmanager
def transaction(*, write=False):
    with storage.connection() as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield conn


def init_trip_storage():
    with transaction(write=True) as conn:
        migrate(conn)


def encode(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


class TripRepository:
    def __init__(self, conn):
        self.conn = conn

    def plan(self, user_id, trip_id):
        return self.conn.execute(
            "SELECT * FROM trip_plans WHERE user_id=? AND id=? AND status='active'",
            (user_id, trip_id),
        ).fetchone()

    def plans(self, user_id, limit, before=None):
        return self.conn.execute(
            """
            SELECT p.*, r.snapshot_fields_json,
                (SELECT COUNT(*) FROM trip_stops s
                 WHERE s.plan_id=p.id AND s.revision_number=p.current_revision) AS stop_count
            FROM trip_plans p JOIN trip_plan_revisions r
                ON (r.plan_id, r.revision_number)=(p.id, p.current_revision)
            WHERE p.user_id=? AND p.status='active' AND ( ? IS NULL OR (p.updated_at,p.id) < (?,?) )
            ORDER BY p.updated_at DESC, p.id DESC LIMIT ?
            """,
            (user_id, before[0] if before else None, *(before or (None, None)), limit),
        ).fetchall()

    def revision(self, trip_id, version):
        return self.conn.execute(
            "SELECT * FROM trip_plan_revisions WHERE plan_id=? AND revision_number=?",
            (trip_id, version),
        ).fetchone()

    def revisions(self, trip_id, limit, before=None):
        return self.conn.execute(
            """
            SELECT * FROM trip_plan_revisions
            WHERE plan_id=? AND (? IS NULL OR revision_number < ?)
            ORDER BY revision_number DESC LIMIT ?
            """,
            (trip_id, before, before, limit),
        ).fetchall()

    def snapshot(self, revision):
        key = (revision["plan_id"], revision["revision_number"])
        fields = json.loads(revision["snapshot_fields_json"])
        fields["stops"] = [json.loads(row[0]) for row in self.conn.execute(
            "SELECT data_json FROM trip_stops WHERE (plan_id,revision_number)=(?,?) ORDER BY sequence", key,
        )]
        fields["legs"] = [json.loads(row[0]) for row in self.conn.execute(
            """
            SELECT l.data_json FROM trip_legs l
            JOIN trip_stops s ON (s.plan_id,s.revision_number,s.id)=(l.plan_id,l.revision_number,l.from_stop_id)
            WHERE (l.plan_id,l.revision_number)=(?,?) ORDER BY s.sequence
            """, key,
        )]
        fields["alerts"] = [json.loads(row[0]) for row in self.conn.execute(
            """
            SELECT a.data_json FROM trip_alerts a
            JOIN trip_legs l ON (l.plan_id,l.revision_number,l.id)=(a.plan_id,a.revision_number,a.leg_id)
            JOIN trip_stops s ON (s.plan_id,s.revision_number,s.id)=(l.plan_id,l.revision_number,l.from_stop_id)
            WHERE (a.plan_id,a.revision_number)=(?,?) ORDER BY s.sequence,a.id
            """, key,
        )]
        return TripSnapshot.model_validate(fields)

    def proposal(self, user_id, proposal_id):
        return self.conn.execute(
            """
            SELECT pp.* FROM trip_plan_proposals pp
            LEFT JOIN trip_plans p ON p.id=COALESCE(pp.trip_id,pp.applied_trip_id)
            WHERE pp.user_id=? AND pp.id=? AND (p.id IS NULL OR p.status='active')
            """,
            (user_id, proposal_id),
        ).fetchone()

    def proposals(self, user_id, limit, before, trip_id, status, now):
        timestamp, last_id = before or (None, None)
        return self.conn.execute(
            """
            SELECT pp.*,
                CASE WHEN pp.status='pending' AND pp.expires_at <= ? THEN 'expired'
                     ELSE pp.status END AS effective_status
            FROM trip_plan_proposals pp
            LEFT JOIN trip_plans p ON p.id=COALESCE(pp.trip_id,pp.applied_trip_id)
            WHERE pp.user_id=? AND (p.id IS NULL OR p.status='active')
                AND (? IS NULL OR p.id=?)
                AND (? IS NULL OR (pp.created_at,pp.id)<(?,?))
                AND (? IS NULL OR effective_status=?)
            ORDER BY pp.created_at DESC, pp.id DESC LIMIT ?
            """,
            (now, user_id, trip_id, trip_id, timestamp, timestamp, last_id, status, status, limit),
        ).fetchall()

    def proposal_request(self, user_id, scope, key):
        return self.conn.execute(
            "SELECT request_hash,proposal_id FROM trip_proposal_requests WHERE (user_id,scope,request_key)=(?,?,?)",
            (user_id, scope, key),
        ).fetchone()

    def save_proposal(self, proposal, snapshot, diff, scope, key, fingerprint):
        self.conn.execute(
            """
            INSERT INTO trip_plan_proposals
            (id,user_id,trip_id,kind,base_revision_no,restored_from_revision_no,status,
             candidate_json,diff_json,created_at,expires_at)
            VALUES (:id,:user_id,:trip_id,:kind,:base_revision_no,:restored_from_revision_no,'pending',
                    :candidate_json,:diff_json,:created_at,:expires_at)
            """,
            dict(proposal, candidate_json=encode(snapshot.model_dump(mode="json")), diff_json=encode(diff)),
        )
        self.conn.execute("INSERT INTO trip_proposal_requests VALUES (?,?,?,?,?)",
                          (proposal["user_id"], scope, key, fingerprint, proposal["id"]))

    def signing_key(self):
        return bytes.fromhex(self.conn.execute("SELECT secret FROM trip_signing_key WHERE id=1").fetchone()[0])

    def save_revision(self, proposal, snapshot, now):
        previous = proposal["base_revision_no"]
        trip_id = proposal["trip_id"] or str(uuid4())
        version = (previous or 0) + 1
        if previous is None:
            self.conn.execute(
                "INSERT INTO trip_plans VALUES (?,?,1,'active',?,?)",
                (trip_id, proposal["user_id"], now, now),
            )
        summary = {
            "create": "创建行程",
            "edit": "确认行程调整",
            "restore": f"恢复版本 {proposal['restored_from_revision_no']}",
        }[proposal["kind"]]
        self.conn.execute(
            "INSERT INTO trip_plan_revisions VALUES (?,?,?,?,?,?,?,?,?,?)",
            (str(uuid4()), trip_id, version, previous, proposal["restored_from_revision_no"],
             proposal["kind"], proposal["id"], now, summary,
             encode(snapshot.model_dump(mode="json", exclude={"stops", "legs", "alerts"}))),
        )
        self.conn.executemany(
            "INSERT INTO trip_stops VALUES (?,?,?,?,?)",
            [(trip_id, version, str(stop.id), stop.sequence, stop.model_dump_json()) for stop in snapshot.stops],
        )
        self.conn.executemany(
            "INSERT INTO trip_legs VALUES (?,?,?,?,?,?,?)",
            [(trip_id, version, str(leg.id), str(leg.from_stop_id), str(leg.to_stop_id),
              leg.route_status, leg.model_dump_json()) for leg in snapshot.legs],
        )
        self.conn.executemany(
            "INSERT INTO trip_alerts VALUES (?,?,?,?,?)",
            [(trip_id, version, str(alert.id), str(alert.leg_id), alert.model_dump_json())
             for alert in snapshot.alerts],
        )
        self.conn.execute(
            "UPDATE trip_plans SET current_revision=?, updated_at=? WHERE id=?", (version, now, trip_id),
        )
        self.conn.execute(
            """
            UPDATE trip_plan_proposals SET status='applied', decided_at=?, applied_trip_id=?, applied_revision_no=?
            WHERE id=?
            """,
            (now, trip_id, version, proposal["id"]),
        )
        return {"trip_id": trip_id, "revision_no": version, "proposal_id": proposal["id"]}

    def discard(self, proposal_id, now):
        self.conn.execute(
            "UPDATE trip_plan_proposals SET status='discarded', decided_at=? WHERE id=?", (now, proposal_id),
        )

    def delete(self, user_id, trip_id, now):
        self.conn.execute(
            "UPDATE trip_plans SET status='deleted', updated_at=? WHERE user_id=? AND id=?",
            (now, user_id, trip_id),
        )
