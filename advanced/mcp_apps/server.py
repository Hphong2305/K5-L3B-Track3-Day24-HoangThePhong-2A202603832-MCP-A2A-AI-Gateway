from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mcp.server.apps import Apps
from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult, TextContent

from student_agent.cases import CASE_ID_PATTERN

REASON_CODE_PATTERN = re.compile(r"^[A-Z][A-Z0-9_]{2,79}$")
UI_RESOURCE_URI = "ui://case-review/review.html"

REVIEW_HTML = """<!DOCTYPE html>
<html lang="vi">
<head>
<meta charset="utf-8" />
<title>Case Review · Day 24</title>
<style>
  body { font-family: system-ui, -apple-system, sans-serif; margin: 16px; color: #1f2937; background: #f9fafb; }
  h2, h3 { margin: 0 0 8px 0; }
  .card { background: #fff; border: 1px solid #e5e7eb; border-radius: 8px; padding: 12px; margin-bottom: 12px; }
  .badge { display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 12px; background: #e0f2fe; color: #0369a1; margin-right: 6px; }
  table { width: 100%; border-collapse: collapse; font-size: 13px; }
  th, td { text-align: left; padding: 6px 8px; border-bottom: 1px solid #e5e7eb; }
  .row { display: flex; gap: 8px; align-items: center; margin-top: 8px; }
  select, button { padding: 6px 10px; border-radius: 6px; border: 1px solid #d1d5db; font-size: 13px; }
  button { background: #1d4ed8; color: #fff; border: none; cursor: pointer; }
  button:disabled { opacity: 0.6; cursor: default; }
</style>
</head>
<body>
  <div class="card">
    <h2 id="case-title">Đang chờ dữ liệu case...</h2>
    <div id="summary"></div>
  </div>
  <div class="card">
    <h3>Evidence Refs</h3>
    <table><thead><tr><th>Ref</th><th>Consumed By</th></tr></thead><tbody id="evidence-body"></tbody></table>
  </div>
  <div class="card">
    <h3>Trace Timeline</h3>
    <table><thead><tr><th>Actor</th><th>Event</th><th>Decision</th><th>Time</th></tr></thead><tbody id="timeline-body"></tbody></table>
  </div>
  <div class="card">
    <h3>Đánh dấu cần xem lại</h3>
    <div class="row">
      <select id="reason-select">
        <option value="NEEDS_HUMAN_AUDIT">NEEDS_HUMAN_AUDIT</option>
        <option value="HIGH_REFUND_AMOUNT">HIGH_REFUND_AMOUNT</option>
        <option value="DATA_CONFLICT_CHECK">DATA_CONFLICT_CHECK</option>
      </select>
      <button id="flag-btn" type="button">Flag Case</button>
      <span id="flag-status"></span>
    </div>
  </div>
<script>
(function () {
  let nextId = 1;
  let currentCaseId = null;
  const pending = new Map();

  function send(method, params, isNotification) {
    const msg = isNotification
      ? { jsonrpc: "2.0", method: method, params: params || {} }
      : { jsonrpc: "2.0", id: nextId++, method: method, params: params || {} };
    window.parent.postMessage(msg, "*");
    if (!isNotification) {
      return new Promise(function (resolve, reject) {
        pending.set(msg.id, { resolve: resolve, reject: reject });
      });
    }
    return Promise.resolve();
  }

  function notifySize() {
    send("ui/notifications/size-changed", {
      width: document.documentElement.scrollWidth,
      height: document.documentElement.scrollHeight
    }, true);
  }

  function clearEl(el) {
    while (el.firstChild) el.removeChild(el.firstChild);
  }

  function addCell(tr, text) {
    const td = document.createElement("td");
    td.textContent = text == null ? "" : String(text);
    tr.appendChild(td);
  }

  function renderCase(sc) {
    if (!sc) return;
    currentCaseId = sc.case_id || null;
    document.getElementById("case-title").textContent = "Case " + (sc.case_id || "");

    const summary = document.getElementById("summary");
    clearEl(summary);
    const a = sc.assessment || {};
    const f = sc.financial_resolution || {};
    const items = [
      "Issue: " + (a.primary_issue || ""),
      "Status: " + (a.case_status || ""),
      "Confidence: " + (a.confidence != null ? a.confidence : ""),
      "Refund: " + (f.recommended_refund_brl != null ? f.recommended_refund_brl : 0) + " BRL"
    ];
    items.forEach(function (label) {
      const span = document.createElement("span");
      span.className = "badge";
      span.textContent = label;
      summary.appendChild(span);
    });

    const evBody = document.getElementById("evidence-body");
    clearEl(evBody);
    (sc.evidence_refs || []).forEach(function (ev) {
      const tr = document.createElement("tr");
      addCell(tr, ev.ref);
      addCell(tr, ev.consumed_by);
      evBody.appendChild(tr);
    });

    const tlBody = document.getElementById("timeline-body");
    clearEl(tlBody);
    (sc.timeline || []).forEach(function (evt) {
      const tr = document.createElement("tr");
      addCell(tr, evt.actor);
      addCell(tr, evt.event_type);
      addCell(tr, evt.decision_code || "");
      addCell(tr, evt.occurred_at || "");
      tlBody.appendChild(tr);
    });
    notifySize();
  }

  window.addEventListener("message", function (event) {
    if (event.source !== window.parent) return;
    const msg = event.data;
    if (!msg || msg.jsonrpc !== "2.0") return;
    if (msg.id != null && pending.has(msg.id)) {
      const p = pending.get(msg.id);
      pending.delete(msg.id);
      if (msg.error) p.reject(msg.error);
      else p.resolve(msg.result);
      return;
    }
    if (msg.method === "ui/notifications/tool-input") {
      const args = (msg.params && msg.params.arguments) || {};
      if (args.case_id) currentCaseId = args.case_id;
    } else if (msg.method === "ui/notifications/tool-result") {
      const result = msg.params || {};
      if (result.structuredContent) renderCase(result.structuredContent);
    }
  });

  document.getElementById("flag-btn").addEventListener("click", async function () {
    if (!currentCaseId) return;
    const reason = document.getElementById("reason-select").value;
    const statusEl = document.getElementById("flag-status");
    statusEl.textContent = "Đang gửi...";
    try {
      await send("tools/call", {
        name: "flag_case",
        arguments: { case_id: currentCaseId, reason_code: reason }
      }, false);
      statusEl.textContent = "Đã đánh dấu: " + reason;
    } catch (err) {
      statusEl.textContent = "Lỗi: " + (err && err.message ? err.message : String(err));
    }
    notifySize();
  });

  send("ui/initialize", {
    protocolVersion: "2026-01-26",
    appCapabilities: {}
  }, false).then(function () {
    return send("ui/notifications/initialized", {}, true);
  }).then(notifySize).catch(function () {});
})();
</script>
</body>
</html>
"""


def _validate_case_id(case_id: str) -> str:
    if not CASE_ID_PATTERN.fullmatch(case_id):
        raise ValueError(f"Invalid case_id: {case_id!r}")
    return case_id


def _load_trace_events(traces_dir: Path, case_id: str) -> list[dict[str, Any]]:
    trace_file = traces_dir / "trace.jsonl"
    if not trace_file.is_file():
        return []
    events: list[dict[str, Any]] = []
    for line in trace_file.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        evt = json.loads(line)
        if evt.get("case_id") == case_id:
            events.append(evt)
    return events


def create_case_review_server(root: Path | None = None) -> MCPServer:
    """Create the read-only MCP Apps `case-review` server."""
    base = (root or Path.cwd()).resolve()
    outputs_dir = base / "outputs"
    traces_dir = base / "traces"
    flags_path = base / "review" / "flags.jsonl"

    apps = Apps()
    apps.add_html_resource(
        UI_RESOURCE_URI,
        REVIEW_HTML,
        name="case_review_ui",
        title="Case Review UI",
        description="Interactive case investigation review panel",
    )

    @apps.tool(
        resource_uri=UI_RESOURCE_URI,
        name="review_case",
        description="Review an investigated case output, trace timeline, and evidence linkage.",
    )
    def review_case(case_id: str) -> CallToolResult:
        _validate_case_id(case_id)
        out_path = outputs_dir / f"{case_id}.json"
        if not out_path.is_file():
            raise FileNotFoundError(f"Output not found for case {case_id}")
        output = json.loads(out_path.read_text(encoding="utf-8"))
        events = _load_trace_events(traces_dir, case_id)

        consumed_by: dict[str, list[str]] = {}
        for evt in events:
            if evt.get("event_type") == "tool_result_consumed":
                actor = evt.get("actor", "unknown")
                for ref in evt.get("evidence_refs", []):
                    consumed_by.setdefault(ref, [])
                    if actor not in consumed_by[ref]:
                        consumed_by[ref].append(actor)

        evidence_summary = [
            {
                "ref": ref,
                "consumed_by": ", ".join(consumed_by[ref]) if ref in consumed_by else "không liên kết",
            }
            for ref in output.get("evidence_refs", [])
        ]
        timeline = [
            {
                "actor": evt.get("actor"),
                "event_type": evt.get("event_type"),
                "decision_code": evt.get("decision_code"),
                "occurred_at": evt.get("occurred_at"),
            }
            for evt in events
        ]
        assessment = output.get("assessment", {})
        fin = output.get("financial_resolution", {})
        structured = {
            "case_id": case_id,
            "assessment": assessment,
            "financial_resolution": fin,
            "responsible_parties": output.get("root_cause_analysis", {}).get("responsible_parties", []),
            "data_conflicts": output.get("data_conflicts", []),
            "timeline": timeline,
            "evidence_refs": evidence_summary,
        }
        summary_text = (
            f"Case {case_id}: {assessment.get('primary_issue')} "
            f"({assessment.get('case_status')}, confidence={assessment.get('confidence')}), "
            f"refund={fin.get('recommended_refund_brl', 0)} BRL, "
            f"{len(evidence_summary)} evidence refs, {len(timeline)} trace events."
        )
        return CallToolResult(
            content=[TextContent(type="text", text=summary_text)],
            structuredContent=structured,
        )

    @apps.tool(
        resource_uri=UI_RESOURCE_URI,
        visibility=["app"],
        name="flag_case",
        description="Idempotently flag a case for manual follow-up (UI-only).",
    )
    def flag_case(case_id: str, reason_code: str) -> dict[str, Any]:
        _validate_case_id(case_id)
        if not REASON_CODE_PATTERN.fullmatch(reason_code):
            raise ValueError(f"Invalid reason_code: {reason_code!r}")
        flags_path.parent.mkdir(parents=True, exist_ok=True)
        existing: list[dict[str, Any]] = []
        if flags_path.is_file():
            for line in flags_path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    existing.append(json.loads(line))
        for item in existing:
            if item.get("case_id") == case_id and item.get("reason_code") == reason_code:
                return {"flagged": True, "duplicate": True, "record": item}
        record = {
            "case_id": case_id,
            "reason_code": reason_code,
            "flagged_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        }
        with flags_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        return {"flagged": True, "duplicate": False, "record": record}

    server = MCPServer("case-review", extensions=[apps])

    @server.tool(name="list_cases", description="List investigated case IDs in outputs/.")
    def list_cases() -> list[str]:
        if not outputs_dir.is_dir():
            return []
        return sorted(p.stem for p in outputs_dir.glob("*.json") if CASE_ID_PATTERN.fullmatch(p.stem))

    @server.tool(name="list_flagged", description="List flagged cases from review/flags.jsonl.")
    def list_flagged() -> list[dict[str, Any]]:
        if not flags_path.is_file():
            return []
        return [
            json.loads(line)
            for line in flags_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    return server


if __name__ == "__main__":
    create_case_review_server().run()
