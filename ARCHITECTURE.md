# Architecture Record · Day 24 · Track 3

Tài liệu mô tả thiết kế hệ thống multi-agent điều tra khiếu nại thương mại điện tử cho bài Day 24 (`solve_case` trong `src/student_agent/workflow.py`).

## 1. System overview

Luồng xử lý một case từ `inputs/<case_id>.json` qua CLI `day24 run`:

```text
inputs/<case_id>.json
   │ (case_received)
   ▼
Coordinator (solve_case)
   ├── task_assigned ──► order-agent     ──► ResilientGateway ──► get_order, get_order_items
   ├── task_assigned ──► refund-agent    ──► ResilientGateway ──► get_refunds
   ├── task_assigned ──► payment-agent   ──► ResilientGateway ──► get_payments
   ├── task_assigned ──► shipment-agent  ──► ResilientGateway ──► get_shipment
   └── task_assigned ──► policy-agent    ──► ResilientGateway ──► get_policy(topic)
   │
   │ handoff + evidence_refs
   ▼
Verifier (_verify_and_finalize)
   │ verification_completed
   ▼
outputs/<case_id>.json + traces/trace.jsonl
```

Mọi lời gọi dữ liệu đều đi qua `ResilientGateway` tới MCP Evidence Gateway (`day24 mock-server`). Không có agent nào đọc trực tiếp `mock-data/world.json` hay `mock-data/audit.jsonl`.

## 2. Agent ownership

| Actor | Input | Trách nhiệm | Output/handoff | Quyền gọi tool |
| --- | --- | --- | --- | --- |
| `coordinator` | `case` (`case_id`, `referenced_order_ids`, `customer_message`) | Phân loại sơ bộ intent từ lời khiếu nại (`_classify_intent`), điều phối specialist agents, tổng hợp kết luận và `data_conflicts` | `task_assigned` tới từng specialist, ghép `output` gửi `verifier` | Không gọi tool |
| `order-agent` | `case_id`, `order_id` | Tra cứu đơn hàng và danh sách item; phát hiện đơn không tồn tại (`found=false`) | `ORDER_NOT_FOUND` hoặc `ORDER_FOUND` kèm `order`, `items`, tổng tiền hàng + ship, `shipping_limit_date` | `get_order`, `get_order_items` |
| `refund-agent` | `case_id`, `order_id` | Kiểm tra trạng thái hoàn tiền hiện có (`failed`, `pending`) | `REFUNDS_CHECKED` kèm danh sách `refunds` | `get_refunds` |
| `payment-agent` | `case_id`, `order_id` | Kiểm tra các lần capture, phát hiện `duplicate_charge`, `payment_mismatch`, `valid_split_payment` | `PAYMENTS_CHECKED` kèm `payments` | `get_payments` |
| `shipment-agent` | `case_id`, `order_id` | Kiểm tra lịch sử giao vận, so sánh `delivered_at` với `order_delivered_customer_date` | `SHIPMENT_FOUND` hoặc `SHIPMENT_NOT_FOUND` | `get_shipment` |
| `policy-agent` | `case_id`, `topic` | Tra cứu luật nghiệp vụ (`refund`, `refund_sla`, `payments`, `late_delivery`, `data_sources`) | `policy_decided` + `POLICY_<TOPIC>_APPLIED` | `get_policy` |
| `verifier` | `output` nháp + tập `evidence_refs` của case | Kiểm tra bất biến tài chính, phạm vi evidence, tính nhất quán trạng thái/confidence | `verification_completed` (`PASS` hoặc `DOWNGRADED_*`) | Không gọi tool |

## 3. Giao tiếp giữa các agent

- **Correlation theo `case_id`**: Mỗi lời gọi `solve_case` tạo một `_WorkflowContext(case_id, gateway, trace)` riêng biệt, giữ danh sách `evidence_refs` cục bộ của đúng case đó.
- **Message envelope & Trace**:
  - Coordinator giao việc bằng `ctx.assign(target, decision_code)` → ghi event `task_assigned`.
  - Specialist dùng evidence bằng `ctx.call_tool(actor, tool_name, ...)` → ghi event `tool_result_consumed` với `evidence_refs=[ref]`.
  - Specialist trả kết quả về Coordinator bằng `ctx.handoff(actor, decision_code)` → ghi event `handoff`.
  - Policy agent ghi thêm `policy_decided` khi áp dụng chính sách.
  - Verifier ghi `verification_completed` trước khi trả `output` cho CLI ghi `case_finalized`.
- **Chống vòng lặp & timeout**: Luồng điều phối là DAG tuần tự (`order` → `refund` → `payment` → `shipment` → `policy` → `verifier`), mỗi agent chạy tối đa một lần cho mỗi case nên không thể lặp vô hạn. Timeout và retry được xử lý tại `ResilientGateway` (`call_timeout=60s`, tối đa 3 lần thử).
- **Bảo mật trace**: Không ghi `customer_message`, prompt hay chain-of-thought vào trace; chỉ ghi `event_type`, `actor`, `target`, `decision_code`, `tool_name` và `evidence_refs`.

## 4. Evidence lifecycle

1. **Thu nhận & kiểm contract**: `connect_gateway` và `ResilientGateway` kiểm tra mỗi response từ MCP server theo schema `mcp-evidence-response-v1.schema.json`.
2. **Lưu & phạm vi case**: `_WorkflowContext.evidence_refs` chỉ tích luỹ `evidence_ref` nhận được trong phiên xử lý `case_id` hiện tại (cũng như `idempotency_key` gắn chặt với `case_id`), đảm bảo không tái sử dụng evidence giữa các case.
3. **Ghi dấu tiêu thụ**: Ngay khi nhận được evidence, `call_tool` ghi `tool_result_consumed` kèm `actor`, `tool_name`, `evidence_refs=[ref]`.
4. **Liên kết vào output**: Toàn bộ ref đã dùng (bao gồm cả ref có `data.found=false` làm bằng chứng vắng mặt) được đưa vào `output["evidence_refs"]` (khử trùng lặp, tối đa 30 ref) và đối chiếu lại ở bước `verifier`.

## 5. Failure policy

| Failure | Retry? | Fallback | Trace event/code |
| --- | --- | --- | --- |
| MCP timeout / 5xx / 429 | Có: `RetryPolicy(max_attempts=3)`, exponential backoff + jitter, `call_timeout` 60s (`resilience.py`) | Hết lần thử thì `GatewayError(transient)`, CLI chuyển case sang `insufficient_evidence` (`fallback.py`) | `verification_completed`, `FALLBACK_TOOL_TRANSIENT` |
| Not found (`data.found=false` hoặc 404) | Không: cache âm theo idempotency key | Trích dẫn chính `evidence_ref` có `found=false` để kết luận `insufficient_evidence` (không đoán dữ liệu) | `tool_result_consumed`, `ORDER_NOT_FOUND`, `verification_completed` |
| Response sai evidence contract | Không | CLI fallback `insufficient_evidence`, không dùng dữ liệu lỗi | `FALLBACK_TOOL_INVALID_RESPONSE` |
| LLM lỗi / timeout / JSON hỏng | Failover qua provider kế tiếp, circuit breaker (`llm_gateway.py`) | Rule-based intent classification (`_classify_intent`) làm mặc định, không phụ thuộc LLM | Không trace prompt |
| Source conflict (`order` vs `shipment`) | Không | Gọi `get_policy(topic="data_sources")`, chọn `shipment` làm nguồn chuẩn cho `delivered_at` và ghi vào `data_conflicts` | `policy_decided` (`PREFER_SHIPMENT_DELIVERED_AT`) |
| Invalid specialist result / invariant fail | Không | `_verify_and_finalize` hạ cấp `case_status` thành `needs_investigation`, chỉnh tổng tiền/confidence về mức an toàn | `verification_completed` (`DOWNGRADED_*`) |

Kiểm thử offline: `day24 simulate` và `pytest -q` (65 passed).

## 6. Verification invariants

Trước khi finalize output, `_verify_and_finalize` kiểm tra 5 bất biến:
1. **Evidence ownership**: Mọi `evidence_ref` trong `output["evidence_refs"]` phải nằm trong `ctx.evidence_refs` của chính `case_id` hiện tại; loại bỏ ref lạ nếu có.
2. **Money totals**: `sum(line["amount_brl"] for line in refund_lines)` (làm tròn 2 chữ số) phải khớp `recommended_refund_brl` (sai số ≤ 0.01).
3. **Insufficient evidence guard**: Nếu `primary_issue == "insufficient_evidence"`, bắt buộc `recommended_refund_brl == 0.0`, `refund_lines == []`, `confidence <= 0.4` và `case_status == "needs_investigation"`.
4. **Status / action consistency**: `case_status == "no_action"` không được có tiền hoàn > 0 (nếu có thì hạ cấp thành `needs_investigation`); `case_status == "action_required"` phải có ít nhất 1 phần tử trong `resolution_actions`.
5. **Confidence bounds**: `confidence` luôn nằm trong `[0.0, 1.0]`.

## 7. Reproducibility

- **Ngôn ngữ & môi trường**: Python 3.12 (`.venv`), cài đặt từ `pyproject.toml` (`pip install -e ".[dev]"`).
- **Cấu hình**: Rule-based workflow (`LLM_PROVIDER=` rỗng, không dùng LLM ngoài); `MCP_ENDPOINT=http://127.0.0.1:8001/mcp`.
- **Gateway resilience**: `RetryPolicy(max_attempts=3, base_delay=0.25, max_delay=4.0, call_timeout=60.0)`.
- **Lệnh chạy tái lập**:
  - Server sạch: `day24 mock-server`
  - Chạy đánh giá: `day24 run --note "final"`
  - Kiểm tra schema & trace: `day24 validate`
  - Đóng gói & kiểm tra nộp bài: `day24 package && day24 verify --mssv 2A202603832`
