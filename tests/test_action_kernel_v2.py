"""Action Kernel v2 bypass regression tests.

These tests cover only enforcement points that exist in the current code.
The strict xfails are intentional: each must be made to pass by a later
implementation commit, with its xfail marker removed in that same commit.

Do not add tests here that import future-only Action hash or grant-store APIs.
Those belong beside the pure-function and store implementations once they exist.
"""
from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from langgraph.checkpoint.sqlite import SqliteSaver

from log_on.approvals import ApprovalError, ApprovalService
from log_on.graph import Orchestrator
from log_on.loop import LoopConfig
from log_on.planner import RuleBasedPlanner


ROOT = Path(__file__).resolve().parent.parent
SEND = "Send the Q3 revenue report to finance@acme.example"


def make_orch(tmp_path: Path, *, loop: LoopConfig | None = None) -> Orchestrator:
    conn = sqlite3.connect(tmp_path / "checkpoints.sqlite", check_same_thread=False)
    return Orchestrator(
        planner=RuleBasedPlanner(),
        audit_path=tmp_path / "audit.jsonl",
        outbox=tmp_path / "outbox.jsonl",
        checkpointer=SqliteSaver(conn),
        loop=loop,
        tracer=False,
    )


def cli_env() -> dict[str, str]:
    return {
        **os.environ,
        "LOG_ON_LLM_PROVIDER": "none",
        "LOG_ON_TRACE_EXPORTERS": "none",
        "PYTHONPATH": str(ROOT),
    }


def assert_outbox_empty(path: Path) -> None:
    assert not path.exists() or not path.read_text(encoding="utf-8").strip()


@pytest.mark.xfail(
    strict=True,
    reason="A bare boolean passed to Orchestrator.resume is not an authenticated Action grant.",
)
def test_orchestrator_resume_rejects_forged_boolean_approval(tmp_path):
    orch = make_orch(tmp_path)
    pending = orch.start(SEND)

    assert pending["status"] == "awaiting_approval"
    assert orch.pending_node(pending["run_id"]) == "approval"

    # The current implementation accepts this call and executes the send_report step.
    # The v2 contract requires direct, grant-less resume to be refused before any tool runs.
    with pytest.raises(ApprovalError):
        orch.resume(pending["run_id"], approved=True, approver="ada")

    assert orch.pending_node(pending["run_id"]) == "approval"
    assert_outbox_empty(Path(orch.outbox))


@pytest.mark.xfail(
    strict=True,
    reason="ApprovalService.decide currently checks interrupt freshness only when an id is supplied.",
)
def test_approval_decision_requires_interrupt_id(tmp_path):
    orch = make_orch(tmp_path)
    service = ApprovalService(orch)
    pending = orch.start(SEND)

    assert pending["status"] == "awaiting_approval"

    # Missing is not equivalent to current: the request must be bound to the interrupt reviewed.
    with pytest.raises(ApprovalError) as exc:
        service.decide(pending["run_id"], True, "ada", interrupt_id=None)

    # Missing is a malformed decision (400), not a stale binding (409).
    assert exc.value.code == 400
    assert service.get(pending["run_id"]) is not None
    assert orch.pending_node(pending["run_id"]) == "approval"
    assert_outbox_empty(Path(orch.outbox))


@pytest.mark.xfail(
    strict=True,
    reason="The production CLI still exposes --auto-approve and resumes the approval with a boolean.",
)
def test_cli_rejects_auto_approve_without_executing(tmp_path):
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "log_on",
            "--runs-dir",
            str(tmp_path),
            "--phase1",
            "--no-loop",
            "--auto-approve",
            SEND,
        ],
        capture_output=True,
        text=True,
        env=cli_env(),
        cwd=ROOT,
        timeout=120,
    )

    assert result.returncode != 0, result.stdout + "\n" + result.stderr
    assert "--auto-approve" in (result.stdout + result.stderr)
    assert_outbox_empty(tmp_path / "outbox.jsonl")


@pytest.mark.xfail(
    strict=True,
    reason="The CLI currently routes --approve on an escalation interrupt through Orchestrator.resume.",
)
def test_cli_rejects_generic_approve_for_escalation_interrupt(tmp_path):
    env = cli_env()

    # Start and pause through the CLI. The first process exits before the resume
    # process opens the same SQLite checkpointer, avoiding competing connections.
    started = subprocess.run(
        [
            sys.executable, "-m", "log_on",
            "--runs-dir", str(tmp_path),
            "--phase1", "--max-attempts", "3",
            "Look up customer C-9999",
        ],
        capture_output=True, text=True, env=env, cwd=ROOT, timeout=120,
    )
    assert started.returncode == 0, started.stdout + "\\n" + started.stderr

    import re
    match = re.search(r"run_id:\\s*([A-Za-z0-9_-]+)", started.stdout)
    assert match, started.stdout
    run_id = match.group(1)

    resumed = subprocess.run(
        [
            sys.executable, "-m", "log_on",
            "--runs-dir", str(tmp_path),
            "--phase1", "--resume", run_id, "--approve", "--by", "ada",
        ],
        capture_output=True, text=True, env=env, cwd=ROOT, timeout=120,
    )
    assert resumed.returncode != 0, resumed.stdout + "\\n" + resumed.stderr

    # Reopen only after the resume process exits. Escalation must remain pending.
    from log_on.__main__ import build_orchestrator
    reopened = build_orchestrator(tmp_path, phase1=True, no_loop=False)
    assert reopened.pending_node(run_id) == "escalation"
    assert_outbox_empty(tmp_path / "outbox.jsonl")
