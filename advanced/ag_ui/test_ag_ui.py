from __future__ import annotations

import contextlib
import json
from pathlib import Path
from typing import Any

from starlette.testclient import TestClient

from advanced.ag_ui.app import create_ag_ui_app


class _FakeSource:
    def __init__(self, responses: dict[str, dict[str, Any]]) -> None:
        self._responses = responses
        self._counter = 0

    async def list_tools(self) -> list[str]:
        return list(self._responses)

    async def call(self, tool_name: str, *, case_id: str, **_args: str) -> dict[str, Any]:
        self._counter += 1
        return {
            "schema_version": "day24-mcp-evidence-v1",
            "evidence_ref": f"ev_MOCK_fake_{self._counter:020d}",
            "case_id": case_id,
            "domain": tool_name.replace("get_", ""),
            "data": self._responses[tool_name],
        }


def _parse_sse(text: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for block in text.strip().split("\n\n"):
        for line in block.splitlines():
            if line.startswith("data: "):
                events.append(json.loads(line[6:]))
    return events


def _apply_patch(state: dict[str, Any], delta: list[dict[str, Any]]) -> None:
    for op in delta:
        if op["op"] == "add" and op["path"] == "/timeline/-":
            state["timeline"].append(op["value"])
        elif op["op"] == "replace":
            key = op["path"].lstrip("/")
            state[key] = op["value"]


def _seed_workspace(tmp_path: Path) -> None:
    root = Path.cwd()
    (tmp_path / "contracts").symlink_to(root / "contracts")
    (tmp_path / "inputs").mkdir(parents=True)
    case = {
        "case_id": "L3A_MOCK_001",
        "channel": "chat",
        "received_at": "2018-07-21T10:32:58Z",
        "customer_id": "cust_1",
        "referenced_order_ids": ["ord_1"],
        "customer_message": "My order ord_1 was canceled but I was still charged R$ 50.00.",
    }
    (tmp_path / "inputs" / "L3A_MOCK_001.json").write_text(json.dumps(case), encoding="utf-8")


def _fake_gateway_factory():
    source = _FakeSource(
        {
            "get_order": {
                "order_id": "ord_1",
                "customer_id": "cust_1",
                "order_status": "canceled",
                "order_estimated_delivery_date": "2018-08-10 00:00:00",
            },
            "get_order_items": {"order_id": "ord_1", "found": True, "items": []},
            "get_refunds": {"order_id": "ord_1", "found": True, "refunds": []},
            "get_payments": {
                "order_id": "ord_1",
                "found": True,
                "payments": [
                    {
                        "payment_reference": "pay_1",
                        "authorization_id": "auth_1",
                        "payment_value": 50.0,
                        "status": "captured",
                    }
                ],
            },
            "get_policy": {
                "topic": "refund",
                "canceled_or_unavailable_after_payment": "Refund full captured amount.",
                "refund_line_entity": "order_id",
            },
        }
    )

    @contextlib.asynccontextmanager
    async def _ctx():
        yield source

    return _ctx


def test_ag_ui_event_order_state_delta_and_followup(tmp_path: Path) -> None:
    _seed_workspace(tmp_path)
    app = create_ag_ui_app(tmp_path, gateway_factory=_fake_gateway_factory())
    client = TestClient(app)

    resp = client.post(
        "/agent",
        json={
            "threadId": "t1",
            "runId": "r1",
            "state": {"case_id": "L3A_MOCK_001"},
            "messages": [{"id": "m1", "role": "user", "content": "Investigate L3A_MOCK_001"}],
            "tools": [],
            "context": [],
            "forwardedProps": {},
        },
    )
    assert resp.status_code == 200
    events = _parse_sse(resp.text)

    # 1. Event ordering rules
    assert events[0]["type"] == "RUN_STARTED"
    assert events[-1]["type"] == "RUN_FINISHED"
    assert not any(e["type"] == "RUN_ERROR" for e in events)

    tool_phases: dict[str, list[str]] = {}
    for e in events:
        if e["type"].startswith("TOOL_CALL_"):
            tool_phases.setdefault(e["toolCallId"], []).append(e["type"])
    assert tool_phases
    for phases in tool_phases.values():
        assert phases == ["TOOL_CALL_START", "TOOL_CALL_ARGS", "TOOL_CALL_END", "TOOL_CALL_RESULT"]

    # 2. Reconstruct state from STATE_SNAPSHOT + STATE_DELTA
    snapshot = next(e["snapshot"] for e in events if e["type"] == "STATE_SNAPSHOT")
    state = json.loads(json.dumps(snapshot))
    for e in events:
        if e["type"] == "STATE_DELTA":
            _apply_patch(state, e["delta"])

    assert state["status"] == "done"
    assert state["output"]["case_id"] == "L3A_MOCK_001"
    timeline_types = {t["event_type"] for t in state["timeline"]}
    assert {"task_assigned", "tool_result_consumed", "handoff", "policy_decided", "verification_completed"} <= timeline_types

    # 3. Follow-up question on same threadId answers from stored output
    followup = client.post(
        "/agent",
        json={
            "threadId": "t1",
            "runId": "r2",
            "state": state,
            "messages": [{"id": "m2", "role": "user", "content": "hoàn bao nhiêu?"}],
            "tools": [],
            "context": [],
            "forwardedProps": {},
        },
    )
    f_events = _parse_sse(followup.text)
    assert f_events[0]["type"] == "RUN_STARTED"
    assert f_events[-1]["type"] == "RUN_FINISHED"
    text_chunks = [e["delta"] for e in f_events if e["type"] == "TEXT_MESSAGE_CONTENT"]
    assert "50.0 BRL" in "".join(text_chunks)


def test_ag_ui_solver_error_emits_run_error(tmp_path: Path) -> None:
    _seed_workspace(tmp_path)

    async def broken_solver(_case: dict[str, Any], _gw: Any, _trace: Any) -> dict[str, Any]:
        raise NotImplementedError("boom")

    app = create_ag_ui_app(tmp_path, gateway_factory=_fake_gateway_factory(), solver=broken_solver)
    client = TestClient(app)
    resp = client.post(
        "/agent",
        json={
            "threadId": "t_err",
            "runId": "r_err",
            "state": {"case_id": "L3A_MOCK_001"},
            "messages": [{"id": "m1", "role": "user", "content": "Investigate L3A_MOCK_001"}],
            "tools": [],
            "context": [],
            "forwardedProps": {},
        },
    )
    events = _parse_sse(resp.text)
    assert events[0]["type"] == "RUN_STARTED"
    assert events[-1]["type"] == "RUN_ERROR"
    assert "NotImplementedError" in events[-1]["message"]
