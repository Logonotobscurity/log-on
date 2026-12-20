---
document_id: LOGON-ACTION-KERNEL-V2-001
title: Action Kernel v2 — Approval Binding Specification
cluster: platform
version: 0.1.0
status: proposed
implementation_status: not_implemented
verification_status: not_run
source_repository: Logonotobscurity/log-on
source_ref: main
source_commit: f4c96f65007525ed478bf061b2c0ae758a2aff64
review_required: true
---

# Action Kernel v2 — Approval Binding Specification

> **Status:** Proposed specification. This document records a design target against the inspected repository state. It does not claim that v2 is implemented or verified.

## 1. Purpose

Extend the existing LOG_ON approval flow in `log_on/approvals.py` into a server-enforced Action Kernel.

The design must preserve the working parts of the current implementation:

- LangGraph checkpointed pause and resume.
- Named human approver identity in the web approval flow.
- Configurable approval-request expiry.
- Stale interrupt detection.
- PII-redacted approval previews.
- Hash-chained audit events.
- A shared ApprovalService used by the CLI and web interface.

The design must add the v2 invariants:

1. A stable Action vocabulary.
2. Capability classification before the four Action Gates.
3. A canonical Action hash.
4. Approval binding to the exact Action, tenant, run and interrupt.
5. Policy-version binding.
6. Expiry-bound approval grants.
7. Durable single-use consumption.
8. Enforcement at the Action execution boundary.
9. Crash-safe, idempotent decision dispatch.
10. Fail-closed handling when any binding cannot be verified.

This is a specification pass only. No application code is changed by this document.

## 2. Normative vocabulary

Use these terms consistently across the platform.

| Term | Definition |
|---|---|
| **Action** | One unit of work that the platform can inspect, draft, authorize or execute. |
| **Workflow** | A directed graph of Actions and their dependencies. |
| **Run** | One execution of a Workflow or one standalone Action. |
| **Job** | One delivery attempt by a worker to process work already recorded by the platform. |
| **Approval request** | A durable request for a named human to approve or reject one Action. |
| **Approval grant** | A short-lived, single-use authorization created after a valid human approval. |
| **Consumption record** | The durable record that proves an Approval grant was consumed once for its bound Action. |
| **Interrupt ID** | The LangGraph interrupt identifier for the exact paused approval node. It is a freshness check, not the Action identity. |

A planner step may be adapted into an Action. It must not remain an unnamed or ambiguous unit of authorization.

An approval screen may group several pending Actions for display. Each Action has its own hash, approval request, decision and grant. One decision must not authorize an unreviewed collection of Actions.

## 3. Existing implementation baseline

The inspected source is the `main` branch at commit:

`f4c96f65007525ed478bf061b2c0ae758a2aff64`

Relevant files:

- `log_on/approvals.py`
- `log_on/approval_ui.py`
- `log_on/graph.py`
- `log_on/permissions.py`
- `log_on/audit.py`
- `log_on/checkpointing.py`
- `log_on/provenance.py`
- `log_on/state.py`
- `log_on/__main__.py`
- `tests/test_approval_ui.py`

### 3.1 Present capabilities

| Capability | Observed implementation |
|---|---|
| Approval request | LangGraph pauses at the `approval` node. The checkpointer stores the interrupted graph state. |
| Named approver | The web UI derives the approver name from a configured approver token. |
| Approval-request TTL | `ApprovalService` defaults to 86,400 seconds and computes expiry from the checkpoint timestamp. |
| Stale form check | `decide()` compares a supplied interrupt ID with the current pending interrupt. |
| Decision handling | `decide()` records an audit event, resumes the graph and records feedback. |
| Audit | `AuditLog` writes append-only JSONL records with SHA-256 hash chaining. |
| Policy provenance | `provenance.py` exposes a policy version and policy hash in audit provenance. |
| Checkpoint backends | SQLite, PostgreSQL and in-memory checkpointer options exist. |

### 3.2 Gaps that v2 must close

1. `interrupt_id` is optional in `ApprovalService.decide()`. The CLI decision path does not supply it.
2. The current approval decision record does not bind to a canonical Action hash.
3. The current approval decision does not bind to the policy version that authorized the Action.
4. There is no durable single-use Approval-grant consumption ledger.
5. The current process-local `threading.Lock` is not a cross-process concurrency control.
6. `graph.py` accepts a resumed approval value containing a plain boolean and approver string.
7. `__main__.py` contains a direct `--auto-approve` resume path. This must not bypass the Action Kernel in a non-test environment.
8. The current permission model classifies tool risk but does not implement the v2 L0–L3 capability model.
9. `AgentState` contains a user field but no authoritative tenant context.
10. The current approval node can present several approval-required plan steps in one interrupt. V2 requires one authorization unit per Action.

The existing `policy_version` in audit provenance is useful evidence. It is not a substitute for an approval grant bound to that version.

## 4. Action data model

The platform must create a validated Action before it evaluates permissions or requests approval.

Conceptual TypeScript contract:

```ts
type CapabilityLevel = "L0" | "L1" | "L2" | "L3";

type ActionTarget = {
  kind: string;
  id: string;
  namespace?: string;
};

type Action = {
  action_id: string;
  action_type: string;
  parameters: JsonValue;
  target: ActionTarget | null;
  tenant_id: string;
  capability_level: CapabilityLevel;
};
```

The contract package will define the final machine-readable types. This example explains the required fields; it is not a new source of truth.

Rules:

- `action_type` is a stable, registered action identifier. Do not use a model-generated display label as an action type.
- `parameters` must pass the action-type schema before hashing.
- `target` is explicit. Use a typed target or explicit `null`; do not infer a target later during execution.
- `tenant_id` comes from authenticated server-side tenant context. Do not accept it from the planner or an untrusted request body.
- A missing tenant context is a refusal. Do not use `user` as an implicit tenant.
- Materialize schema defaults before computing the hash. The execution adapter must receive the validated parameter object represented by that hash.
- Do not allow the executor to add, replace or infer parameters after approval.

For a tool step such as `send_report`, the action adapter must define how its input fields map into `action_type`, `parameters` and `target`. The recipient or destination must be represented in the target contract, not hidden in an unbound side channel.

## 5. Capability classification and Action Gates

Classification happens before the four gates. Capability levels are not a second gate system.

| Level | Meaning |
|---|---|
| L0 | Inspect. Read-only access. |
| L1 | Draft. Create a proposal without external side effects. |
| L2 | Reversible execute. Perform an action with a defined and tested reversal path. |
| L3 | High-impact execute. Perform an action with material external, financial, operational, privacy or security consequences. |

The action registry assigns the capability level. A planner cannot lower an Action's level.

After classification, every Action passes the four mandatory gates in order:

1. **Meaning:** The Action represents the user's authorized intent. Required evidence and context are available.
2. **Scope:** The authenticated actor, tenant, resource, action type and requested parameters are within the permitted scope.
3. **Rail:** The policy permits the classified Action under current limits, restrictions and approval requirements.
4. **Trace:** The system can persist the Action identity, policy decision, approval state and execution evidence. If required trace persistence is unavailable, execution is refused.

The Rail policy determines whether an Action requires human approval. L3 Actions require an explicit named human approval. L0 and L1 do not receive execution authority. L2 approval requirements remain policy-defined. Classification alone never authorizes an Action.

The Action Kernel evaluates the gates on the server. A client, planner, model, role name or tool annotation cannot declare a gate passed.

## 6. Canonical Action hash

The Action hash is the stable identity of the operation being approved.

### 6.1 Exact hash projection

The canonical hash input contains exactly these four top-level fields:

```json
{
  "action_type": "registered.action.type",
  "parameters": {},
  "target": null,
  "tenant_id": "tenant-identifier"
}
```

Do not add `run_id`, `interrupt_id`, `action_id`, capability level, approver, policy version, expiry, token ID, decision or timestamps to this hash.

Those values have separate bindings in the Approval grant and ledger.

### 6.2 Canonicalization

Use the JSON Canonicalization Scheme (JCS), RFC 8785, to produce deterministic UTF-8 bytes. Then compute SHA-256:

```text
canonical_bytes = JCS(action_hash_projection)
action_hash = "sha256:" + lowercase_hex(SHA256(canonical_bytes))
```

Reference: https://www.rfc-editor.org/rfc/rfc8785.html

Before canonicalization:

- Validate the Action against its registered schema.
- Reject unsupported or non-I-JSON values.
- Reject ambiguous duplicate object keys.
- Materialize defaults.
- Do not silently coerce types.
- Do not perform global Unicode normalization. Any domain-specific normalization must be explicit in the action schema and applied before the Action object is frozen.

### 6.3 Hash invariants

A change to any of the following must produce a different Action hash:

- Action type.
- Any parameter value.
- Target kind, identifier or namespace.
- Tenant identifier.

Changing only the object key order must not change the hash.

The policy version is not part of the Action hash. It is a separate mandatory Approval-grant binding. A policy-version change invalidates a pending approval even when the Action hash is unchanged.

### 6.4 Policy hash and Action registry binding

The policy hash is a separate full SHA-256 digest. It binds the approval to the exact policy inputs active when the Action was classified and reviewed.

The policy-hash input set must include:

- Policy rules and policy configuration.
- Permission and tool-risk mappings.
- Guard and validation sources that can change an authorization outcome.
- The complete Action registry used for Action-type validation, capability classification, schema identity/version and executor-adapter mapping.
- Security-relevant environment settings that alter policy behaviour.

The Action registry is a mandatory policy-hash input. A change from L3 to L2, a schema change, or a change in the Action-to-executor mapping must change the policy hash and invalidate pending grants.

Construct the digest from a deterministic manifest of named inputs. Include each input name and its exact bytes or canonical serialized value. Include security-relevant environment setting names and effective values. Do not hash an unordered runtime representation.

Return the complete 64-character lowercase SHA-256 hexadecimal digest. Do not truncate it to 16 characters.

The Action hash remains exactly the four-field JCS projection defined above. The policy hash must not be inserted into the Action hash.

The hash must be computed from the exact validated Action snapshot that the executor will later run.

## 7. Approval request and grant

### 7.1 Approval request record

Create a durable Approval request when the graph pauses for a human decision.

Required fields:

| Field | Purpose |
|---|---|
| `approval_id` | Stable identifier for this approval request. |
| `action_id` | Action being reviewed. |
| `action_hash` | Canonical hash of the exact Action. |
| `action_type` | Registered Action type. |
| `tenant_id` | Trusted tenant binding. |
| `run_id` | Workflow or standalone Action Run. |
| `interrupt_id` | Exact LangGraph pause identifier. |
| `capability_level` | Classified L0–L3 level. |
| `policy_version` | Policy version used for the decision. |
| `policy_hash` | Policy provenance hash from the active policy inputs. |
| `requested_at` | Server/database timestamp for the request. |
| `expires_at` | Approval-request expiry. |
| `status` | Pending, approved, rejected, expired, revoked or superseded. |

The request must be persisted before the interface presents it as pending. Its `status` field is the decision and lifecycle state. The grant record does not repeat that status.

### 7.2 Approval grant fields

Only a successful named-human approval can create an executable Approval grant.

Required fields:

| Field | Purpose |
|---|---|
| `grant_id` | Unpredictable internal grant identifier and primary key. It is not a bearer credential. |
| `approval_id` | Request that the human approved; unique for one grant. |
| `action_hash` | Exact Action approved. |
| `capability_level` | Classified capability of the approved Action. |
| `tenant_id` | Tenant binding. |
| `run_id` | Run binding. |
| `interrupt_id` | Interrupt binding. |
| `approver_id` | Stable authenticated human identity. |
| `approver_name` | Name resolved from the authenticated identity. |
| `policy_version` | Policy version approved by the human. |
| `policy_hash` | Full 64-character policy SHA-256 digest captured at approval time. |
| `issued_at` | Grant issuance time. |
| `expires_at` | Grant expiry. |
| `consumed_at` | Null until successful consumption. This is the single-use consumption indicator. |
| `consumed_by` | Trusted executor identity that consumed the grant. |
| `execution_id` | Stable Action execution identifier. |

The grant has no separate `status` field. The Approval request owns the decision status. A grant row is created only after the request is approved. A grant is unconsumed exactly while `consumed_at IS NULL`; the parent request must also remain in the approved state.

Do not create a bearer token or token digest for the first enforcement change. The executor obtains `grant_id` from the trusted outbox row committed in the same database transaction as the approval decision. The executor loads the grant from the durable store and validates its bindings. The browser, public API, planner, prompt and logs never receive a grant credential. `grant_id` is an internal database reference, not proof of authority.

Add a bearer credential only if a later architecture requires a separate untrusted process to present a grant. That change requires its own threat model and specification.

The Approval-grant expiry must not exceed the originating Approval request expiry. It should also have a short configurable post-approval lifetime. If the grant expires before consumption, the Action remains unexecuted and requires a new review.

An automatic expiry or rejection creates a decision record, not an executable Approval grant.

### 7.3 Approver identity

The approver identity must come from verified authentication:

- The web UI resolves the identity from the authenticated approver session/token.
- The API resolves the identity from the authenticated principal.
- The CLI must use a configured authenticated approver identity or a trusted local authentication adapter. A default string such as `rhonda` is not authentication.
- The CLI must not treat a user-supplied `--by` value as proof of identity. It may be retained as display metadata only after the authenticated principal is established.

Preserve the current rule that machine identities such as `system`, `bot`, `eval` and `auto-approve` cannot act as human approvers.

## 8. Decision and consumption flow

### 8.1 Human decision

When a human approves an Action, the service must:

1. Authenticate the approver and resolve the stable human identity.
2. Load the current pending Action and approval interrupt from the durable checkpoint.
3. Require the current `interrupt_id`. Missing values are refused.
4. Rebuild the validated Action snapshot from the checkpoint.
5. Recompute the canonical Action hash.
6. Compare the computed hash with the request's stored hash and the hash displayed to the approver.
7. Confirm that the tenant matches the trusted authenticated tenant context.
8. Confirm that the policy version and policy hash still match the pending request and the active policy.
9. Re-evaluate the four Action Gates. A revoked permission or changed policy cannot be overridden by an earlier approval.
10. Verify that the approval request is still pending and unexpired.
11. In one database transaction, lock or conditionally update the pending Approval request, record the named human decision, create the grant row, and create an outbox row that references `grant_id`, `approval_id`, `run_id`, `interrupt_id` and `action_hash`.
12. Commit the request decision, grant and outbox row atomically. The request status becomes `approved`. The grant is created only after this approval decision.
13. Let a trusted dispatcher read the committed outbox row and resume the exact LangGraph interrupt using an internal typed approval reference. The dispatcher loads the grant by `grant_id`; no bearer token or token digest is required.

The database transaction, not a process-local lock, arbitrates concurrent decisions. A uniqueness constraint must prevent more than one grant for one approval request. The outbox row is the durable handoff between approval persistence and graph resume.

The approval decision must bind to the hash the human actually reviewed. Do not recompute a new hash and silently replace the pending request's hash.

### 8.2 Action-boundary consumption

The Action Kernel must verify and consume the grant immediately before the Action executor can produce a side effect.

It must verify:

- The grant exists.
- The grant has not expired.
- `consumed_at` is null.
- The tenant, run and interrupt match the trusted execution context.
- The current Action hash matches the grant's Action hash.
- The current policy version and full policy hash match the grant.
- The parent Approval request remains in `approved` state.
- The grant has not already been used for another execution.

The Approval request owns decision status. The grant has no `status` field. Rejection, expiry, revocation or supersession changes the request state and prevents grant consumption.

Consumption must use a durable atomic operation. Conceptual SQL:

```sql
UPDATE approval_grants AS g
SET consumed_at = CURRENT_TIMESTAMP,
    consumed_by = :executor_id,
    execution_id = :execution_id
WHERE g.grant_id = :grant_id
  AND g.consumed_at IS NULL
  AND g.expires_at > CURRENT_TIMESTAMP
  AND g.action_hash = :current_action_hash
  AND g.tenant_id = :trusted_tenant_id
  AND g.run_id = :current_run_id
  AND g.interrupt_id = :current_interrupt_id
  AND g.policy_version = :current_policy_version
  AND g.policy_hash = :current_policy_hash
  AND EXISTS (
    SELECT 1
    FROM approval_requests AS r
    WHERE r.approval_id = g.approval_id
      AND r.status = 'approved'
      AND r.action_hash = :current_action_hash
      AND r.tenant_id = :trusted_tenant_id
      AND r.run_id = :current_run_id
      AND r.interrupt_id = :current_interrupt_id
      AND r.policy_version = :current_policy_version
      AND r.policy_hash = :current_policy_hash
  );
```

Exactly one row must be updated. Zero rows means refusal. Do not continue to the Action executor. The grant's `consumed_at IS NULL` condition is the single-use test; the request's `status = 'approved'` condition proves the decision remains valid.

The implementation must use the database's transaction and concurrency controls. A Python process-local lock is not sufficient.

### 8.3 One grant, one Action

A grant authorizes one Action only.

If an Action's type, parameters, target or tenant changes, the hash changes and the grant is invalid.

If the Workflow is replanned, the new Action requires fresh classification, all four gates and a new approval request when required.

The `interrupt_id` remains a separate mandatory freshness check. It prevents a decision from being applied to a stale pause; it does not replace the Action hash.

## 9. Durability, crash recovery and idempotency

The existing JSONL audit log remains valuable, but it is not a transactional approval-consumption ledger.

Introduce a durable Approval store with transaction support. It may initially use the same deployment database as the checkpointer, but the Approval store must expose its own explicit transactional interface.

At minimum, the store must enforce:

- Unique `approval_id` for each approval request.
- Unique grant identifier.
- Unique `approval_id` in the grant table, so one approval request creates at most one grant.
- At most one successful consumption per grant through the conditional `consumed_at IS NULL` update.
- At most one approved decision per pending approval request.
- Stable execution identifier and durable Action-execution record for recovery.
- Durable decision-dispatch/outbox records.

A queue may wake a dispatcher. It must not become the source of truth.

Use a recoverable state transition:

```text
Approval request:
PENDING -> APPROVED | REJECTED | EXPIRED | REVOKED | SUPERSEDED

Grant:
created only for APPROVED request
consumed_at IS NULL -> consumed_at set once

Action execution:
EXECUTION_INTENT -> EXECUTING
  -> COMPLETED | FAILED | OUTCOME_UNKNOWN
```

The decision record, grant row and resume outbox command must be committed together. The outbox stores an internal `grant_id` reference, not a bearer token. A recovery worker must be able to resume a committed decision if the process stops between persistence and LangGraph resume.

The consumption transaction must also create or retrieve a durable Action-execution record with the stable `execution_id` and state `EXECUTION_INTENT`. The grant row stores that same `execution_id`. The execution record tracks dispatch and outcome; it is not a second approval-status field.

The resume dispatcher must load and validate the grant from the durable store. The grant ID alone does not authorize execution. The Action Kernel performs the atomic consumption check at the execution boundary. If a worker retries after the grant has already been consumed, it must load the existing Action-execution record and recover or reconcile that same execution. It must not consume the grant again or create a new execution ID.

Do not claim exactly-once external side effects. Use a stable idempotency key for each Action execution and pass it to the downstream adapter when supported.

If a downstream system does not support idempotency and the process fails after a request may have reached it, mark the outcome as `OUTCOME_UNKNOWN`. Reconcile before retrying. Never repeat a possibly successful side effect just because the worker did not receive a response.

The existing hash-chained audit log should receive an event containing the approval ID, Action hash, policy version, named approver, decision, grant ID, consumption result and execution outcome. Do not write grant credentials or unredacted sensitive Action parameters.

The Approval store is the authoritative transactional record. The hash-chained audit log is the tamper-evident event history and must be recoverably reconciled with committed decision events.

## 10. Direct resume and bypass prevention

All execution paths must pass through the Action Kernel. Extending `ApprovalService.decide()` is necessary but not sufficient: the Action executor is the final enforcement boundary.

The following paths must not authorize an Action by themselves:

- A direct call to `Orchestrator.resume(..., approved=True)`.
- A raw boolean in a LangGraph resume payload.
- A planner-generated `approved` field.
- A model or agent role name.
- A tool annotation.
- A client-supplied capability level.
- A stale or missing interrupt ID.
- A CLI `--auto-approve` option outside an isolated test harness.
- A free-form CLI `--by` value or its current default string.

### 10.1 Approval interrupt

For an approval interrupt:

- Only the trusted approval dispatcher may resume the approval node.
- The dispatcher loads the grant through the outbox row committed with the decision.
- The resume payload contains a typed internal approval reference, not a boolean approval assertion or bearer token.
- The Action node recomputes the Action hash and asks the kernel to atomically consume the grant before any tool call.
- Direct calls to `Orchestrator.resume(..., approved=True)` must refuse or be made inaccessible to external callers.

### 10.2 Escalation interrupt

An escalation interrupt is not an Action approval.

- It must use a separate typed escalation decision API with only the permitted choices `accept`, `retry` or `abort`.
- It must verify that the current pending node is `escalation` and that the supplied escalation interrupt is current.
- It must establish the human actor through a trusted authentication mechanism.
- It must not map `accept` to `approved=True` or route through the Action approval grant path.
- A changed retry goal creates a new planning attempt. Any resulting Action is classified and gated from the beginning.

### 10.3 CLI routing

The CLI must not fall back from the approval service to a direct boolean resume.

- `--resume RUN_ID --approve` and `--deny` are valid only when the pending node is `approval`; both must require the current interrupt ID and expected Action hash.
- If the pending node is not `approval`, these commands refuse without resuming the graph.
- `--accept`, `--abort` and `--retry-goal` are valid only for a pending `escalation` node and use the typed escalation API.
- If the pending node is not `escalation`, these commands refuse without resuming the graph.
- Remove `--auto-approve` from production operation. It may exist only in an isolated test harness guarded by an explicit test-only configuration that cannot be enabled by a normal user request.

The Action node must call the kernel before it calls `tool_caller`. No CLI path, API route, graph helper, tool adapter or worker may bypass this boundary.

## 11. Interface requirements

The first human surface remains limited to Workspace, Approval Inbox and Knowledge.

The Approval Inbox must show, for each Action:

- Human-readable description of the intended operation.
- Action type and capability level.
- Target and tenant context appropriate to the approver's access.
- Parameters and material consequences.
- Supporting evidence and relevant policy explanation.
- Action hash fingerprint, with a way to inspect or copy the full hash.
- Policy version.
- Requested time and expiry.
- Current status.

Sensitive data may be masked in ordinary views, but the approver must have enough authorized information to understand exactly what the hash represents. A redacted preview must not conceal a material destination or consequence.

The approval submission must include the expected Action hash and current interrupt ID. The server recomputes both relevant bindings. Client values are assertions to compare, not trusted inputs.

Required UI states: empty, loading, awaiting approval, running, failed, refused, expired, rejected and partial.

## 12. Error and refusal contract

Use stable machine-readable codes.

| Condition | Result |
|---|---|
| Missing or malformed approval data | `400 INVALID_APPROVAL_REQUEST` |
| No authenticated approver | `401 APPROVER_AUTH_REQUIRED` |
| Unauthorised approver or tenant mismatch | `403 APPROVER_NOT_AUTHORIZED` |
| Approval request does not exist or is no longer pending | `404 APPROVAL_NOT_PENDING` |
| Missing interrupt ID | `400 MISSING_INTERRUPT_ID` |
| Supplied interrupt ID does not match the current pause | `409 STALE_INTERRUPT` |
| Action hash mismatch | `409 ACTION_HASH_MISMATCH` |
| Policy version/hash mismatch | `409 POLICY_BINDING_STALE` |
| Grant already consumed | `409 APPROVAL_GRANT_ALREADY_CONSUMED` |
| Approval request or grant expired | `410 APPROVAL_EXPIRED` |
| Action cannot pass current policy | `403 ACTION_REFUSED_BY_POLICY` |
| Required tenant context unavailable | `403 TENANT_CONTEXT_REQUIRED` |
| Grant store or mandatory trace unavailable | `503 AUTHORIZATION_STORE_UNAVAILABLE` |

Refusal responses must not reveal protected Action details to an unauthorised caller.

A refusal must not execute, partially execute or automatically replan the protected Action.

## 13. Migration and compatibility

Legacy pending interrupts do not contain the complete v2 Action binding.

Do not infer a canonical Action hash from an old redacted preview. Do not infer a tenant from the existing `user` field. Do not approve a legacy interrupt using the old optional interrupt check.

On activation of v2:

- Do not migrate legacy pending checkpoints into v2 Approval requests or grants.
- The current legacy interrupt represents one pause over every approval-gated plan step. It does not contain one independently bound Action approval per step.
- Existing legacy pending checkpoints must expire or be explicitly rejected/denied. They must not be converted into grants by reconstructing hashes from redacted previews.
- A new Action must be constructed and pass through classification and all four gates.
- A new Approval request must be created for each Action when required.
- Existing audit events remain historical records; do not rewrite them.
- Existing CLI and web callers must migrate together so no direct resume path remains.

## 14. Required test plan

**Test status: NOT RUN.** This section defines required tests. It does not report completed results.

### 14.1 Canonical hash tests

- Same Action with different JSON key order produces the same hash.
- Different Action type produces a different hash.
- Different parameter value produces a different hash.
- Different target produces a different hash.
- Different tenant produces a different hash.
- Missing tenant is refused.
- Schema defaults are materialized before hashing.
- Non-I-JSON and ambiguous inputs are refused.
- Policy-version changes do not change the Action hash but do invalidate an existing grant.
- The policy hash is a full 64-character lowercase SHA-256 digest.
- Changing the Action registry's capability classification changes the policy hash.
- Changing an Action schema identity/version or executor mapping changes the policy hash.
- Reordering the deterministic policy-input manifest does not change the digest when its canonical order is preserved.

### 14.2 Approval binding tests

- Web, API and CLI require the interrupt ID.
- All three paths require the expected Action hash.
- Missing interrupt ID is refused.
- Stale interrupt ID is refused.
- Mutated parameters are refused.
- Mutated target is refused.
- Cross-tenant grant use is refused.
- Changed policy version or hash is refused.
- Machine approver identities are refused.
- A free-form CLI approver name cannot authorize an Action.
- An expired approval request is denied.
- An expired grant cannot be consumed.

### 14.3 Single-use and concurrency tests

- Two concurrent consumption attempts result in one successful consumption at most.
- A second consumption is refused.
- Two concurrent decisions cannot create two grants for one approval request.
- A duplicate resume command does not duplicate execution.
- A process crash after decision persistence is recovered from the outbox.
- A process crash after grant consumption does not cause a blind repeat.
- The grant record identifies the approval request, Action hash, policy binding, approver and executor.
- The grant schema has no `status` field; decision status belongs to the Approval request.
- A grant is inserted only when the request is approved.
- Grant consumption is determined by `consumed_at IS NULL`, together with the parent request remaining approved.
- The decision, grant and outbox row commit atomically.
- The executor loads `grant_id` from the trusted outbox row; no bearer token or token digest is created or transported.

### 14.4 Bypass and execution tests

- Direct `Orchestrator.resume(approved=True)` cannot execute an approval-required Action without a valid grant.
- A raw boolean resume payload is refused at the approval node.
- `--auto-approve` is refused in production configuration.
- CLI `--resume --approve` and `--deny` refuse when the pending node is not `approval`; they do not call `orch.resume`.
- CLI `--accept`, `--abort` and `--retry-goal` refuse when the pending node is not `escalation`.
- Escalation decisions use a typed API and cannot create or consume an Action Approval grant.
- Missing interrupt ID is refused by CLI, web and API.
- Missing expected Action hash is refused by CLI, web and API.
- The Action Kernel executes before `tool_caller`.
- Changed plans require new approvals.
- No tool adapter can execute an approval-required Action outside the kernel.
- An unknown external outcome is reconciled before retry.

### 14.5 Audit tests

- Decision and consumption events include the Action hash and policy version.
- Audit chain verification remains valid.
- No bearer token or token digest is created for the initial single-process/internal-outbox flow.
- The internal `grant_id` reference is never exposed as a browser or public API credential.
- Redaction does not remove fields needed to verify the Action binding.
- Recovery does not silently omit a committed decision event.

## 15. Acceptance criteria

This specification can move from Proposed to Accepted only after review of:

1. The Action type and target mapping for the existing `send_report` tool.
2. The trusted tenant-context source.
3. The Approval store and transaction boundary.
4. The internal outbox-to-dispatcher grant-reference flow between ApprovalService, LangGraph and the Action Kernel. No bearer token or token digest is part of the initial design.
5. The full policy-hash input manifest, including the Action registry, and the policy-version invalidation rule.
6. The grant schema with no grant status field; Approval request status owns the decision state.
7. The internal outbox `grant_id` flow with no bearer token or token digest in the first enforcement change.
8. The direct-resume, escalation-resume and test-only auto-approve restrictions across every CLI, web, API and graph path.
9. The legacy pending-interrupt expiry/rejection rule; no conversion of legacy checkpoints into grants.

Implementation can move to Verified only after the required tests pass against the actual repository commit and their evidence is recorded.

## 16. Source references

- [approvals.py](https://github.com/Logonotobscurity/log-on/blob/f4c96f65007525ed478bf061b2c0ae758a2aff64/log_on/approvals.py)
- [approval_ui.py](https://github.com/Logonotobscurity/log-on/blob/f4c96f65007525ed478bf061b2c0ae758a2aff64/log_on/approval_ui.py)
- [graph.py](https://github.com/Logonotobscurity/log-on/blob/f4c96f65007525ed478bf061b2c0ae758a2aff64/log_on/graph.py)
- [permissions.py](https://github.com/Logonotobscurity/log-on/blob/f4c96f65007525ed478bf061b2c0ae758a2aff64/log_on/permissions.py)
- [audit.py](https://github.com/Logonotobscurity/log-on/blob/f4c96f65007525ed478bf061b2c0ae758a2aff64/log_on/audit.py)
- [checkpointing.py](https://github.com/Logonotobscurity/log-on/blob/f4c96f65007525ed478bf061b2c0ae758a2aff64/log_on/checkpointing.py)
- [provenance.py](https://github.com/Logonotobscurity/log-on/blob/f4c96f65007525ed478bf061b2c0ae758a2aff64/log_on/provenance.py)
- [state.py](https://github.com/Logonotobscurity/log-on/blob/f4c96f65007525ed478bf061b2c0ae758a2aff64/log_on/state.py)
- [__main__.py](https://github.com/Logonotobscurity/log-on/blob/f4c96f65007525ed478bf061b2c0ae758a2aff64/log_on/__main__.py)
- [test_approval_ui.py](https://github.com/Logonotobscurity/log-on/blob/f4c96f65007525ed478bf061b2c0ae758a2aff64/tests/test_approval_ui.py)
- [RFC 8785 — JSON Canonicalization Scheme](https://www.rfc-editor.org/rfc/rfc8785.html)
