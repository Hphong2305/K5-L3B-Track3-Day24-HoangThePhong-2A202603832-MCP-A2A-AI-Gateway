from __future__ import annotations

from datetime import date, datetime
from typing import Any

from . import OUTPUT_SCHEMA_VERSION
from .resilience import ResilientGateway
from .trace import TraceWriter


def _parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    text = value.strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    return dt.replace(tzinfo=None)


def _parse_date(value: str | None) -> date | None:
    dt = _parse_dt(value)
    return dt.date() if dt is not None else None


def _round_brl(amount: float) -> float:
    return round(float(amount), 2)


class _WorkflowContext:
    """Shared per-case context for trace emission and evidence tracking."""

    def __init__(
        self, case_id: str, gateway: ResilientGateway, trace: TraceWriter
    ) -> None:
        self.case_id = case_id
        self.gateway = gateway
        self.trace = trace
        self.evidence_refs: list[str] = []

    def assign(self, target: str, decision_code: str) -> None:
        self.trace.emit(
            case_id=self.case_id,
            event_type="task_assigned",
            actor="coordinator",
            target=target,
            decision_code=decision_code,
        )

    def handoff(self, actor: str, decision_code: str) -> None:
        self.trace.emit(
            case_id=self.case_id,
            event_type="handoff",
            actor=actor,
            target="coordinator",
            decision_code=decision_code,
        )

    async def call_tool(
        self, actor: str, tool_name: str, *, allow_error: bool = False, **kwargs: Any
    ) -> dict[str, Any] | None:
        if allow_error:
            outcome = await self.gateway.try_call(
                tool_name, case_id=self.case_id, **kwargs
            )
            if not outcome.ok or outcome.evidence is None:
                return None
            ev = outcome.evidence
        else:
            ev = await self.gateway.call(tool_name, case_id=self.case_id, **kwargs)
        ref = ev["evidence_ref"]
        if ref not in self.evidence_refs:
            self.evidence_refs.append(ref)
        self.trace.emit(
            case_id=self.case_id,
            event_type="tool_result_consumed",
            actor=actor,
            tool_name=tool_name,
            evidence_refs=[ref],
        )
        return ev


def _classify_intent(message: str) -> str:
    text = (message or "").lower()
    if any(k in text for k in ("twice", "duplicate", "more than one charge", "several payments")):
        return "duplicate_or_split"
    if any(k in text for k in ("more than the price", "does not match", "overcharged")):
        return "payment_mismatch"
    if any(k in text for k in ("late", "promised date", "delayed", "arrived", "compensation")):
        return "late_delivery"
    if any(k in text for k in ("canceled", "cancelled", "out of stock", "unavailable")):
        return "canceled_or_unavailable"
    if any(k in text for k in ("refund", "haven't received", "still waiting")):
        return "refund"
    return "general"


async def _run_order_agent(
    ctx: _WorkflowContext, order_id: str
) -> dict[str, Any]:
    ctx.assign("order-agent", "LOOKUP_ORDER")
    order_ev = await ctx.call_tool("order-agent", "get_order", order_id=order_id)
    assert order_ev is not None
    order_data = order_ev["data"]
    if order_data.get("found") is False:
        ctx.handoff("order-agent", "ORDER_NOT_FOUND")
        return {"found": False, "order": order_data, "items": [], "order_ref": order_ev["evidence_ref"]}

    items_ev = await ctx.call_tool("order-agent", "get_order_items", order_id=order_id)
    assert items_ev is not None
    items_data = items_ev["data"]
    items = items_data.get("items", [])
    ctx.handoff("order-agent", "ORDER_FOUND")
    return {
        "found": True,
        "order": order_data,
        "items": items,
        "order_ref": order_ev["evidence_ref"],
        "items_ref": items_ev["evidence_ref"],
    }


async def _run_payment_agent(
    ctx: _WorkflowContext, order_id: str
) -> dict[str, Any]:
    ctx.assign("payment-agent", "CHECK_PAYMENTS")
    pay_ev = await ctx.call_tool("payment-agent", "get_payments", order_id=order_id)
    assert pay_ev is not None
    pay_data = pay_ev["data"]
    payments = pay_data.get("payments", []) if pay_data.get("found", True) else []
    ctx.handoff("payment-agent", "PAYMENTS_CHECKED")
    return {"found": pay_data.get("found", True), "payments": payments, "ref": pay_ev["evidence_ref"]}


async def _run_refund_agent(
    ctx: _WorkflowContext, order_id: str
) -> dict[str, Any]:
    ctx.assign("refund-agent", "CHECK_REFUNDS")
    ref_ev = await ctx.call_tool("refund-agent", "get_refunds", order_id=order_id)
    assert ref_ev is not None
    ref_data = ref_ev["data"]
    refunds = ref_data.get("refunds", []) if ref_data.get("found", True) else []
    ctx.handoff("refund-agent", "REFUNDS_CHECKED")
    return {"found": ref_data.get("found", True), "refunds": refunds, "ref": ref_ev["evidence_ref"]}


async def _run_shipment_agent(
    ctx: _WorkflowContext, order_id: str
) -> dict[str, Any]:
    ctx.assign("shipment-agent", "CHECK_SHIPMENT")
    shp_ev = await ctx.call_tool("shipment-agent", "get_shipment", order_id=order_id)
    assert shp_ev is not None
    shp_data = shp_ev["data"]
    found = shp_data.get("found", True)
    ctx.handoff("shipment-agent", "SHIPMENT_FOUND" if found else "SHIPMENT_NOT_FOUND")
    return {"found": found, "shipment": shp_data, "ref": shp_ev["evidence_ref"]}


async def _run_policy_agent(
    ctx: _WorkflowContext, topic: str, decision_code: str
) -> dict[str, Any]:
    ctx.assign("policy-agent", f"LOOKUP_POLICY_{topic.upper()}")
    pol_ev = await ctx.call_tool("policy-agent", "get_policy", topic=topic)
    assert pol_ev is not None
    ctx.trace.emit(
        case_id=ctx.case_id,
        event_type="policy_decided",
        actor="policy-agent",
        decision_code=decision_code,
        evidence_refs=[pol_ev["evidence_ref"]],
    )
    ctx.handoff("policy-agent", f"POLICY_{topic.upper()}_APPLIED")
    return pol_ev["data"]


def _verify_and_finalize(
    ctx: _WorkflowContext, output: dict[str, Any]
) -> dict[str, Any]:
    """Verifier checks all invariants before finalizing; downgrades on failure."""
    reasons: list[str] = []
    valid_refs = set(ctx.evidence_refs)

    # 1. All cited evidence_refs must come from this case's gateway calls
    cited = [r for r in output.get("evidence_refs", []) if r in valid_refs]
    if len(cited) != len(output.get("evidence_refs", [])):
        reasons.append("INVALID_EVIDENCE_REF")
        output["evidence_refs"] = cited

    # 2. Refund lines sum must match recommended_refund_brl
    fin = output["financial_resolution"]
    lines_sum = _round_brl(sum(line["amount_brl"] for line in fin["refund_lines"]))
    rec_refund = _round_brl(fin["recommended_refund_brl"])
    if abs(lines_sum - rec_refund) > 0.01:
        reasons.append("REFUND_SUM_MISMATCH")
        fin["recommended_refund_brl"] = lines_sum
        rec_refund = lines_sum

    # 3. Status/money/action consistency
    assessment = output["assessment"]
    if assessment["primary_issue"] == "insufficient_evidence":
        if rec_refund > 0:
            reasons.append("INSUFFICIENT_EVIDENCE_WITH_REFUND")
            fin["recommended_refund_brl"] = 0.0
            fin["refund_lines"] = []
        if assessment["confidence"] > 0.4:
            assessment["confidence"] = 0.25
        assessment["case_status"] = "needs_investigation"
    elif assessment["case_status"] == "no_action" and rec_refund > 0:
        reasons.append("NO_ACTION_WITH_REFUND")
        assessment["case_status"] = "needs_investigation"
        assessment["confidence"] = min(assessment["confidence"], 0.4)
    elif assessment["case_status"] == "action_required" and not output["resolution_actions"]:
        reasons.append("ACTION_REQUIRED_WITHOUT_ACTIONS")
        output["resolution_actions"] = ["ESCALATE_TO_MANUAL_REVIEW"]

    # 4. Confidence bounds
    assessment["confidence"] = max(0.0, min(1.0, round(float(assessment["confidence"]), 2)))

    decision = "PASS" if not reasons else f"DOWNGRADED_{'_'.join(reasons)}"[:80]
    ctx.trace.emit(
        case_id=ctx.case_id,
        event_type="verification_completed",
        actor="verifier",
        decision_code=decision,
        evidence_refs=output["evidence_refs"][:20],
    )
    return output


def _build_output(
    *,
    case_id: str,
    primary_issue: str,
    case_status: str,
    confidence: float,
    affected_entities: dict[str, list[str]],
    cause_code: str,
    responsible_parties: list[dict[str, Any]],
    evidence_refs: list[str],
    data_conflicts: list[dict[str, Any]],
    recommended_refund_brl: float,
    refund_lines: list[dict[str, Any]],
    resolution_actions: list[str],
) -> dict[str, Any]:
    return {
        "schema_version": OUTPUT_SCHEMA_VERSION,
        "case_id": case_id,
        "assessment": {
            "primary_issue": primary_issue,
            "case_status": case_status,
            "confidence": confidence,
        },
        "affected_entities": affected_entities,
        "root_cause_analysis": {
            "ranked_causes": [{"cause_code": cause_code, "rank": 1}],
            "responsible_parties": responsible_parties,
        },
        "evidence_refs": list(dict.fromkeys(evidence_refs))[:30],
        "data_conflicts": data_conflicts,
        "financial_resolution": {
            "currency": "BRL",
            "recommended_refund_brl": _round_brl(recommended_refund_brl),
            "refund_lines": refund_lines,
        },
        "resolution_actions": resolution_actions,
    }


async def solve_case(
    case: dict[str, Any], gateway: ResilientGateway, trace: TraceWriter
) -> dict[str, Any]:
    """Multi-agent coordinator + specialist workflow for Day 24 L3A."""
    cid = case["case_id"]
    ctx = _WorkflowContext(cid, gateway, trace)
    ref_orders = case.get("referenced_order_ids") or []
    order_id = ref_orders[0] if ref_orders else None

    if not order_id:
        out = _build_output(
            case_id=cid,
            primary_issue="insufficient_evidence",
            case_status="needs_investigation",
            confidence=0.2,
            affected_entities={
                "order_ids": [], "item_ids": [], "seller_ids": [],
                "payment_references": [], "shipment_ids": [],
            },
            cause_code="MISSING_ORDER_ID",
            responsible_parties=[{"party_type": "unknown", "party_id": None}],
            evidence_refs=[],
            data_conflicts=[],
            recommended_refund_brl=0.0,
            refund_lines=[],
            resolution_actions=["ESCALATE_TO_MANUAL_REVIEW"],
        )
        return _verify_and_finalize(ctx, out)

    intent = _classify_intent(case.get("customer_message", ""))
    order_res = await _run_order_agent(ctx, order_id)

    if not order_res["found"]:
        out = _build_output(
            case_id=cid,
            primary_issue="insufficient_evidence",
            case_status="needs_investigation",
            confidence=0.25,
            affected_entities={
                "order_ids": [], "item_ids": [], "seller_ids": [],
                "payment_references": [], "shipment_ids": [],
            },
            cause_code="ORDER_NOT_FOUND",
            responsible_parties=[{"party_type": "unknown", "party_id": None}],
            evidence_refs=ctx.evidence_refs,
            data_conflicts=[],
            recommended_refund_brl=0.0,
            refund_lines=[],
            resolution_actions=["ESCALATE_TO_MANUAL_REVIEW"],
        )
        return _verify_and_finalize(ctx, out)

    order = order_res["order"]
    items = order_res["items"]
    order_status = (order.get("order_status") or "").lower()
    customer_id = order.get("customer_id") or case.get("customer_id")

    item_ids = [i["item_id"] for i in items if i.get("item_id")]
    seller_ids = list(dict.fromkeys(i["seller_id"] for i in items if i.get("seller_id")))
    items_total = _round_brl(sum(float(i.get("price", 0.0)) for i in items))
    freight_total = _round_brl(sum(float(i.get("freight_value", 0.0)) for i in items))
    order_total = _round_brl(items_total + freight_total)
    shipping_limits = [_parse_dt(i.get("shipping_limit_date")) for i in items]
    latest_shipping_limit = max((d for d in shipping_limits if d is not None), default=None)

    entities: dict[str, list[str]] = {
        "order_ids": [order_id],
        "item_ids": item_ids[:20],
        "seller_ids": seller_ids[:20],
        "payment_references": [],
        "shipment_ids": [],
    }
    data_conflicts: list[dict[str, Any]] = []

    # Always check refunds first if canceled/unavailable or refund intent
    refund_res = await _run_refund_agent(ctx, order_id)
    refunds = refund_res["refunds"]
    if refunds:
        failed_refunds = [r for r in refunds if (r.get("status") or "").lower() == "failed"]
        pending_refunds = [r for r in refunds if (r.get("status") or "").lower() == "pending"]
        if failed_refunds:
            await _run_policy_agent(ctx, "refund_sla", "REFUND_FAILED_REISSUE")
            total_failed = _round_brl(sum(float(r["amount"]) for r in failed_refunds))
            lines = [
                {
                    "reason_code": "REFUND_FAILED_REISSUE",
                    "amount_brl": _round_brl(r["amount"]),
                    "entity_id": r["refund_id"],
                }
                for r in failed_refunds
            ]
            entities["payment_references"] = list(
                dict.fromkeys(r["payment_reference"] for r in failed_refunds if r.get("payment_reference"))
            )
            out = _build_output(
                case_id=cid,
                primary_issue="refund_failed",
                case_status="action_required",
                confidence=0.95,
                affected_entities=entities,
                cause_code="PAYMENT_PROVIDER_REFUND_FAILED",
                responsible_parties=[{"party_type": "payment_provider", "party_id": None}],
                evidence_refs=ctx.evidence_refs,
                data_conflicts=data_conflicts,
                recommended_refund_brl=total_failed,
                refund_lines=lines,
                resolution_actions=["REISSUE_REFUND"],
            )
            return _verify_and_finalize(ctx, out)
        if pending_refunds:
            await _run_policy_agent(ctx, "refund_sla", "REFUND_PENDING_WITHIN_SLA")
            entities["payment_references"] = list(
                dict.fromkeys(r["payment_reference"] for r in pending_refunds if r.get("payment_reference"))
            )
            out = _build_output(
                case_id=cid,
                primary_issue="refund_pending",
                case_status="no_action",
                confidence=0.92,
                affected_entities=entities,
                cause_code="REFUND_IN_PROGRESS_WITHIN_SLA",
                responsible_parties=[{"party_type": "platform", "party_id": None}],
                evidence_refs=ctx.evidence_refs,
                data_conflicts=data_conflicts,
                recommended_refund_brl=0.0,
                refund_lines=[],
                resolution_actions=["INFORM_CUSTOMER_REFUND_SLA"],
            )
            return _verify_and_finalize(ctx, out)

    # Check payments
    pay_res = await _run_payment_agent(ctx, order_id)
    payments = pay_res["payments"]
    captured = [p for p in payments if (p.get("status") or "").lower() == "captured"]
    entities["payment_references"] = [
        p["payment_reference"] for p in payments if p.get("payment_reference")
    ][:20]
    captured_total = _round_brl(sum(float(p.get("payment_value", 0.0)) for p in captured))

    # 1. Canceled or unavailable order paid
    if order_status in {"canceled", "unavailable"}:
        await _run_policy_agent(ctx, "refund", f"{order_status.upper()}_ORDER_PAID")
        if captured_total > 0:
            issue = "canceled_order_paid" if order_status == "canceled" else "unavailable_order_paid"
            reason_code = "CANCELED_ORDER_REFUND" if order_status == "canceled" else "UNAVAILABLE_ORDER_REFUND"
            party = (
                {"party_type": "seller", "party_id": seller_ids[0] if seller_ids else None}
                if order_status == "unavailable" and seller_ids
                else {"party_type": "platform", "party_id": None}
            )
            out = _build_output(
                case_id=cid,
                primary_issue=issue,
                case_status="action_required",
                confidence=0.95,
                affected_entities=entities,
                cause_code=f"{order_status.upper()}_ORDER_STILL_CHARGED",
                responsible_parties=[party],
                evidence_refs=ctx.evidence_refs,
                data_conflicts=data_conflicts,
                recommended_refund_brl=captured_total,
                refund_lines=[{"reason_code": reason_code, "amount_brl": captured_total, "entity_id": order_id}],
                resolution_actions=["ISSUE_FULL_REFUND"],
            )
            return _verify_and_finalize(ctx, out)
        out = _build_output(
            case_id=cid,
            primary_issue="unsupported_claim",
            case_status="no_action",
            confidence=0.88,
            affected_entities=entities,
            cause_code="NO_CAPTURED_PAYMENT_FOUND",
            responsible_parties=[{"party_type": "customer", "party_id": customer_id}],
            evidence_refs=ctx.evidence_refs,
            data_conflicts=data_conflicts,
            recommended_refund_brl=0.0,
            refund_lines=[],
            resolution_actions=["CLOSE_NO_ACTION"],
        )
        return _verify_and_finalize(ctx, out)

    # 2. Payment anomalies: duplicate_charge, payment_mismatch, valid_split_payment
    seen_auth: dict[tuple[str | None, float], list[dict[str, Any]]] = {}
    for p in captured:
        key = (p.get("authorization_id"), _round_brl(p.get("payment_value", 0.0)))
        seen_auth.setdefault(key, []).append(p)

    dup_payments: list[dict[str, Any]] = []
    for group in seen_auth.values():
        if len(group) > 1:
            dup_payments.extend(group[1:])

    if dup_payments:
        await _run_policy_agent(ctx, "payments", "DUPLICATE_CAPTURE_DETECTED")
        dup_total = _round_brl(sum(float(p["payment_value"]) for p in dup_payments))
        lines = [
            {
                "reason_code": "DUPLICATE_CAPTURE_REFUND",
                "amount_brl": _round_brl(p["payment_value"]),
                "entity_id": p["payment_reference"],
            }
            for p in dup_payments
        ]
        out = _build_output(
            case_id=cid,
            primary_issue="duplicate_charge",
            case_status="action_required",
            confidence=0.95,
            affected_entities=entities,
            cause_code="DUPLICATE_PAYMENT_CAPTURE",
            responsible_parties=[{"party_type": "payment_provider", "party_id": None}],
            evidence_refs=ctx.evidence_refs,
            data_conflicts=data_conflicts,
            recommended_refund_brl=dup_total,
            refund_lines=lines,
            resolution_actions=["REFUND_DUPLICATE_CAPTURE"],
        )
        return _verify_and_finalize(ctx, out)

    if items and captured_total > order_total + 0.01:
        await _run_policy_agent(ctx, "payments", "PAYMENT_OVERCHARGE_DETECTED")
        overcharge = _round_brl(captured_total - order_total)
        out = _build_output(
            case_id=cid,
            primary_issue="payment_mismatch",
            case_status="action_required",
            confidence=0.93,
            affected_entities=entities,
            cause_code="CAPTURED_AMOUNT_EXCEEDS_ORDER_TOTAL",
            responsible_parties=[{"party_type": "payment_provider", "party_id": None}],
            evidence_refs=ctx.evidence_refs,
            data_conflicts=data_conflicts,
            recommended_refund_brl=overcharge,
            refund_lines=[{"reason_code": "PAYMENT_OVERCHARGE_REFUND", "amount_brl": overcharge, "entity_id": order_id}],
            resolution_actions=["REFUND_OVERCHARGE"],
        )
        return _verify_and_finalize(ctx, out)

    if len(captured) >= 2 and items and abs(captured_total - order_total) <= 0.01 and intent in {"duplicate_or_split", "payment_mismatch", "general"}:
        await _run_policy_agent(ctx, "payments", "VALID_SPLIT_PAYMENT")
        out = _build_output(
            case_id=cid,
            primary_issue="valid_split_payment",
            case_status="no_action",
            confidence=0.93,
            affected_entities=entities,
            cause_code="VALID_MULTI_CAPTURE_SPLIT_PAYMENT",
            responsible_parties=[{"party_type": "customer", "party_id": customer_id}],
            evidence_refs=ctx.evidence_refs,
            data_conflicts=data_conflicts,
            recommended_refund_brl=0.0,
            refund_lines=[],
            resolution_actions=["EXPLAIN_SPLIT_PAYMENT"],
        )
        return _verify_and_finalize(ctx, out)

    # 3. Shipment / Late delivery / Unsupported claim
    shp_res = await _run_shipment_agent(ctx, order_id)
    if shp_res["found"]:
        shp = shp_res["shipment"]
        if shp.get("shipment_id"):
            entities["shipment_ids"] = [shp["shipment_id"]]

        order_deliv_str = order.get("order_delivered_customer_date")
        shp_deliv_str = shp.get("delivered_at")
        if order_deliv_str and shp_deliv_str and _parse_dt(order_deliv_str) != _parse_dt(shp_deliv_str):
            await _run_policy_agent(ctx, "data_sources", "PREFER_SHIPMENT_DELIVERED_AT")
            data_conflicts.append(
                {
                    "field": "delivered_at",
                    "sources": ["order", "shipment"],
                    "selected_source": "shipment",
                    "resolution_code": "PREFER_CARRIER_TRACKING",
                }
            )

        auth_delivered_str = shp_deliv_str or order_deliv_str
        delivered_day = _parse_date(auth_delivered_str)
        estimated_day = _parse_date(
            shp.get("estimated_delivery_date") or order.get("order_estimated_delivery_date")
        )

        if delivered_day is not None and estimated_day is not None:
            await _run_policy_agent(ctx, "late_delivery", "EVALUATE_DELIVERY_SLA")
            if delivered_day > estimated_day:
                handed_at = _parse_dt(
                    shp.get("handed_to_carrier_at") or order.get("order_delivered_carrier_date")
                )
                shp_limit = _parse_dt(shp.get("shipping_limit_date"))
                effective_limit = latest_shipping_limit or shp_limit
                if handed_at is not None and effective_limit is not None and handed_at > effective_limit:
                    issue = "late_delivery_seller"
                    cause_code = "SELLER_HANDOVER_AFTER_SHIPPING_LIMIT"
                    party = {"party_type": "seller", "party_id": seller_ids[0] if seller_ids else None}
                else:
                    issue = "late_delivery_logistics"
                    cause_code = "CARRIER_DELIVERY_AFTER_ESTIMATED_DATE"
                    party = {"party_type": "logistics_provider", "party_id": shp.get("carrier_id")}

                out = _build_output(
                    case_id=cid,
                    primary_issue=issue,
                    case_status="action_required",
                    confidence=0.94,
                    affected_entities=entities,
                    cause_code=cause_code,
                    responsible_parties=[party],
                    evidence_refs=ctx.evidence_refs,
                    data_conflicts=data_conflicts,
                    recommended_refund_brl=freight_total,
                    refund_lines=[{"reason_code": "LATE_DELIVERY_FREIGHT_REFUND", "amount_brl": freight_total, "entity_id": order_id}],
                    resolution_actions=["REFUND_FREIGHT"],
                )
                return _verify_and_finalize(ctx, out)

            # Delivered on or before estimated date -> customer claim is unsupported
            out = _build_output(
                case_id=cid,
                primary_issue="unsupported_claim",
                case_status="no_action",
                confidence=0.92,
                affected_entities=entities,
                cause_code="DELIVERED_WITHIN_ESTIMATED_DATE",
                responsible_parties=[{"party_type": "customer", "party_id": customer_id}],
                evidence_refs=ctx.evidence_refs,
                data_conflicts=data_conflicts,
                recommended_refund_brl=0.0,
                refund_lines=[],
                resolution_actions=["CLOSE_NO_ACTION"],
            )
            return _verify_and_finalize(ctx, out)

    # Fallback when payment/shipment evidence does not establish a violation
    if intent in {"duplicate_or_split", "payment_mismatch"} and items and abs(captured_total - order_total) <= 0.01:
        await _run_policy_agent(ctx, "payments", "NO_PAYMENT_DISCREPANCY")
        out = _build_output(
            case_id=cid,
            primary_issue="unsupported_claim",
            case_status="no_action",
            confidence=0.88,
            affected_entities=entities,
            cause_code="PAYMENT_MATCHES_ORDER_TOTAL",
            responsible_parties=[{"party_type": "customer", "party_id": customer_id}],
            evidence_refs=ctx.evidence_refs,
            data_conflicts=data_conflicts,
            recommended_refund_brl=0.0,
            refund_lines=[],
            resolution_actions=["CLOSE_NO_ACTION"],
        )
        return _verify_and_finalize(ctx, out)

    out = _build_output(
        case_id=cid,
        primary_issue="insufficient_evidence",
        case_status="needs_investigation",
        confidence=0.3,
        affected_entities=entities,
        cause_code="INSUFFICIENT_EVIDENCE_FOR_CLAIM",
        responsible_parties=[{"party_type": "unknown", "party_id": None}],
        evidence_refs=ctx.evidence_refs,
        data_conflicts=data_conflicts,
        recommended_refund_brl=0.0,
        refund_lines=[],
        resolution_actions=["ESCALATE_TO_MANUAL_REVIEW"],
    )
    return _verify_and_finalize(ctx, out)
