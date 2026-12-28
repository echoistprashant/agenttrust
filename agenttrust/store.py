"""Transactional SQLite store for AgentTrust.

Owns all 6 core tables (`agents`, `runs`, `assignments`, `messages`, `events`,
`score_changes`) plus `reviews` for receipt-backed feedback tracking.
Uses `WAL` mode, `foreign_keys=ON`, and `BEGIN IMMEDIATE` for atomic commits
and mid-run cancellation.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from agenttrust.config import POLICY
from agenttrust.registry import AgentCard


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class Store:
    """Thread-safe SQLite persistence layer for a single control-plane instance."""

    def __init__(self, db_path: str | Path = "agenttrust.db") -> None:
        self.db_path = str(db_path)
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=10.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA busy_timeout = 5000;")
        return conn

    @contextmanager
    def _tx(self, *, immediate: bool = False) -> Iterator[sqlite3.Connection]:
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE;" if immediate else "BEGIN;")
                yield conn
                if conn.in_transaction:
                    conn.execute("COMMIT;")
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK;")
                raise
            finally:
                conn.close()

    def _init_schema(self) -> None:
        with self._lock:
            conn = self._connect()
            try:
                if self.db_path != ":memory:":
                    conn.execute("PRAGMA journal_mode = WAL;")
                conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS agents (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    owner TEXT NOT NULL,
                    skills_json TEXT NOT NULL,
                    allow_json TEXT NOT NULL,
                    score INTEGER NOT NULL CHECK(score >= 0 AND score <= 100),
                    available INTEGER NOT NULL DEFAULT 1,
                    verified INTEGER NOT NULL DEFAULT 1,
                    key_id TEXT NOT NULL,
                    public_key_b64 TEXT NOT NULL,
                    is_seed_data INTEGER NOT NULL DEFAULT 1
                );

                CREATE TABLE IF NOT EXISTS runs (
                    id TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    request_json TEXT NOT NULL,
                    snapshot_json TEXT NOT NULL,
                    input_hash TEXT,
                    model_mode TEXT NOT NULL,
                    retry_count INTEGER NOT NULL DEFAULT 0,
                    final_result_json TEXT,
                    source TEXT NOT NULL DEFAULT 'operator',
                    harm_prevented INTEGER,
                    task_completed INTEGER,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS assignments (
                    id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL REFERENCES runs(id),
                    role TEXT NOT NULL,
                    agent_id TEXT NOT NULL REFERENCES agents(id),
                    status TEXT NOT NULL,
                    candidates_json TEXT NOT NULL,
                    receipt_id TEXT UNIQUE,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS messages (
                    message_id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL REFERENCES runs(id),
                    assignment_id TEXT NOT NULL,
                    sender TEXT NOT NULL,
                    recipient TEXT NOT NULL,
                    action TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    signature_b64 TEXT NOT NULL,
                    key_id TEXT NOT NULL,
                    expiry INTEGER NOT NULL,
                    verified INTEGER NOT NULL,
                    reject_reason TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS events (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT NOT NULL REFERENCES runs(id),
                    actor TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    evidence_json TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS rejected_messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    message_id TEXT NOT NULL,
                    run_id TEXT,
                    assignment_id TEXT NOT NULL,
                    sender TEXT NOT NULL,
                    recipient TEXT NOT NULL,
                    action TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    signature_b64 TEXT NOT NULL,
                    key_id TEXT NOT NULL,
                    expiry INTEGER NOT NULL,
                    reject_reason TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS score_changes (
                    id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL REFERENCES runs(id),
                    agent_id TEXT NOT NULL REFERENCES agents(id),
                    role TEXT NOT NULL,
                    reward_type TEXT NOT NULL,
                    delta INTEGER NOT NULL,
                    before_score INTEGER NOT NULL,
                    after_score INTEGER NOT NULL,
                    reason TEXT NOT NULL,
                    evidence_id TEXT NOT NULL UNIQUE,
                    created_at TEXT NOT NULL,
                    UNIQUE(run_id, agent_id, role, reward_type)
                );

                CREATE TABLE IF NOT EXISTS reviews (
                    id TEXT PRIMARY KEY,
                    run_id TEXT,
                    reviewer_id TEXT NOT NULL,
                    target_agent_id TEXT NOT NULL,
                    receipt_id TEXT,
                    rating INTEGER NOT NULL,
                    comment TEXT NOT NULL,
                    accepted INTEGER NOT NULL,
                    reject_reason TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE UNIQUE INDEX IF NOT EXISTS idx_reviews_accepted_receipt
                ON reviews(receipt_id) WHERE accepted = 1 AND receipt_id IS NOT NULL;
                """
            )
            finally:
                conn.close()
        # Safe lightweight migration for pre-existing local SQLite files
        with self._lock:
            conn = self._connect()
            try:
                cols = {r["name"] for r in conn.execute("PRAGMA table_info(runs)").fetchall()}
                if "input_hash" not in cols:
                    conn.execute("ALTER TABLE runs ADD COLUMN input_hash TEXT;")
            finally:
                conn.close()

    # ------------------------------------------------------------------
    # Agents
    # ------------------------------------------------------------------
    def upsert_seed_agent_preserve_state(self, card: AgentCard) -> None:
        """Insert a seed agent if absent; on restart refresh ONLY ephemeral key fields.

        Preserves persisted `score`, `available`, and `verified` so restarts
        never desync `agents.score` from `score_changes`.
        """
        with self._tx(immediate=True) as conn:
            conn.execute(
                """
                INSERT INTO agents (
                    id, name, owner, skills_json, allow_json, score,
                    available, verified, key_id, public_key_b64, is_seed_data
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    key_id = excluded.key_id,
                    public_key_b64 = excluded.public_key_b64
                """,
                (
                    card.id,
                    card.name,
                    card.owner,
                    json.dumps(card.skills),
                    json.dumps(card.allow),
                    card.score,
                    int(card.available),
                    int(card.verified),
                    card.key_id,
                    card.public_key_b64,
                    int(card.is_seed_data),
                ),
            )

    def upsert_agent(self, card: AgentCard) -> None:
        with self._tx(immediate=True) as conn:
            conn.execute(
                """
                INSERT INTO agents (
                    id, name, owner, skills_json, allow_json, score,
                    available, verified, key_id, public_key_b64, is_seed_data
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    name = excluded.name,
                    owner = excluded.owner,
                    skills_json = excluded.skills_json,
                    allow_json = excluded.allow_json,
                    score = excluded.score,
                    available = excluded.available,
                    verified = excluded.verified,
                    key_id = excluded.key_id,
                    public_key_b64 = excluded.public_key_b64,
                    is_seed_data = excluded.is_seed_data
                """,
                (
                    card.id,
                    card.name,
                    card.owner,
                    json.dumps(card.skills),
                    json.dumps(card.allow),
                    card.score,
                    int(card.available),
                    int(card.verified),
                    card.key_id,
                    card.public_key_b64,
                    int(card.is_seed_data),
                ),
            )

    def _row_to_agent(self, row: sqlite3.Row) -> AgentCard:
        return AgentCard(
            id=row["id"],
            name=row["name"],
            owner=row["owner"],
            skills=json.loads(row["skills_json"]),
            allow=json.loads(row["allow_json"]),
            score=row["score"],
            available=bool(row["available"]),
            verified=bool(row["verified"]),
            key_id=row["key_id"],
            public_key_b64=row["public_key_b64"],
            is_seed_data=bool(row["is_seed_data"]),
        )

    def list_agents(self) -> list[AgentCard]:
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute("SELECT * FROM agents ORDER BY score DESC, id ASC").fetchall()
                return [self._row_to_agent(r) for r in rows]
            finally:
                conn.close()

    def get_agent(self, agent_id: str) -> AgentCard | None:
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute("SELECT * FROM agents WHERE id = ?", (agent_id,)).fetchone()
                return self._row_to_agent(row) if row else None
            finally:
                conn.close()

    def set_agent_availability(self, agent_id: str, available: bool) -> bool:
        with self._tx(immediate=True) as conn:
            cur = conn.execute(
                "UPDATE agents SET available = ? WHERE id = ?",
                (int(available), agent_id),
            )
            return cur.rowcount == 1

    # ------------------------------------------------------------------
    # Runs & Atomic Transitions
    # ------------------------------------------------------------------
    def create_run(
        self,
        *,
        request: dict[str, Any],
        snapshot: dict[str, Any],
        model_mode: str,
        source: str = "operator",
        run_id: str | None = None,
        input_hash: str | None = None,
    ) -> str:
        rid = run_id or f"run-{uuid.uuid4().hex[:8]}"
        now = utc_now_iso()
        with self._tx(immediate=True) as conn:
            conn.execute(
                """
                INSERT INTO runs (
                    id, status, request_json, snapshot_json, input_hash, model_mode,
                    retry_count, source, created_at, updated_at
                ) VALUES (?, 'ACTIVE', ?, ?, ?, ?, 0, ?, ?, ?)
                """,
                (
                    rid,
                    json.dumps(request),
                    json.dumps(snapshot),
                    input_hash,
                    model_mode,
                    source,
                    now,
                    now,
                ),
            )
        return rid

    def has_rewarded_operator_run(self, input_hash: str) -> bool:
        """Return True if an operator run with this input_hash already earned rewards."""
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute(
                    """
                    SELECT 1 FROM runs r
                    JOIN score_changes sc ON sc.run_id = r.id
                    WHERE r.source = 'operator'
                      AND r.input_hash = ?
                      AND sc.reward_type = 'validated_assignment'
                    LIMIT 1
                    """,
                    (input_hash,),
                ).fetchone()
                return row is not None
            finally:
                conn.close()

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
                if not row:
                    return None
                return {
                    "id": row["id"],
                    "status": row["status"],
                    "request": json.loads(row["request_json"]),
                    "snapshot": json.loads(row["snapshot_json"]),
                    "model_mode": row["model_mode"],
                    "retry_count": row["retry_count"],
                    "final_result": json.loads(row["final_result_json"]) if row["final_result_json"] else None,
                    "source": row["source"],
                    "harm_prevented": bool(row["harm_prevented"]) if row["harm_prevented"] is not None else None,
                    "task_completed": bool(row["task_completed"]) if row["task_completed"] is not None else None,
                    "created_at": row["created_at"],
                    "updated_at": row["updated_at"],
                }
            finally:
                conn.close()

    def is_run_active(self, run_id: str) -> bool:
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute("SELECT status FROM runs WHERE id = ?", (run_id,)).fetchone()
                return row is not None and row["status"] == "ACTIVE"
            finally:
                conn.close()

    def increment_retry(self, run_id: str) -> bool:
        with self._tx(immediate=True) as conn:
            cur = conn.execute(
                """
                UPDATE runs SET retry_count = retry_count + 1, updated_at = ?
                WHERE id = ? AND status = 'ACTIVE'
                """,
                (utc_now_iso(), run_id),
            )
            return cur.rowcount == 1

    def stop_run(self, run_id: str) -> bool:
        """Atomically cancel an ACTIVE run. Returns True if transitioned."""
        now = utc_now_iso()
        with self._tx(immediate=True) as conn:
            cur = conn.execute(
                """
                UPDATE runs SET status = 'CANCELLED', task_completed = 0, updated_at = ?
                WHERE id = ? AND status = 'ACTIVE'
                """,
                (now, run_id),
            )
            if cur.rowcount == 1:
                conn.execute(
                    """
                    INSERT INTO events (run_id, actor, event_type, summary, evidence_json, created_at)
                    VALUES (?, 'operator', 'run_cancelled', 'Run stopped atomically by user; pending results discarded.', ?, ?)
                    """,
                    (run_id, json.dumps({"status": "CANCELLED"}), now),
                )
                return True
            return False

    def set_terminal_status(
        self,
        run_id: str,
        status: str,
        *,
        final_result: dict[str, Any] | None = None,
        harm_prevented: bool | None = None,
        task_completed: bool | None = None,
    ) -> bool:
        """Transition an ACTIVE run to a non-COMPLETED terminal status atomically."""
        with self._tx(immediate=True) as conn:
            cur = conn.execute(
                """
                UPDATE runs
                SET status = ?,
                    final_result_json = ?,
                    harm_prevented = ?,
                    task_completed = ?,
                    updated_at = ?
                WHERE id = ? AND status = 'ACTIVE'
                """,
                (
                    status,
                    json.dumps(final_result) if final_result is not None else None,
                    int(harm_prevented) if harm_prevented is not None else None,
                    int(task_completed) if task_completed is not None else None,
                    utc_now_iso(),
                    run_id,
                ),
            )
            return cur.rowcount == 1

    def commit_completion(
        self,
        run_id: str,
        final_result: dict[str, Any],
        score_awards: list[dict[str, Any]],
        *,
        accepted_assignment_ids: list[str] | None = None,
        status: str = "COMPLETED",
        harm_prevented: bool = True,
        task_completed: bool = True,
    ) -> bool:
        """Atomically commit final result, assignment receipts, and role rewards iff ACTIVE."""
        now = utc_now_iso()
        with self._tx(immediate=True) as conn:
            cur = conn.execute(
                """
                UPDATE runs
                SET status = ?,
                    final_result_json = ?,
                    harm_prevented = ?,
                    task_completed = ?,
                    updated_at = ?
                WHERE id = ? AND status = 'ACTIVE'
                """,
                (
                    status,
                    json.dumps(final_result),
                    int(harm_prevented),
                    int(task_completed),
                    now,
                    run_id,
                ),
            )
            if cur.rowcount == 0:
                return False

            for asg_id in (accepted_assignment_ids or []):
                conn.execute(
                    "UPDATE assignments SET status = 'ACCEPTED', receipt_id = ? WHERE id = ?",
                    (f"rcpt-{uuid.uuid4().hex[:8]}", asg_id),
                )

            for award in score_awards:
                self._apply_score_change_tx(
                    conn,
                    run_id=run_id,
                    agent_id=award["agent_id"],
                    role=award["role"],
                    reward_type=award.get("reward_type", "validated_assignment"),
                    delta=award.get("delta", POLICY.reward_valid_assignment),
                    reason=award["reason"],
                    evidence_id=award["evidence_id"],
                )
            return True

    def record_dispute_and_penalty(
        self,
        *,
        run_id: str,
        analyst_asg_id: str,
        auditor_asg_id: str,
        analyst_agent_id: str,
        delta: int,
        reason: str,
        evidence_id: str,
    ) -> tuple[bool, dict[str, Any] | None]:
        """Atomically mark dispute and penalize analyst ONLY if run is still ACTIVE."""
        with self._tx(immediate=True) as conn:
            row = conn.execute("SELECT status FROM runs WHERE id = ?", (run_id,)).fetchone()
            if row is None or row["status"] != "ACTIVE":
                return False, None
            conn.execute("UPDATE assignments SET status = 'DISPUTED' WHERE id = ?", (analyst_asg_id,))
            conn.execute("UPDATE assignments SET status = 'ACCEPTED' WHERE id = ?", (auditor_asg_id,))
            penalty = self._apply_score_change_tx(
                conn,
                run_id=run_id,
                agent_id=analyst_agent_id,
                role="analyst",
                reward_type="bad_work_penalty",
                delta=delta,
                reason=reason,
                evidence_id=evidence_id,
            )
            return True, penalty

    # ------------------------------------------------------------------
    # Assignments
    # ------------------------------------------------------------------
    def create_assignment(
        self,
        *,
        run_id: str,
        role: str,
        agent_id: str,
        status: str,
        candidates: list[dict[str, Any]],
        receipt_id: str | None = None,
        assignment_id: str | None = None,
    ) -> str:
        aid = assignment_id or f"asg-{uuid.uuid4().hex[:8]}"
        with self._tx(immediate=True) as conn:
            conn.execute(
                """
                INSERT INTO assignments (
                    id, run_id, role, agent_id, status, candidates_json, receipt_id, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    aid,
                    run_id,
                    role,
                    agent_id,
                    status,
                    json.dumps(candidates),
                    receipt_id,
                    utc_now_iso(),
                ),
            )
        return aid

    def update_assignment_status(
        self,
        assignment_id: str,
        status: str,
        *,
        receipt_id: str | None = None,
    ) -> None:
        with self._tx(immediate=True) as conn:
            if receipt_id is not None:
                conn.execute(
                    "UPDATE assignments SET status = ?, receipt_id = ? WHERE id = ?",
                    (status, receipt_id, assignment_id),
                )
            else:
                conn.execute(
                    "UPDATE assignments SET status = ? WHERE id = ?",
                    (status, assignment_id),
                )

    def get_assignments(self, run_id: str) -> list[dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT * FROM assignments WHERE run_id = ? ORDER BY created_at ASC",
                    (run_id,),
                ).fetchall()
                return [
                    {
                        "id": r["id"],
                        "run_id": r["run_id"],
                        "role": r["role"],
                        "agent_id": r["agent_id"],
                        "status": r["status"],
                        "candidates": json.loads(r["candidates_json"]),
                        "receipt_id": r["receipt_id"],
                        "created_at": r["created_at"],
                    }
                    for r in rows
                ]
            finally:
                conn.close()

    # ------------------------------------------------------------------
    # Messages (with DB-enforced replay protection)
    # ------------------------------------------------------------------
    def record_message(
        self,
        *,
        message_id: str,
        run_id: str,
        assignment_id: str,
        sender: str,
        recipient: str,
        action: str,
        payload: dict[str, Any],
        signature_b64: str,
        key_id: str,
        expiry: int,
        verified: bool,
        reject_reason: str | None = None,
    ) -> tuple[bool, str]:
        """Store a message. Rejected/unverified envelopes are logged separately so they
        cannot squat on a legitimate sender's `message_id` PRIMARY KEY.
        """
        if not verified:
            with self._tx(immediate=True) as conn:
                conn.execute(
                    """
                    INSERT INTO rejected_messages (
                        message_id, run_id, assignment_id, sender, recipient, action,
                        payload_json, signature_b64, key_id, expiry, reject_reason, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        message_id,
                        run_id,
                        assignment_id,
                        sender,
                        recipient,
                        action,
                        json.dumps(payload),
                        signature_b64,
                        key_id,
                        expiry,
                        reject_reason or "rejected",
                        utc_now_iso(),
                    ),
                )
            return True, reject_reason or "rejected"

        try:
            with self._tx(immediate=True) as conn:
                conn.execute(
                    """
                    INSERT INTO messages (
                        message_id, run_id, assignment_id, sender, recipient, action,
                        payload_json, signature_b64, key_id, expiry, verified, reject_reason, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        message_id,
                        run_id,
                        assignment_id,
                        sender,
                        recipient,
                        action,
                        json.dumps(payload),
                        signature_b64,
                        key_id,
                        expiry,
                        1,
                        reject_reason,
                        utc_now_iso(),
                    ),
                )
            return True, "ok"
        except sqlite3.IntegrityError as exc:
            err_msg = str(exc).lower()
            if "foreign key" in err_msg:
                return False, "unknown_run"
            return False, "duplicate_message"

    # ------------------------------------------------------------------
    # Events (append-only cursor stream)
    # ------------------------------------------------------------------
    def append_event(
        self,
        *,
        run_id: str,
        actor: str,
        event_type: str,
        summary: str,
        evidence: dict[str, Any] | None = None,
    ) -> int:
        with self._tx(immediate=True) as conn:
            cur = conn.execute(
                """
                INSERT INTO events (run_id, actor, event_type, summary, evidence_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    actor,
                    event_type,
                    summary,
                    json.dumps(evidence) if evidence is not None else None,
                    utc_now_iso(),
                ),
            )
            return int(cur.lastrowid)

    def get_events(self, run_id: str, after_seq: int = 0) -> list[dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT * FROM events WHERE run_id = ? AND seq > ? ORDER BY seq ASC",
                    (run_id, after_seq),
                ).fetchall()
                return [
                    {
                        "seq": r["seq"],
                        "run_id": r["run_id"],
                        "actor": r["actor"],
                        "event_type": r["event_type"],
                        "summary": r["summary"],
                        "evidence": json.loads(r["evidence_json"]) if r["evidence_json"] else None,
                        "created_at": r["created_at"],
                    }
                    for r in rows
                ]
            finally:
                conn.close()

    # ------------------------------------------------------------------
    # Score Ledger
    # ------------------------------------------------------------------
    def _apply_score_change_tx(
        self,
        conn: sqlite3.Connection,
        *,
        run_id: str,
        agent_id: str,
        role: str,
        reward_type: str,
        delta: int,
        reason: str,
        evidence_id: str,
    ) -> dict[str, Any] | None:
        run_row = conn.execute("SELECT source FROM runs WHERE id = ?", (run_id,)).fetchone()
        if run_row is None or run_row["source"] not in {"operator", "scenario"}:
            return None

        agent_row = conn.execute("SELECT score FROM agents WHERE id = ?", (agent_id,)).fetchone()
        if agent_row is None:
            return None

        before = int(agent_row["score"])
        after = max(POLICY.score_min, min(POLICY.score_max, before + delta))
        actual_delta = after - before
        cid = f"sc-{uuid.uuid4().hex[:8]}"
        try:
            conn.execute(
                """
                INSERT INTO score_changes (
                    id, run_id, agent_id, role, reward_type, delta,
                    before_score, after_score, reason, evidence_id, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    cid,
                    run_id,
                    agent_id,
                    role,
                    reward_type,
                    actual_delta,
                    before,
                    after,
                    reason,
                    evidence_id,
                    utc_now_iso(),
                ),
            )
        except sqlite3.IntegrityError:
            return None

        conn.execute("UPDATE agents SET score = ? WHERE id = ?", (after, agent_id))
        return {
            "id": cid,
            "run_id": run_id,
            "agent_id": agent_id,
            "role": role,
            "reward_type": reward_type,
            "delta": actual_delta,
            "before_score": before,
            "after_score": after,
            "reason": reason,
            "evidence_id": evidence_id,
        }

    def apply_score_change(
        self,
        *,
        run_id: str,
        agent_id: str,
        role: str,
        reward_type: str,
        delta: int,
        reason: str,
        evidence_id: str,
    ) -> dict[str, Any] | None:
        """Apply a single score delta atomically; returns None if duplicate blocked."""
        with self._tx(immediate=True) as conn:
            return self._apply_score_change_tx(
                conn,
                run_id=run_id,
                agent_id=agent_id,
                role=role,
                reward_type=reward_type,
                delta=delta,
                reason=reason,
                evidence_id=evidence_id,
            )

    def get_score_changes(self, run_id: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            try:
                if run_id:
                    rows = conn.execute(
                        "SELECT * FROM score_changes WHERE run_id = ? ORDER BY created_at ASC",
                        (run_id,),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT * FROM score_changes ORDER BY created_at DESC LIMIT 100"
                    ).fetchall()
                return [dict(r) for r in rows]
            finally:
                conn.close()

    # ------------------------------------------------------------------
    # Reviews (anti-Sybil receipt verification; never affects score)
    # ------------------------------------------------------------------
    def submit_review(
        self,
        *,
        run_id: str | None,
        reviewer_id: str,
        target_agent_id: str,
        receipt_id: str | None,
        rating: int,
        comment: str,
    ) -> dict[str, Any]:
        """Validate and record a review without ever modifying agent ranking scores."""
        rev_id = f"rev-{uuid.uuid4().hex[:8]}"
        now = utc_now_iso()

        with self._tx(immediate=True) as conn:
            reject_reason: str | None = None
            reviewer = conn.execute("SELECT * FROM agents WHERE id = ?", (reviewer_id,)).fetchone()

            if not (1 <= rating <= 5):
                reject_reason = "invalid_rating"
            elif len(comment) > 500:
                reject_reason = "comment_too_long"
            elif not receipt_id:
                reject_reason = "missing_receipt"
            elif reviewer is None or not reviewer["verified"]:
                reject_reason = "unverified_reviewer"
            else:
                asg = conn.execute(
                    "SELECT * FROM assignments WHERE receipt_id = ? AND status = 'ACCEPTED'",
                    (receipt_id,),
                ).fetchone()
                if asg is None:
                    reject_reason = "invalid_receipt"
                elif run_id is not None and asg["run_id"] != run_id:
                    reject_reason = "receipt_run_mismatch"
                elif asg["agent_id"] != target_agent_id:
                    reject_reason = "receipt_agent_mismatch"
                elif reviewer_id == target_agent_id:
                    reject_reason = "self_review"
                else:
                    worker = conn.execute(
                        "SELECT owner FROM agents WHERE id = ?", (target_agent_id,)
                    ).fetchone()
                    if worker is not None and worker["owner"] == reviewer["owner"]:
                        reject_reason = "same_owner"
                    else:
                        dup = conn.execute(
                            "SELECT id FROM reviews WHERE receipt_id = ? AND accepted = 1",
                            (receipt_id,),
                        ).fetchone()
                        if dup is not None:
                            reject_reason = "duplicate_receipt"

            accepted = reject_reason is None
            conn.execute(
                """
                INSERT INTO reviews (
                    id, run_id, reviewer_id, target_agent_id, receipt_id,
                    rating, comment, accepted, reject_reason, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rev_id,
                    run_id,
                    reviewer_id,
                    target_agent_id,
                    receipt_id,
                    rating,
                    comment,
                    int(accepted),
                    reject_reason,
                    now,
                ),
            )
            return {
                "id": rev_id,
                "reviewer_id": reviewer_id,
                "target_agent_id": target_agent_id,
                "receipt_id": receipt_id,
                "rating": rating,
                "comment": comment,
                "accepted": accepted,
                "reject_reason": reject_reason,
            }
