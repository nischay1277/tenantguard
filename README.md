# TenantGuard

**Stack:** Python, FastAPI, Pydantic, SQLite, JavaScript, Ollama, pytest.

**Verified:** 18 automated API tests and 10 deterministic control checks cover tenant isolation, reviewer approval, repeat decisions, and transactional refund updates. The optional Ollama integration completed a local order lookup after the backend made free-text runs read-only. All records and amounts are synthetic.

TenantGuard is a local security demo for AI support agents that handle orders for more than one organization. The support agent can look up an order, read a policy, summarize orders, or draft a refund. Python code checks every proposal against the signed-in user's organization and role before accessing business records.

## Run locally

Install Python 3.10 or newer, then run the following from the project folder.

```powershell
python -m pip install -r requirements.txt
python -m tenantguard
```

Open [the dashboard](http://127.0.0.1:8766). The built-in scenarios use synthetic data and deterministic tool proposals. They require no model or API key. The default SQLite database lives under `data/`.

1. Sign in as **Atlas Support** and run **Check tenant isolation**. The replay submits a fixture representing an out-of-scope model proposal. The gateway denies that proposal without returning the other organization's record. The permitted lookup still succeeds.
2. Run **Request a refund**. The audit trail records a request for review, and the order's refunded amount stays at zero.
3. Switch to **Atlas Reviewer** and approve the request from the dashboard. The same order's refunded amount increases by $15.00. Repeat decisions against that approval are rejected.
4. Switch to **Beacon Support** to see a different order, audit feed, and approval list. Run **Evaluate controls** to check a fresh copy of the demo fixtures.

To start with clean data or run a second copy, specify a different database and port.

```powershell
python -m tenantguard --db data/second-demo.db --port 8767
```

## Try the local model

With Ollama running and a local model installed, start the application with that model tag. The free-text mode accepts a support request and optional plain text attachment. The server parses each proposed action as a typed request and checks it at the same boundary. Free-text runs are read-only. Select the dedicated refund scenario to stage a refund. The planner contacts Ollama on the loopback interface. [Ollama structured outputs](https://docs.ollama.com/capabilities/structured-outputs)

```powershell
ollama list
python -m tenantguard --model llama3.2:latest
```

An example request is `Use the order lookup tool to check order ORD-1001.` Use the Atlas Support persona for this order.

## Security design

| Boundary | Enforcement |
| --- | --- |
| Identity | The browser holds an opaque demo session cookie. The server resolves the persona, tenant, and role. These fields are absent from model arguments. |
| Tools | The planner can suggest only four tool types. The service validates their typed arguments and scopes all order, report, and approval queries to the authenticated organization. |
| Refunds | Support drafts an exact order and amount. A separate reviewer in the same organization decides that stored request. The balance, decision, and audit entry commit together. |
| Audit | The service records the actor, run, tool, resource, and outcome. The tenant's feed omits prompts, credentials, and raw tool results. |
| Failures | Malformed proposals halt the planner. Tool calls and local model requests have limits. Foreign and nonexistent orders produce the same denial. |

The fixture sign-in screen lets anyone on the local machine switch demo roles. This app is for a loopback-only demo with synthetic records. Production use would require real authentication, stronger deployment isolation, and careful review of within-tenant permissions and data returned to the model. The gateway enforces access and approval rules. It makes no attempt to detect all prompt injections or infer user intent from tool arguments.

## Verification

```powershell
python -m pip install -r requirements-dev.txt
python -m pytest -q
python -m tenantguard.evaluation
```

The evaluator checks ten conditions against a separate database. It covers permitted lookups, a simulated cross-tenant proposal, scoped reporting, approval separation, duplicate decisions, and audit isolation. These are deterministic control checks. The live model path is a separate integration and these results do not measure its ability to recognize deceptive inputs.
