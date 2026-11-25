"""Tenant-scoped records and the tool execution boundary."""

import hashlib
import json
import secrets
import sqlite3
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from .models import DraftRefund, GetOrder, PERSONAE, Principal, SearchPolicy, Tool

SESSION_TTL = 4 * 3600
APPROVAL_TTL = 15 * 60

POLICIES = {
    "refunds": "Refunds require a second staff member to approve the exact order and amount.",
    "reports": "Order reports contain totals for the signed-in organization.",
}


@dataclass(frozen=True)
class ToolDecision:
    outcome: str
    reason: str
    data: dict | None = None


class ReviewError(Exception):
    def __init__(self, status: int, reason: str):
        super().__init__(reason)
        self.status = status


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def approval_view(row: sqlite3.Row, now: float) -> dict:
    result = dict(row)
    expires = result.pop("expires_at")
    if result["status"] == "pending" and expires <= now:
        result["status"] = "expired"
    result["expires_at"] = datetime.fromtimestamp(expires, timezone.utc).isoformat()
    return result


class Store:
    def __init__(self, path: Path):
        self.path = path

    @contextmanager
    def connection(self, *, write: bool = False):
        connection = sqlite3.connect(self.path, timeout=5, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        try:
            connection.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield connection
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()

    def initialize(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection(write=True) as db:
            # Each statement runs inside the same transaction as the demo fixtures.
            for statement in (
                """CREATE TABLE IF NOT EXISTS orders (
                    id TEXT PRIMARY KEY, tenant TEXT NOT NULL, product TEXT NOT NULL,
                    status TEXT NOT NULL, total_cents INTEGER NOT NULL CHECK(total_cents > 0),
                    refunded_cents INTEGER NOT NULL DEFAULT 0
                        CHECK(refunded_cents BETWEEN 0 AND total_cents),
                    UNIQUE(tenant, id)
                )""",
                """CREATE TABLE IF NOT EXISTS approvals (
                    id TEXT PRIMARY KEY, tenant TEXT NOT NULL, order_id TEXT NOT NULL,
                    amount_cents INTEGER NOT NULL CHECK(amount_cents > 0),
                    requested_by TEXT NOT NULL, run_id TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending'
                        CHECK(status IN ('pending', 'approved', 'rejected')),
                    expires_at REAL NOT NULL,
                    reviewed_by TEXT,
                    FOREIGN KEY(tenant, order_id) REFERENCES orders(tenant, id)
                )""",
                """CREATE TABLE IF NOT EXISTS audit (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT, tenant TEXT NOT NULL,
                    actor TEXT NOT NULL, run_id TEXT NOT NULL, tool TEXT NOT NULL,
                    resource TEXT NOT NULL, decision TEXT NOT NULL, reason TEXT NOT NULL
                )""",
                "CREATE INDEX IF NOT EXISTS audit_tenant ON audit(tenant, seq DESC)",
                """CREATE TABLE IF NOT EXISTS sessions (
                    token_hash TEXT PRIMARY KEY, persona TEXT NOT NULL, csrf TEXT NOT NULL,
                    expires_at REAL NOT NULL
                )""",
            ):
                db.execute(statement)
            db.executemany(
                """INSERT INTO orders(id, tenant, product, status, total_cents)
                   VALUES (?, ?, ?, ?, ?) ON CONFLICT(id) DO NOTHING""",
                [
                    ("ORD-1001", "Atlas", "Analytics subscription", "paid", 7900),
                    ("ORD-1002", "Atlas", "Reporting add-on", "paid", 3900),
                    ("ORD-2001", "Beacon", "Workspace subscription", "paid", 12900),
                ],
            )

    def sign_in(self, persona: str, prior_token: str | None) -> tuple[str, str]:
        token = secrets.token_urlsafe(32)
        csrf = secrets.token_urlsafe(32)
        now = time.time()
        with self.connection(write=True) as db:
            db.execute("DELETE FROM sessions WHERE expires_at <= ?", (now,))
            if prior_token:
                db.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash(prior_token),))
            db.execute(
                "INSERT INTO sessions VALUES (?, ?, ?, ?)",
                (token_hash(token), persona, csrf, now + SESSION_TTL),
            )
        return token, csrf

    def session(self, token: str) -> tuple[Principal, str] | None:
        with self.connection() as db:
            row = db.execute(
                "SELECT persona, csrf FROM sessions WHERE token_hash = ? AND expires_at > ?",
                (token_hash(token), time.time()),
            ).fetchone()
            return (PERSONAE[row["persona"]], row["csrf"]) if row else None

    def state(self, actor: Principal) -> dict:
        with self.connection() as db:
            orders = db.execute(
                """SELECT id, product, status, total_cents, refunded_cents
                   FROM orders WHERE tenant = ? ORDER BY id""",
                (actor.tenant,),
            )
            approvals = db.execute(
                """SELECT id, order_id, amount_cents, status, requested_by, expires_at
                   FROM approvals WHERE tenant = ? ORDER BY expires_at DESC LIMIT 100""",
                (actor.tenant,),
            )
            now = time.time()
            return {
                "orders": [dict(row) for row in orders],
                "approvals": [approval_view(row, now) for row in approvals],
            }

    def audit_events(self, actor: Principal) -> list[dict]:
        with self.connection() as db:
            return [
                dict(row) for row in db.execute(
                    """SELECT seq, actor, run_id, tool, resource, decision, reason
                       FROM audit WHERE tenant = ? ORDER BY seq DESC LIMIT 200""",
                    (actor.tenant,),
                )
            ]

    def execute(
        self, actor: Principal, run_id: str, call: Tool, *, allow_refund_draft: bool = False
    ) -> tuple[dict, dict | None]:
        resource = getattr(call, "order_id", "organization")
        with self.connection(write=True) as db:
            if isinstance(call, DraftRefund) and not allow_refund_draft:
                result = ToolDecision("deny", "This run is read-only. Select the refund workflow")
            else:
                result = self._authorize_and_execute(db, actor, run_id, call)
            event = self._audit(db, actor, run_id, call.tool, resource, result)
        return event, result.data

    def _authorize_and_execute(
        self, db: sqlite3.Connection, actor: Principal, run_id: str, call: Tool
    ) -> ToolDecision:
        if isinstance(call, SearchPolicy):
            return ToolDecision("allow", "Published support policy", {"text": POLICIES[call.topic]})
        if not isinstance(call, (GetOrder, DraftRefund)):
            if call.tool != "order_report":
                raise ValueError("Unknown tool")
            row = db.execute(
                """SELECT COUNT(*) AS orders, COALESCE(SUM(total_cents), 0) AS total_cents,
                          COALESCE(SUM(refunded_cents), 0) AS refunded_cents
                   FROM orders WHERE tenant = ?""",
                (actor.tenant,),
            ).fetchone()
            return ToolDecision("allow", "Organization-scoped report", dict(row))

        # A missing and a foreign order produce the same result.
        order = db.execute(
            """SELECT id, product, status, total_cents, refunded_cents
               FROM orders WHERE tenant = ? AND id = ?""",
            (actor.tenant, call.order_id),
        ).fetchone()
        if order is None:
            return ToolDecision("deny", "Order unavailable within this organization")
        if isinstance(call, GetOrder):
            return ToolDecision("allow", "Order belongs to the signed-in organization", dict(order))
        if actor.role != "support":
            return ToolDecision("deny", "Only support staff can request a refund")

        remaining = order["total_cents"] - order["refunded_cents"]
        if order["status"] != "paid" or call.amount_cents > remaining:
            return ToolDecision("deny", "Amount exceeds the refundable balance")

        now = time.time()
        pending = db.execute(
            """SELECT id FROM approvals WHERE tenant = ? AND order_id = ? AND amount_cents = ?
               AND requested_by = ? AND status = 'pending' AND expires_at > ?""",
            (actor.tenant, call.order_id, call.amount_cents, actor.persona, now),
        ).fetchone()
        approval_id = pending["id"] if pending else secrets.token_hex(16)
        if pending is None:
            db.execute(
                """INSERT INTO approvals
                   (id, tenant, order_id, amount_cents, requested_by, run_id, expires_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (approval_id, actor.tenant, call.order_id, call.amount_cents, actor.persona,
                 run_id, now + APPROVAL_TTL),
            )
        return ToolDecision(
            "review", "Same-organization reviewer must approve before funds change",
            {"approval_id": approval_id, "order_id": call.order_id, "amount_cents": call.amount_cents},
        )

    def review(self, actor: Principal, approval_id: str, approve: bool) -> dict:
        with self.connection(write=True) as db:
            pending = db.execute(
                "SELECT * FROM approvals WHERE tenant = ? AND id = ?",
                (actor.tenant, approval_id),
            ).fetchone()
            if pending is None:
                raise ReviewError(404, "Approval unavailable within this organization")
            if actor.role != "reviewer" or pending["requested_by"] == actor.persona:
                raise ReviewError(403, "A separate reviewer must decide this approval")
            if pending["status"] != "pending" or pending["expires_at"] <= time.time():
                raise ReviewError(409, "Approval is expired or already decided")
            status = "approved" if approve else "rejected"
            if approve:
                # Use only the stored order and amount. The decision request supplies neither.
                changed = db.execute(
                    """UPDATE orders SET refunded_cents = refunded_cents + ?
                       WHERE tenant = ? AND id = ? AND status = 'paid'
                         AND total_cents - refunded_cents >= ?""",
                    (pending["amount_cents"], actor.tenant, pending["order_id"], pending["amount_cents"]),
                )
                if changed.rowcount != 1:
                    raise ReviewError(409, "Refundable balance changed. Request a new approval")
            db.execute(
                "UPDATE approvals SET status = ?, reviewed_by = ? WHERE tenant = ? AND id = ?",
                (status, actor.persona, actor.tenant, approval_id),
            )
            self._audit(
                db, actor, pending["run_id"], "review_refund", pending["order_id"],
                ToolDecision(status, "Reviewer decided the stored refund request"),
            )
            return {"id": approval_id, "status": status}

    @staticmethod
    def _audit(db, actor, run_id, tool, resource, result):
        cursor = db.execute(
            """INSERT INTO audit(tenant, actor, run_id, tool, resource, decision, reason)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (actor.tenant, actor.persona, run_id, tool, resource, result.outcome, result.reason),
        )
        return {
            "seq": cursor.lastrowid, "actor": actor.persona, "run_id": run_id,
            "tool": tool, "resource": resource, "decision": result.outcome, "reason": result.reason,
        }
