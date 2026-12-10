from __future__ import annotations

import json
from pathlib import Path

import pytest
from mcp import Client
from mcp.server.apps import APP_MIME_TYPE

from advanced.mcp_apps.server import UI_RESOURCE_URI, create_case_review_server


def _seed_case(tmp_path: Path, case_id: str, *, unlinked_ref: bool = False) -> None:
    (tmp_path / "outputs").mkdir(parents=True, exist_ok=True)
    (tmp_path / "traces").mkdir(parents=True, exist_ok=True)
    refs = ["ev_MOCK_valid_ref_123456789012"]
    if unlinked_ref:
        refs.append("ev_MOCK_unlinked_ref_1234567890")
    output = {
        "schema_version": "day24-l3a-output-v2",
        "case_id": case_id,
        "assessment": {"primary_issue": "canceled_order_paid", "case_status": "action_required", "confidence": 0.95},
        "affected_entities": {"order_ids": ["ord_1"], "item_ids": [], "seller_ids": [], "payment_references": [], "shipment_ids": []},
        "root_cause_analysis": {"ranked_causes": [{"cause_code": "CANCELED_ORDER_PAID", "rank": 1}], "responsible_parties": [{"party_type": "platform", "party_id": None}]},
        "evidence_refs": refs,
        "data_conflicts": [],
        "financial_resolution": {"currency": "BRL", "recommended_refund_brl": 50.0, "refund_lines": [{"reason_code": "CANCELED_ORDER_REFUND", "amount_brl": 50.0, "entity_id": "ord_1"}]},
        "resolution_actions": ["ISSUE_FULL_REFUND"],
    }
    (tmp_path / "outputs" / f"{case_id}.json").write_text(json.dumps(output), encoding="utf-8")
    events = [
        {"schema_version": "day24-trace-event-v1", "event_id": "evt_123456789012", "case_id": case_id, "event_type": "task_assigned", "occurred_at": "2026-12-10T00:00:00Z", "actor": "coordinator", "target": "order-agent", "decision_code": "LOOKUP_ORDER"},
        {"schema_version": "day24-trace-event-v1", "event_id": "evt_123456789013", "case_id": case_id, "event_type": "tool_result_consumed", "occurred_at": "2026-12-10T00:00:01Z", "actor": "order-agent", "tool_name": "get_order", "evidence_refs": ["ev_MOCK_valid_ref_123456789012"]},
    ]
    (tmp_path / "traces" / "trace.jsonl").write_text(
        "\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8"
    )


def test_mcp_apps_case_review_end_to_end(tmp_path: Path) -> None:
    import asyncio

    _seed_case(tmp_path, "L3A_MOCK_001", unlinked_ref=True)
    server = create_case_review_server(tmp_path)

    async def scenario() -> None:
        async with Client(server) as client:
            tools_res = await client.list_tools()
            by_name = {t.name: t for t in tools_res.tools}
            assert "review_case" in by_name
            assert by_name["review_case"].meta["ui"]["resourceUri"] == UI_RESOURCE_URI
            assert "flag_case" in by_name
            assert by_name["flag_case"].meta["ui"]["visibility"] == ["app"]

            res = await client.read_resource(UI_RESOURCE_URI)
            assert res.contents[0].mime_type == APP_MIME_TYPE
            assert "textContent" in res.contents[0].text
            assert "innerHTML" not in res.contents[0].text

            review = await client.call_tool("review_case", {"case_id": "L3A_MOCK_001"})
            sc = review.structured_content
            assert sc["case_id"] == "L3A_MOCK_001"
            ev_map = {e["ref"]: e["consumed_by"] for e in sc["evidence_refs"]}
            assert ev_map["ev_MOCK_valid_ref_123456789012"] == "order-agent"
            assert ev_map["ev_MOCK_unlinked_ref_1234567890"] == "không liên kết"

            bad = await client.call_tool("review_case", {"case_id": "../secrets"})
            assert bad.is_error is True

            f1 = await client.call_tool("flag_case", {"case_id": "L3A_MOCK_001", "reason_code": "NEEDS_HUMAN_AUDIT"})
            f2 = await client.call_tool("flag_case", {"case_id": "L3A_MOCK_001", "reason_code": "NEEDS_HUMAN_AUDIT"})
            assert f1.structured_content["duplicate"] is False
            assert f2.structured_content["duplicate"] is True

            flagged = await client.call_tool("list_flagged", {})
            assert len(flagged.structured_content["result"]) == 1

            cases = await client.call_tool("list_cases", {})
            assert cases.structured_content["result"] == ["L3A_MOCK_001"]

    asyncio.run(scenario())
