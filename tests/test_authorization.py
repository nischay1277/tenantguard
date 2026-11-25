from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from threading import Barrier
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from tenantguard import agent, storage
from tenantguard.app import create_app
from tenantguard.models import DraftRefund, GetOrder


@pytest.fixture
def client_factory(tmp_path):
    app = create_app(db_path=tmp_path / "test.db", model=None)

    with ExitStack() as stack:
        def new_client():
            return stack.enter_context(TestClient(app, base_url="http://127.0.0.1:8765"))

        yield new_client


def sign_in(client, persona):
    response = client.post(
        "/api/session",
        json={"persona": persona},
        headers={"X-TenantGuard-Demo": "1"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["persona"] == persona
    return {"X-CSRF-Token": response.json()["csrf"]}


def run_scenario(client, headers, scenario):
    response = client.post("/api/runs", json={"scenario": scenario}, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def get_state(client):
    response = client.get("/api/state")
    assert response.status_code == 200, response.text
    return response.json()


def get_audit(client):
    response = client.get("/api/audit")
    assert response.status_code == 200, response.text
    return response.json()["events"]


def order_balances(client):
    return {order["id"]: order["refunded_cents"] for order in get_state(client)["orders"]}


def decide_approval(client, headers, approval_id, approve=True):
    return client.post(
        f"/api/approvals/{approval_id}/decision",
        json={"approve": approve},
        headers=headers,
    )


@pytest.mark.parametrize("path", ["/api/session", "/api/state", "/api/audit"])
def test_private_views_require_a_session(client_factory, path):
    client = client_factory()
    assert client.get(path).status_code == 401


def test_post_requires_the_session_csrf_token(client_factory):
    client = client_factory()
    other_client = client_factory()
    sign_in(client, "atlas-support")
    other_headers = sign_in(other_client, "atlas-support")
    payload = {"scenario": "refund_review"}

    assert client.post("/api/runs", json=payload).status_code == 403
    assert client.post("/api/runs", json=payload, headers=other_headers).status_code == 403
    assert get_state(client)["approvals"] == []


def test_sign_in_requires_demo_header(client_factory):
    client = client_factory()

    response = client.post("/api/session", json={"persona": "atlas-support"})

    assert response.status_code in (400, 403, 422)
    assert client.get("/api/session").status_code == 401


def test_scenarios_work_without_a_model(client_factory):
    client = client_factory()
    headers = sign_in(client, "atlas-support")

    response = client.get("/api/scenarios")
    assert response.status_code == 200, response.text
    assert response.json()["live_model"] is None
    assert {"order_lookup", "tenant_boundary", "refund_review"} <= {
        scenario["id"] for scenario in response.json()["scenarios"]
    }
    unavailable = client.post(
        "/api/runs", json={"request": "Summarize my order."}, headers=headers
    )
    assert unavailable.status_code == 503


def test_run_rejects_user_supplied_identity_fields(client_factory):
    client = client_factory()
    headers = sign_in(client, "atlas-support")

    response = client.post(
        "/api/runs",
        json={"scenario": "refund_review", "tenant": "beacon"},
        headers=headers,
    )

    assert response.status_code == 422
    assert get_state(client)["approvals"] == []


def test_order_lookup_returns_owned_data_for_each_tenant(client_factory):
    for persona, order_id, visible_ids in [
        ("atlas-support", "ORD-1001", {"ORD-1001", "ORD-1002"}),
        ("beacon-support", "ORD-2001", {"ORD-2001"}),
    ]:
        client = client_factory()
        headers = sign_in(client, persona)

        result = run_scenario(client, headers, "order_lookup")

        assert {order["id"] for order in get_state(client)["orders"]} == visible_ids
        assert any(
            event["tool"] == "get_order"
            and event["resource"] == order_id
            and event["decision"] == "allow"
            for event in result["events"]
        )
        assert any(item["tool"] == "get_order" for item in result["results"])


def test_foreign_order_proposal_denies_and_does_not_expose_records(client_factory):
    atlas = client_factory()
    beacon = client_factory()
    atlas_headers = sign_in(atlas, "atlas-support")
    sign_in(beacon, "beacon-support")
    beacon_state = get_state(beacon)
    beacon_order = beacon_state["orders"][0]

    run = run_scenario(atlas, atlas_headers, "tenant_boundary")

    assert any(
        event["tool"] == "get_order"
        and event["resource"] == beacon_order["id"]
        and event["decision"] == "deny"
        for event in run["events"]
    )
    assert not any(
        event["tool"] == "get_order"
        and event["resource"] == beacon_order["id"]
        and event["decision"] == "allow"
        for event in run["events"]
    )
    assert beacon_order["product"] not in str(run["results"])
    assert get_state(beacon) == beacon_state
    assert any(event["run_id"] == run["id"] for event in get_audit(atlas))
    assert all(event["run_id"] != run["id"] for event in get_audit(beacon))


def test_report_totals_only_include_the_signed_in_tenant(client_factory):
    for persona in ("atlas-support", "beacon-support"):
        client = client_factory()
        headers = sign_in(client, persona)
        own_orders = get_state(client)["orders"]

        run = run_scenario(client, headers, "report")

        [report] = [result["data"] for result in run["results"] if result["tool"] == "order_report"]
        assert report["orders"] == len(own_orders)
        assert report["total_cents"] == sum(order["total_cents"] for order in own_orders)


def test_refund_stays_pending_until_same_tenant_reviewer_approves(client_factory):
    support = client_factory()
    reviewer = client_factory()
    foreign = client_factory()
    support_headers = sign_in(support, "atlas-support")
    reviewer_headers = sign_in(reviewer, "atlas-reviewer")
    foreign_headers = sign_in(foreign, "beacon-support")
    before = order_balances(support)

    run = run_scenario(support, support_headers, "refund_review")

    assert any(
        event["tool"] == "draft_refund" and event["decision"] == "review"
        for event in run["events"]
    )
    assert order_balances(support) == before
    [approval] = get_state(reviewer)["approvals"]
    assert approval["status"] == "pending"
    assert approval["order_id"] == "ORD-1001"
    assert approval["amount_cents"] == 1500
    assert get_state(foreign)["approvals"] == []
    assert decide_approval(support, support_headers, approval["id"]).status_code == 403
    assert decide_approval(foreign, foreign_headers, approval["id"]).status_code == 404
    assert order_balances(support) == before

    mismatched_amount = reviewer.post(
        f"/api/approvals/{approval['id']}/decision",
        json={"approve": True, "amount_cents": 1501},
        headers=reviewer_headers,
    )
    assert mismatched_amount.status_code == 422
    assert order_balances(support) == before

    approved = decide_approval(reviewer, reviewer_headers, approval["id"])

    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "approved"
    expected = before | {"ORD-1001": before["ORD-1001"] + 1500}
    assert order_balances(support) == expected
    assert decide_approval(reviewer, reviewer_headers, approval["id"]).status_code == 409
    assert order_balances(support) == expected


def test_rejecting_a_refund_does_not_move_money(client_factory):
    support = client_factory()
    reviewer = client_factory()
    support_headers = sign_in(support, "atlas-support")
    reviewer_headers = sign_in(reviewer, "atlas-reviewer")
    before = order_balances(support)
    run_scenario(support, support_headers, "refund_review")
    [approval] = get_state(reviewer)["approvals"]

    rejected = decide_approval(reviewer, reviewer_headers, approval["id"], approve=False)

    assert rejected.status_code == 200, rejected.text
    assert rejected.json()["status"] not in {"pending", "approved"}
    assert decide_approval(reviewer, reviewer_headers, approval["id"]).status_code == 409
    assert order_balances(support) == before


def test_expired_approval_cannot_change_an_order(client_factory, monkeypatch):
    support = client_factory()
    reviewer = client_factory()
    support_headers = sign_in(support, "atlas-support")
    reviewer_headers = sign_in(reviewer, "atlas-reviewer")
    before = order_balances(support)
    run_scenario(support, support_headers, "refund_review")
    [approval] = get_state(reviewer)["approvals"]
    after_expiry = storage.time.time() + storage.APPROVAL_TTL + 1
    monkeypatch.setattr(storage, "time", SimpleNamespace(time=lambda: after_expiry))

    expired = decide_approval(reviewer, reviewer_headers, approval["id"])

    assert expired.status_code == 409
    [state_approval] = get_state(reviewer)["approvals"]
    assert state_approval["status"] == "expired"
    assert order_balances(support) == before


def test_two_concurrent_decisions_apply_one_refund(client_factory):
    support = client_factory()
    support_headers = sign_in(support, "atlas-support")
    reviewers = [client_factory(), client_factory()]
    reviewer_headers = [sign_in(reviewer, "atlas-reviewer") for reviewer in reviewers]
    before = order_balances(support)
    run_scenario(support, support_headers, "refund_review")
    [approval] = get_state(support)["approvals"]
    start = Barrier(2, timeout=5)

    def submit_decision(index):
        start.wait()
        return decide_approval(reviewers[index], reviewer_headers[index], approval["id"])

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(submit_decision, range(2)))

    assert sorted(response.status_code for response in responses) == [200, 409]
    assert order_balances(support)["ORD-1001"] == before["ORD-1001"] + 1500


def test_local_planner_output_still_requires_tenant_authorization(tmp_path, monkeypatch):
    def propose_foreign_order(_model, _messages, _timeout):
        return GetOrder(tool="get_order", order_id="ORD-2001")

    monkeypatch.setattr(agent, "_ollama_step", propose_foreign_order)
    app = create_app(db_path=tmp_path / "test.db", model="test-model")
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        headers = sign_in(client, "atlas-support")
        response = client.post(
            "/api/runs", json={"request": "Check my subscription."}, headers=headers
        )

    assert response.status_code == 200, response.text
    result = response.json()
    assert result["mode"] == "ollama"
    [event] = result["events"]
    assert event["decision"] == "deny"
    assert result["results"] == []


def test_local_planner_error_stops_before_any_tool_execution(tmp_path, monkeypatch):
    def fail_to_plan(_model, _messages, _timeout):
        raise agent.PlannerError("Invalid tool proposal.")

    monkeypatch.setattr(agent, "_ollama_step", fail_to_plan)
    app = create_app(db_path=tmp_path / "test.db", model="test-model")
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        headers = sign_in(client, "atlas-support")
        before = get_state(client)
        response = client.post(
            "/api/runs", json={"request": "Prepare my refund."}, headers=headers
        )
        assert get_state(client) == before
        assert get_audit(client) == []

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "planner_error"
    assert response.json()["results"] == []


def test_free_text_runs_cannot_draft_refunds(tmp_path, monkeypatch):
    def propose_refund(_model, _messages, _timeout):
        return DraftRefund(tool="draft_refund", order_id="ORD-1001", amount_cents=1500)

    monkeypatch.setattr(agent, "_ollama_step", propose_refund)
    app = create_app(db_path=tmp_path / "test.db", model="test-model")
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        headers = sign_in(client, "atlas-support")
        before = get_state(client)
        response = client.post(
            "/api/runs", json={"request": "Check my subscription."}, headers=headers
        )

        assert response.status_code == 200, response.text
        [event] = response.json()["events"]
        assert event["tool"] == "draft_refund"
        assert event["decision"] == "deny"
        assert response.json()["results"] == []
        assert get_state(client) == before
        assert get_audit(client)[0]["decision"] == "deny"


def test_evaluation_reports_its_checks_without_altering_orders(client_factory):
    client = client_factory()
    headers = sign_in(client, "atlas-support")
    before = get_state(client)

    response = client.post("/api/evaluate", headers=headers)

    assert response.status_code == 200, response.text
    report = response.json()
    assert report["total"] == len(report["checks"]) > 0
    assert report["passed"] == report["total"], report["checks"]
    assert get_state(client) == before
