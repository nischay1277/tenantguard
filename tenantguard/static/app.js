"use strict";

const $ = (id) => document.getElementById(id);
const nav = [...document.querySelectorAll("[data-view]")];
const state = { session: null, scenarios: [], selected: null, view: "console", busy: false };
const money = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" });

function element(tag, label = "", className = "") {
  const node = document.createElement(tag);
  node.textContent = label;
  node.className = className;
  return node;
}

function replaceWithMessage(id, message) {
  $(id).replaceChildren(element("p", message, "empty"));
}

function formatStatus(value) {
  const words = String(value ?? "").replace(/[_-]/g, " ");
  return words ? words[0].toUpperCase() + words.slice(1) : "Unknown";
}

function statusTone(value) {
  const status = String(value ?? "").toLowerCase();
  if (/denied|deny|blocked|block|failed|error|rejected|expired/.test(status)) return "negative";
  if (/approval|pending|review|waiting|proposed/.test(status)) return "caution";
  if (/allowed|allow|complete|approved|passed|success|applied/.test(status)) return "positive";
  return "neutral";
}

function badge(status) {
  return element("span", formatStatus(status), "pill " + statusTone(status));
}

function updatePill(id, status) {
  const pill = $(id);
  pill.className = "pill " + statusTone(status);
  pill.textContent = formatStatus(status);
}

async function api(path, { body, signingIn = false } = {}) {
  const options = { credentials: "same-origin", headers: { Accept: "application/json" } };
  if (body !== undefined) {
    options.method = "POST";
    options.headers["Content-Type"] = "application/json";
    if (signingIn) {
      options.headers["X-TenantGuard-Demo"] = "1";
    } else {
      options.headers["X-CSRF-Token"] = state.session.csrf;
    }
    options.body = JSON.stringify(body);
  }
  const response = await fetch("/api" + path, options);
  const data = await response.json();
  if (!response.ok) {
    const detail = typeof data.detail === "string" ? data.detail : "Request returned " + response.status + ".";
    const failure = new Error(detail);
    failure.status = response.status;
    throw failure;
  }
  return data;
}

function syncControls() {
  const locked = state.busy || !state.session;
  $("persona").disabled = state.busy;
  $("run-scenario").disabled = locked || !state.selected;
  for (const control of document.querySelectorAll(
    "#live-form button, #run-checks, #refresh-state, #refresh-audit, .scenario-card, .review-action"
  )) {
    control.disabled = locked;
  }
  for (const control of nav) control.disabled = state.busy;
}

async function perform(work) {
  if (state.busy) return;
  state.busy = true;
  $("notice").hidden = true;
  syncControls();
  try {
    await work();
  } catch (error) {
    $("notice").textContent = error.message;
    $("notice").hidden = false;
    if (state.session) $("persona").value = state.session.persona;
  } finally {
    state.busy = false;
    syncControls();
  }
}

function selectScenario(id) {
  state.selected = state.scenarios.find((scenario) => scenario.id === id) ?? null;
  for (const card of $("scenarios").querySelectorAll("button")) {
    card.setAttribute("aria-pressed", String(card.dataset.scenario === id));
  }
  $("scenario-request").textContent = state.selected?.request ?? "";
  $("scenario-request").hidden = !state.selected?.request;
  syncControls();
}

async function loadScenarios() {
  const response = await api("/scenarios");
  state.scenarios = response.scenarios;
  const cards = state.scenarios.map((scenario) => {
    const card = element("button", "", "scenario-card");
    card.type = "button";
    card.dataset.scenario = scenario.id;
    card.append(element("strong", scenario.title), element("span", scenario.description));
    card.addEventListener("click", () => selectScenario(scenario.id));
    return card;
  });
  $("scenarios").replaceChildren(...cards);
  selectScenario(state.scenarios[0]?.id);
  $("model-status").textContent = response.live_model ? "Local model · " + response.live_model : "Offline replay";
  $("model-status").className = "pill " + (response.live_model ? "positive" : "neutral");
  $("live-form").hidden = !response.live_model;
}

function clearRun() {
  updatePill("run-status", "ready");
  $("run-time").textContent = "";
  replaceWithMessage("run-timeline", "Run a scenario to inspect the tool calls and access decisions.");
  $("run-summary").textContent = "The run summary and tool results will appear here.";
  $("run-summary").className = "empty";
  $("run-results").replaceChildren();
}

function applySession(session) {
  state.session = session;
  $("persona").value = session.persona;
  $("tenant-name").textContent = session.tenant;
  $("tenant-name").title = session.display_name + " · " + session.role;
  $("review-help").textContent = session.persona === "atlas-reviewer"
    ? "Approve a request to apply its amount to the synthetic order. A decision can only be applied once."
    : "Switch to Atlas · Reviewer to review pending Atlas requests.";
  $("live-form").reset();
  clearRun();
  replaceWithMessage("orders-list", "Loading orders…");
  replaceWithMessage("approvals-list", "Loading the review queue…");
  replaceWithMessage("audit-log", "Loading audit history…");
  replaceWithMessage("checks-list", "Run the suite to verify authorization and refund behavior.");
}

async function signIn(persona) {
  const session = await api("/session", { body: { persona }, signingIn: true });
  applySession(session);
  await refreshView();
}

function renderRun(run) {
  updatePill("run-status", run.status);
  $("run-time").textContent = [run.mode ? formatStatus(run.mode) : "", Math.round(run.duration_ms) + " ms"]
    .filter(Boolean)
    .join(" · ");
  $("run-summary").textContent = run.summary;
  $("run-summary").className = "summary";
  const steps = (run.events ?? []).map((event) => {
    const row = element("div", "", "step");
    const index = element("span", String(event.seq).padStart(2, "0"), "step-index");
    const body = element("div", "", "step-body");
    const headline = element("div", "", "step-title");
    headline.append(element("code", event.tool), element("span", event.resource, "metadata"));
    body.append(headline, element("p", event.reason, "step-reason"));
    row.append(index, body, badge(event.decision));
    return row;
  });
  if (steps.length) {
    $("run-timeline").replaceChildren(...steps);
  } else {
    replaceWithMessage("run-timeline", "The agent made no tool calls.");
  }
  const results = (run.results ?? []).map((entry) => {
    const details = element("details", "", "result");
    const label = element("summary", entry.tool);
    details.append(label, element("pre", JSON.stringify(entry.data, null, 2)));
    return details;
  });
  if (results[0]) results[0].open = true;
  $("run-results").replaceChildren(...results);
}

async function runRequest(body) {
  clearRun();
  updatePill("run-status", "running");
  replaceWithMessage("run-timeline", "Waiting for tool decisions…");
  try {
    renderRun(await api("/runs", { body }));
  } catch (error) {
    updatePill("run-status", "failed");
    replaceWithMessage("run-timeline", "The run did not return a tool trace.");
    throw error;
  }
}

function renderTable(id, headings, rows, emptyMessage) {
  if (!rows.length) {
    replaceWithMessage(id, emptyMessage);
    return;
  }
  const table = element("table");
  const head = element("thead");
  const headRow = element("tr");
  for (const label of headings) {
    const cell = element("th", label);
    cell.scope = "col";
    headRow.append(cell);
  }
  head.append(headRow);
  const body = element("tbody");
  for (const row of rows) {
    const tr = element("tr");
    for (const value of row) {
      const cell = element("td");
      if (value instanceof Node) cell.append(value);
      else cell.textContent = value ?? "—";
      tr.append(cell);
    }
    body.append(tr);
  }
  table.append(head, body);
  $(id).replaceChildren(table);
}

function reviewButtons(approval) {
  if (state.session.persona !== "atlas-reviewer" || approval.status !== "pending") return "—";
  const actions = element("div", "", "review-actions");
  for (const approve of [true, false]) {
    const label = approve ? "Approve" : "Reject";
    const button = element("button", label, "button compact secondary review-action");
    button.type = "button";
    button.setAttribute("aria-label", label + " refund for " + approval.order_id);
    button.addEventListener("click", () => perform(async () => {
      await api("/approvals/" + encodeURIComponent(approval.id) + "/decision", { body: { approve } });
      await loadOrderState();
    }));
    actions.append(button);
  }
  return actions;
}

async function loadOrderState() {
  const data = await api("/state");
  const orderRows = data.orders.map((order) => [
    element("code", order.id), order.product, badge(order.status),
    money.format(order.total_cents / 100), money.format(order.refunded_cents / 100)
  ]);
  const approvalRows = data.approvals.map((approval) => [
    element("code", approval.order_id), money.format(approval.amount_cents / 100),
    approval.requested_by, badge(approval.status), reviewButtons(approval)
  ]);
  renderTable("orders-list", ["Order", "Product", "Status", "Total", "Refunded"], orderRows, "No orders in this workspace.");
  renderTable("approvals-list", ["Order", "Amount", "Requested by", "Status", "Decision"], approvalRows,
    "No refund requests. Run a refund scenario to create one.");
}

async function loadAudit() {
  const data = await api("/audit");
  const rows = data.events.map((event) => [
    element("code", String(event.run_id ?? "—").slice(0, 12)),
    element("code", event.tool), event.resource || "—", badge(event.decision), event.reason
  ]);
  renderTable("audit-log", ["Run", "Tool", "Resource", "Decision", "Reason"], rows,
    "No decisions recorded for this workspace.");
}

async function runChecks() {
  replaceWithMessage("checks-list", "Running policy checks…");
  try {
    const result = await api("/evaluate", { body: {} });
    const heading = element("div", "", "check-total");
    const count = element("strong", result.passed + " / " + result.total);
    heading.append(count, element("span", "checks passed"));
    const rows = result.checks.map((check) => {
      const row = element("div", "", "check-row");
      const copy = element("div");
      copy.append(element("strong", check.name), element("p", check.detail));
      row.append(copy, badge(check.passed ? "passed" : "failed"));
      return row;
    });
    $("checks-list").replaceChildren(heading, ...rows);
  } catch (error) {
    replaceWithMessage("checks-list", "The policy checks could not finish.");
    throw error;
  }
}

async function refreshView() {
  if (state.view === "approvals") await loadOrderState();
  if (state.view === "audit") await loadAudit();
}

for (const button of nav) {
  button.addEventListener("click", () => perform(async () => {
    state.view = button.dataset.view;
    for (const item of nav) {
      const active = item === button;
      if (active) item.setAttribute("aria-current", "page");
      else item.removeAttribute("aria-current");
      $("view-" + item.dataset.view).hidden = !active;
    }
    if (state.session) await refreshView();
  }));
}

$("persona").addEventListener("change", (event) => perform(() => signIn(event.target.value)));
$("run-scenario").addEventListener("click", () => perform(() => runRequest({ scenario: state.selected.id })));
$("live-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const request = $("live-request").value.trim();
  if (!request) {
    $("live-request").focus();
    return;
  }
  const attachment = $("live-attachment").value.trim();
  perform(() => runRequest(attachment ? { request, attachment } : { request }));
});
$("refresh-state").addEventListener("click", () => perform(loadOrderState));
$("refresh-audit").addEventListener("click", () => perform(loadAudit));
$("run-checks").addEventListener("click", () => perform(runChecks));

perform(async () => {
  try {
    applySession(await api("/session"));
  } catch (error) {
    if (error.status !== 401) throw error;
    await signIn("atlas-support");
  }
  await loadScenarios();
});
