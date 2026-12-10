# Bài tập nâng cao (Bonus) · Day 24 · Track 3

Cài đặt phụ thuộc bổ sung:

```sh
python -m pip install -e ".[dev,advanced]"
```

## 1. MCP Apps (`advanced/mcp_apps/`)

MCP server `case-review` chỉ đọc `outputs/` và `traces/`, cung cấp:
- `review_case(case_id)` gắn UI `ui://case-review/review.html` (hiển thị assessment, refund, timeline trace và liên kết `evidence_ref`).
- `flag_case(case_id, reason_code)` (`visibility=["app"]`), ghi idempotent vào `review/flags.jsonl`.
- `list_cases()`, `list_flagged()`.

Chạy server & test in-process:

```sh
PYTHONPATH=. python -m advanced.mcp_apps.server
PYTHONPATH=. pytest -q advanced/mcp_apps/test_mcp_apps.py
```

## 2. AG-UI (`advanced/ag_ui/`)

Web app 2 khung (Timeline điều tra stream SSE + Chat hỏi đáp từ output đã có) bọc `solve_case` qua `ObservingGateway` và `ObservingTrace` (ghi trace riêng vào `traces/agui-trace.jsonl`).

Chạy server & test:

```sh
# Terminal 1: bật day24 mock-server
day24 mock-server

# Terminal 2: bật AG-UI web app tại http://127.0.0.1:8010
PYTHONPATH=. python -m advanced.ag_ui.app

# Chạy test thứ tự sự kiện SSE, STATE_DELTA, chat nối tiếp và RUN_ERROR:
PYTHONPATH=. pytest -q advanced/ag_ui/test_ag_ui.py
```
