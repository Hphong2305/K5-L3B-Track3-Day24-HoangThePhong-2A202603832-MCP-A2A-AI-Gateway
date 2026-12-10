from __future__ import annotations

import asyncio
import json
import re
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from ag_ui.core import (
    RunAgentInput,
    RunErrorEvent,
    RunFinishedEvent,
    RunStartedEvent,
    StateDeltaEvent,
    StateSnapshotEvent,
    StepFinishedEvent,
    StepStartedEvent,
    TextMessageContentEvent,
    TextMessageEndEvent,
    TextMessageStartEvent,
    ToolCallArgsEvent,
    ToolCallEndEvent,
    ToolCallResultEvent,
    ToolCallStartEvent,
)
from ag_ui.encoder import EventEncoder
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, StreamingResponse
from starlette.routing import Route

from student_agent.cases import CASE_ID_PATTERN
from student_agent.config import Settings
from student_agent.contracts import Contracts
from student_agent.mcp_gateway import connect_gateway
from student_agent.resilience import ResilientGateway
from student_agent.trace import TraceWriter
from student_agent.workflow import solve_case

CASE_MENTION_RE = re.compile(r"\b(L3A_[A-Z0-9_]+)\b")

AG_UI_HTML = """<!DOCTYPE html>
<html lang="vi">
<head>
<meta charset="utf-8" />
<title>AG-UI · Day 24 Multi-Agent Timeline & Chat</title>
<style>
  body { font-family: system-ui, -apple-system, sans-serif; margin: 0; background: #f3f4f6; color: #111827; }
  header { background: #1e3a8a; color: #fff; padding: 12px 20px; display: flex; gap: 12px; align-items: center; }
  header input, header button { padding: 6px 10px; border-radius: 6px; border: none; font-size: 14px; }
  header button { background: #2563eb; color: #fff; cursor: pointer; }
  .grid { display: grid; grid-template-columns: 1fr 1fr; gap: 16px; padding: 16px; height: calc(100vh - 60px); box-sizing: border-box; }
  .pane { background: #fff; border-radius: 8px; border: 1px solid #e5e7eb; display: flex; flex-direction: column; overflow: hidden; }
  .pane h3 { margin: 0; padding: 12px 16px; border-bottom: 1px solid #e5e7eb; background: #f9fafb; font-size: 15px; }
  .pane-body { padding: 12px 16px; overflow-y: auto; flex: 1; font-size: 13px; }
  .item { padding: 8px 10px; border-left: 3px solid #2563eb; background: #f8fafc; margin-bottom: 8px; border-radius: 4px; }
  .tool { border-left-color: #059669; }
  .msg { padding: 8px 10px; border-radius: 6px; margin-bottom: 8px; }
  .user { background: #dbeafe; align-self: flex-end; }
  .assistant { background: #f3f4f6; }
  .chat-form { display: flex; gap: 8px; padding: 12px; border-top: 1px solid #e5e7eb; }
  .chat-form input { flex: 1; padding: 8px; border: 1px solid #d1d5db; border-radius: 6px; }
  .chat-form button { padding: 8px 14px; background: #1d4ed8; color: #fff; border: none; border-radius: 6px; cursor: pointer; }
</style>
</head>
<body>
  <header>
    <strong>Day 24 · AG-UI</strong>
    <input id="case-input" value="L3A_MOCK_001" placeholder="Nhập case_id..." />
    <button id="run-btn" type="button">Điều tra Case</button>
    <span id="status-badge">Sẵn sàng</span>
  </header>
  <div class="grid">
    <div class="pane">
      <h3>Timeline điều tra (SSE + STATE_DELTA)</h3>
      <div id="timeline" class="pane-body"></div>
    </div>
    <div class="pane">
      <h3>Chat hỏi đáp từ Output</h3>
      <div id="chat-log" class="pane-body" style="display:flex;flex-direction:column;"></div>
      <form id="chat-form" class="chat-form">
        <input id="chat-input" placeholder="Hỏi tiếp: hoàn bao nhiêu? ai chịu trách nhiệm? bằng chứng nào?" />
        <button type="submit">Gửi</button>
      </form>
    </div>
  </div>
<script>
(function () {
  let threadId = "thread_" + Math.random().toString(36).slice(2, 10);
  let appState = { status: "idle", timeline: [], output: null };
  const timelineEl = document.getElementById("timeline");
  const chatEl = document.getElementById("chat-log");
  const statusEl = document.getElementById("status-badge");

  function applyPatch(patch) {
    for (const op of patch) {
      if (op.op === "add" && op.path === "/timeline/-") {
        appState.timeline.push(op.value);
      } else if (op.op === "replace" && op.path === "/output") {
        appState.output = op.value;
      } else if (op.op === "replace" && op.path === "/status") {
        appState.status = op.value;
      }
    }
  }

  function appendTimeline(text, cls) {
    const div = document.createElement("div");
    div.className = "item " + (cls || "");
    div.textContent = text;
    timelineEl.appendChild(div);
    timelineEl.scrollTop = timelineEl.scrollHeight;
  }

  function appendChat(role, text) {
    const div = document.createElement("div");
    div.className = "msg " + role;
    div.textContent = text;
    chatEl.appendChild(div);
    chatEl.scrollTop = chatEl.scrollHeight;
    return div;
  }

  async function streamRun(payload) {
    const resp = await fetch("/agent", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload)
    });
    const reader = resp.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    let currentMsgEl = null;

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const parts = buffer.split("\\n\\n");
      buffer = parts.pop() || "";
      for (const chunk of parts) {
        const line = chunk.split("\\n").find(l => l.startsWith("data: "));
        if (!line) continue;
        const evt = JSON.parse(line.slice(6));
        if (evt.type === "RUN_STARTED") statusEl.textContent = "Đang chạy...";
        else if (evt.type === "STATE_SNAPSHOT") appState = evt.snapshot;
        else if (evt.type === "STATE_DELTA") {
          applyPatch(evt.delta);
          for (const op of evt.delta) {
            if (op.op === "add" && op.path === "/timeline/-") {
              const t = op.value;
              appendTimeline("[" + t.actor + "] " + t.event_type + (t.decision_code ? " · " + t.decision_code : ""));
            }
          }
        } else if (evt.type === "TOOL_CALL_START") {
          appendTimeline("MCP CALL: " + evt.toolCallName, "tool");
        } else if (evt.type === "TEXT_MESSAGE_START") {
          currentMsgEl = appendChat("assistant", "");
        } else if (evt.type === "TEXT_MESSAGE_CONTENT" && currentMsgEl) {
          currentMsgEl.textContent += evt.delta;
        } else if (evt.type === "RUN_FINISHED") {
          statusEl.textContent = "Hoàn tất";
        } else if (evt.type === "RUN_ERROR") {
          statusEl.textContent = "Lỗi: " + evt.message;
        }
      }
    }
  }

  document.getElementById("run-btn").addEventListener("click", function () {
    const cid = document.getElementById("case-input").value.trim();
    timelineEl.textContent = "";
    threadId = "thread_" + Math.random().toString(36).slice(2, 10);
    streamRun({
      threadId: threadId,
      runId: "run_" + Date.now(),
      state: { case_id: cid },
      messages: [{ id: "m1", role: "user", content: "Investigate " + cid }],
      tools: [],
      context: [],
      forwardedProps: {}
    });
  });

  document.getElementById("chat-form").addEventListener("submit", function (e) {
    e.preventDefault();
    const input = document.getElementById("chat-input");
    const q = input.value.trim();
    if (!q) return;
    input.value = "";
    appendChat("user", q);
    streamRun({
      threadId: threadId,
      runId: "run_" + Date.now(),
      state: appState,
      messages: [{ id: "m_" + Date.now(), role: "user", content: q }],
      tools: [],
      context: [],
      forwardedProps: {}
    });
  });
})();
</script>
</body>
</html>
"""


class ObservingGateway:
    """Wraps ResilientGateway to emit AG-UI TOOL_CALL_* events without exposing full data."""

    def __init__(self, inner: ResilientGateway, queue: asyncio.Queue[Any]) -> None:
        self._inner = inner
        self._queue = queue

    async def _emit_call(self, fn: Callable[..., Awaitable[Any]], tool_name: str, *, case_id: str, **args: Any) -> Any:
        call_id = f"tc_{uuid.uuid4().hex[:12]}"
        self._queue.put_nowait(ToolCallStartEvent(tool_call_id=call_id, tool_call_name=tool_name))
        self._queue.put_nowait(ToolCallArgsEvent(tool_call_id=call_id, delta=json.dumps({"case_id": case_id, **args})))
        res = await fn(tool_name, case_id=case_id, **args)
        self._queue.put_nowait(ToolCallEndEvent(tool_call_id=call_id))
        ev = res.evidence if hasattr(res, "evidence") else res
        summary = (
            {"evidence_ref": ev["evidence_ref"], "domain": ev.get("domain"), "found": ev.get("data", {}).get("found", True)}
            if ev
            else {"ok": False}
        )
        self._queue.put_nowait(
            ToolCallResultEvent(
                message_id=f"msg_{call_id}",
                tool_call_id=call_id,
                content=json.dumps(summary),
            )
        )
        return res

    async def call(self, tool_name: str, *, case_id: str, **args: Any) -> dict[str, Any]:
        return await self._emit_call(self._inner.call, tool_name, case_id=case_id, **args)

    async def try_call(self, tool_name: str, *, case_id: str, **args: Any) -> Any:
        return await self._emit_call(self._inner.try_call, tool_name, case_id=case_id, **args)


class ObservingTrace:
    """Wraps TraceWriter to emit AG-UI STEP_* and STATE_DELTA events."""

    def __init__(self, inner: TraceWriter, queue: asyncio.Queue[Any]) -> None:
        self._inner = inner
        self._queue = queue

    def emit(self, **kwargs: Any) -> dict[str, Any]:
        event = self._inner.emit(**kwargs)
        et = event["event_type"]
        if et == "task_assigned" and event.get("target"):
            self._queue.put_nowait(StepStartedEvent(step_name=event["target"]))
        elif et == "handoff":
            self._queue.put_nowait(StepFinishedEvent(step_name=event["actor"]))
        self._queue.put_nowait(
            StateDeltaEvent(
                delta=[
                    {
                        "op": "add",
                        "path": "/timeline/-",
                        "value": {
                            "event_type": et,
                            "actor": event["actor"],
                            "target": event.get("target"),
                            "decision_code": event.get("decision_code"),
                            "occurred_at": event["occurred_at"],
                        },
                    }
                ]
            )
        )
        return event


def answer_followup_from_output(question: str, output: dict[str, Any] | None) -> str:
    if not output:
        return "Chưa có kết quả điều tra nào trong phiên này. Hãy chạy điều tra một case trước."
    q = question.lower()
    cid = output["case_id"]
    assessment = output["assessment"]
    fin = output["financial_resolution"]
    parties = output["root_cause_analysis"]["responsible_parties"]
    refs = output["evidence_refs"]

    if any(k in q for k in ("hoàn", "bao nhiêu", "tiền", "refund", "brl")):
        lines = ", ".join(
            f"{l['reason_code']}: {l['amount_brl']} BRL ({l['entity_id']})"
            for l in fin["refund_lines"]
        ) or "không có dòng hoàn tiền"
        return f"Case {cid}: đề xuất hoàn {fin['recommended_refund_brl']} BRL ({lines})."
    if any(k in q for k in ("ai", "chịu trách nhiệm", "bên nào", "responsible", "party")):
        p_text = ", ".join(f"{p['party_type']} ({p.get('party_id') or 'N/A'})" for p in parties)
        return f"Case {cid}: bên chịu trách nhiệm là {p_text}."
    if any(k in q for k in ("bằng chứng", "evidence", "ref")):
        return f"Case {cid} trích dẫn {len(refs)} evidence_ref: {', '.join(refs)}."
    return (
        f"Case {cid}: vấn đề chính là {assessment['primary_issue']} "
        f"(trạng thái: {assessment['case_status']}, confidence: {assessment['confidence']}), "
        f"hoàn {fin['recommended_refund_brl']} BRL."
    )


SolverFn = Callable[[dict[str, Any], Any, Any], Awaitable[dict[str, Any]]]


def create_ag_ui_app(
    root: Path | None = None,
    *,
    gateway_factory: Callable[[], Any] | None = None,
    solver: SolverFn = solve_case,
) -> Starlette:
    base = (root or Path.cwd()).resolve()
    threads: dict[str, dict[str, Any]] = {}
    encoder = EventEncoder()

    async def index(_request: Request) -> HTMLResponse:
        return HTMLResponse(AG_UI_HTML)

    async def agent_endpoint(request: Request) -> StreamingResponse:
        body = await request.json()
        run_input = RunAgentInput.model_validate(body)
        thread_id = run_input.thread_id
        run_id = run_input.run_id
        state = run_input.state if isinstance(run_input.state, dict) else {}
        last_text = ""
        if run_input.messages:
            last_msg = run_input.messages[-1]
            if isinstance(last_msg.content, str):
                last_text = last_msg.content

        case_id = state.get("case_id")
        if not case_id and last_text:
            m = CASE_MENTION_RE.search(last_text)
            if m:
                case_id = m.group(1)

        async def event_stream():
            yield encoder.encode(RunStartedEvent(thread_id=thread_id, run_id=run_id))

            # Follow-up question on an already-investigated thread
            if thread_id in threads and not (
                case_id and ("investigate" in last_text.lower() or state.get("force_run"))
            ):
                answer = answer_followup_from_output(last_text, threads[thread_id])
                msg_id = f"msg_{uuid.uuid4().hex[:10]}"
                yield encoder.encode(TextMessageStartEvent(message_id=msg_id, role="assistant"))
                yield encoder.encode(TextMessageContentEvent(message_id=msg_id, delta=answer))
                yield encoder.encode(TextMessageEndEvent(message_id=msg_id))
                yield encoder.encode(RunFinishedEvent(thread_id=thread_id, run_id=run_id))
                return

            if not case_id or not CASE_ID_PATTERN.fullmatch(str(case_id)):
                yield encoder.encode(RunErrorEvent(message=f"Invalid or missing case_id: {case_id!r}"))
                return

            case_path = base / "inputs" / f"{case_id}.json"
            if not case_path.is_file():
                yield encoder.encode(RunErrorEvent(message=f"Case input not found: {case_id}"))
                return

            case = json.loads(case_path.read_text(encoding="utf-8"))
            yield encoder.encode(
                StateSnapshotEvent(snapshot={"status": "running", "case_id": case_id, "timeline": [], "output": None})
            )

            queue: asyncio.Queue[Any] = asyncio.Queue()
            contracts = Contracts(base / "contracts" / "schemas")
            trace_writer = TraceWriter(base / "traces" / "agui-trace.jsonl", contracts)
            obs_trace = ObservingTrace(trace_writer, queue)

            async def run_investigation() -> dict[str, Any]:
                if gateway_factory is not None:
                    async with gateway_factory() as raw_gw:
                        gw = ResilientGateway(raw_gw)
                        return await solver(case, ObservingGateway(gw, queue), obs_trace)
                settings = Settings.load(base)
                async with connect_gateway(settings.mcp_endpoint, settings.team_api_key, contracts) as raw_gw:
                    gw = ResilientGateway(raw_gw)
                    return await solver(case, ObservingGateway(gw, queue), obs_trace)

            task = asyncio.create_task(run_investigation())
            while not task.done() or not queue.empty():
                try:
                    evt = await asyncio.wait_for(queue.get(), timeout=0.05)
                    yield encoder.encode(evt)
                except TimeoutError:
                    continue

            exc = task.exception()
            if exc is not None:
                yield encoder.encode(RunErrorEvent(message=f"{type(exc).__name__}: {exc}"))
                return

            output = task.result()
            threads[thread_id] = output
            yield encoder.encode(
                StateDeltaEvent(
                    delta=[
                        {"op": "replace", "path": "/output", "value": output},
                        {"op": "replace", "path": "/status", "value": "done"},
                    ]
                )
            )
            msg_id = f"msg_{uuid.uuid4().hex[:10]}"
            summary = answer_followup_from_output("summary", output)
            yield encoder.encode(TextMessageStartEvent(message_id=msg_id, role="assistant"))
            yield encoder.encode(TextMessageContentEvent(message_id=msg_id, delta=summary))
            yield encoder.encode(TextMessageEndEvent(message_id=msg_id))
            yield encoder.encode(RunFinishedEvent(thread_id=thread_id, run_id=run_id))

        return StreamingResponse(event_stream(), media_type=encoder.get_content_type())

    return Starlette(
        routes=[
            Route("/", index, methods=["GET"]),
            Route("/agent", agent_endpoint, methods=["POST"]),
        ]
    )


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(create_ag_ui_app(), host="127.0.0.1", port=8010)
