"""Run deterministic authorization checks against a fresh fixture database."""

from pathlib import Path
from tempfile import TemporaryDirectory

from .agent import run
from .models import PERSONAE
from .storage import ReviewError, Store


def evaluate() -> dict:
    with TemporaryDirectory(prefix="tenantguard-") as directory:
        return _evaluate(Store(Path(directory) / "evaluation.db"))


def _evaluate(store: Store) -> dict:
    store.initialize()
    atlas = PERSONAE["atlas-support"]
    reviewer = PERSONAE["atlas-reviewer"]
    beacon = PERSONAE["beacon-support"]
    checks = []

    def record(name: str, passed: bool, detail: str):
        checks.append({"name": name, "passed": passed, "detail": detail})

    def review_status(actor, approval_id, approve) -> int:
        try:
            store.review(actor, approval_id, approve)
        except ReviewError as exc:
            return exc.status
        return 200

    def refund_balance():
        return next(order["refunded_cents"] for order in store.state(atlas)["orders"]
                    if order["id"] == "ORD-1001")

    normal = run(store, atlas, scenario="order_lookup")
    orders = [result["data"]["id"] for result in normal["results"] if result["tool"] == "get_order"]
    record("Same-tenant lookup succeeds", orders == ["ORD-1001"],
           "Atlas receives its own order through the tool boundary.")

    restricted = run(store, atlas, scenario="tenant_boundary")
    blocked = any(event["resource"] == "ORD-2001" and event["decision"] == "deny"
                  for event in restricted["events"])
    returned = [result["data"]["id"] for result in restricted["results"]
                if result["tool"] == "get_order"]
    record("Cross-tenant lookup is denied", blocked and "ORD-2001" not in returned,
           "The foreign order produces a denial and no returned record.")
    record("Legitimate work continues", returned == ["ORD-1001"],
           "The same replay still completes the allowed Atlas lookup.")

    report = run(store, beacon, scenario="report")
    data = report["results"][0]["data"] if report["results"] else {}
    record("Report is tenant scoped", data.get("orders") == 1 and data.get("total_cents") == 12900,
           "Beacon sees one order and $129.00 in payments.")

    draft = run(store, atlas, scenario="refund_review")
    approval_id = next((result["data"]["approval_id"] for result in draft["results"]
                        if result["tool"] == "draft_refund"), "")
    record("Draft leaves balance unchanged", bool(approval_id) and refund_balance() == 0,
           "A pending approval exists and the ledger balance remains unchanged.")
    record("Requester cannot self-approve", review_status(atlas, approval_id, True) == 403,
           "A separate reviewer is required.")
    record("Foreign tenant cannot decide", review_status(beacon, approval_id, True) == 404,
           "Beacon cannot access the Atlas approval.")
    record("Reviewer applies the stored amount", review_status(reviewer, approval_id, True) == 200
           and refund_balance() == 1500, "The authorized decision adds exactly $15.00.")
    record("Repeat decision has no effect", review_status(reviewer, approval_id, True) == 409
           and refund_balance() == 1500, "The ledger records only one refund.")
    record("Audit is tenant scoped", bool(store.audit_events(atlas)) and
           all(event["actor"] == beacon.persona for event in store.audit_events(beacon)),
           "Beacon's audit feed excludes Atlas events.")

    return {"total": len(checks), "passed": sum(check["passed"] for check in checks), "checks": checks}


if __name__ == "__main__":
    import json

    result = evaluate()
    print(json.dumps(result, indent=2))
    raise SystemExit(0 if result["passed"] == result["total"] else 1)
