# Báo cáo Day 24 · Track 3 · HoangThePhong · 2A202603832

Fork: https://github.com/Hphong2305/K5-L3B-Track3-Day24-HoangThePhong-2A202603832-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: `b61cd28`

| Điều kiện | Dự đoán `retries` | Dự đoán `fallback_cases` | Vì sao |
|---|---|---|---|
| `fault=0` | 0 | 0 | Với `--fault-rate 0`, server không tiêm lỗi 503 nên mọi trong khoảng 479 lời gọi MCP thành công ngay ở lần thử đầu tiên, không kích hoạt retry và không có case nào fallback. |
| `fault=0.05` | ~25 | 0 | Với ~479 lời gọi và xác suất lỗi 5%/lần gọi, kỳ vọng số lần retry theo cấp số nhân là $479 \times (0.05 + 0.05^2 + 0.05^3) \approx 25$ lần. `ResilientGateway` thử tối đa 4 lần (1 lần đầu + 3 lần retry), xác suất cả 4 lần đều lỗi chỉ là $0.05^4 \approx 6.25 \times 10^{-6}$, nên gần như chắc chắn 0 case fallback. |
| `fault=0.2` | ~119 | ~1 | Với xác suất lỗi 20%/lần gọi trên ~479 lời gọi, kỳ vọng số lần retry là $479 \times (0.2 + 0.2^2 + 0.2^3) \approx 119$ lần. Xác suất một lời gọi thất bại cả 4 lần là $0.2^4 = 0.0016$, nên trên ~479 lời gọi kỳ vọng có $479 \times 0.0016 \approx 0.77$ lời gọi hết retry (khoảng 0–2 case bị fallback do `GatewayError`). |

Sau khi chạy: dự đoán nào sai, sai vì cơ chế gì?

- Ở `fault=0`: dự đoán khớp hoàn toàn (`retries = 0`, `fallback_cases = 0` trên 479 requests).
- Ở `fault=0.05`: dự đoán sát thực tế (`retries = 23` so với dự đoán ~25; `fallback_cases = 0` đúng như dự đoán).
- Ở `fault=0.2`: dự đoán `fallback_cases ≈ 1` bị thấp hơn thực tế (`fallback_cases = 8` trên 463 requests, `retries = 129`). **Nguyên nhân cơ chế**: mình đã hiểu nhầm `max_attempts=3` trong `RetryPolicy` là "1 lần đầu + 3 lần retry = 4 lần thử", nhưng thực tế `max_attempts=3` nghĩa là tổng cộng chỉ **3 lần thử** (1 lần đầu + 2 lần retry, log stderr ghi rõ `after 3 attempt(s)`). Với 3 lần thử, xác suất một request thất bại hoàn toàn là $0.2^3 = 0.008$ (gấp 5 lần $0.2^4 = 0.0016$), nên kỳ vọng fallback tăng lên $479 \times 0.008 \approx 3.83$ case (và với dao động ngẫu nhiên đã ra 8 case). Đồng thời vì 8 case dừng sớm giữa chừng khi `get_order` hoặc `get_order_items` lỗi, tổng `requests` giảm từ 479 xuống 463.

## 1. Thí nghiệm độ bền

Số lấy từ `results/runs.csv` (cột `note`, `requests`, `server_calls`, `retries`, `failures`, `fallback_cases`).

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---|---|---|---|---|
| `fault=0` | `4cb9a5b28ca5` | 479 | 479 | 0 | 0 | 0 |
| `fault=0.05` | `4cb9a5b28ca5` | 479 | 502 | 23 | 0 | 0 |
| `fault=0.2` | `4cb9a5b28ca5` | 463 | 592 | 129 | 8 | 8 |

Giải thích bằng số (nêu metric và điều kiện cho mọi so sánh):

- **Retry che được lỗi tới mức `fault` nào?** Tại `--fault-rate 0.05`, `retries = 23` nhưng `failures = 0` và `fallback_cases = 0` (100% trong 100 case hoàn thành bình thường). Tại `--fault-rate 0.2`, retry vẫn xử lý được 129 lần lỗi tạm thời nhưng có `failures = 8` và `fallback_cases = 8` (8% số case bị rơi về fallback). Như vậy với `max_attempts=3`, retry che phủ hoàn toàn ở `fault=0.05` và bắt đầu xuất hiện lọt lưới ở `fault=0.2`.
- **Vì sao `server_calls` lớn hơn `requests` khi có lỗi, và lớn hơn bao nhiêu?** Vì mỗi lời gọi `gateway.call()` là 1 `request` logic, nhưng mỗi lần gặp lỗi 503 `ResilientGateway` gửi lại request lên server, làm tăng `server_calls` đúng bằng số `retries`:
  - Tại `fault=0`: `server_calls - requests = 479 - 479 = 0` (`retries = 0`).
  - Tại `fault=0.05`: `server_calls - requests = 502 - 479 = 23` (bằng đúng `retries = 23`, tăng 4.8%).
  - Tại `fault=0.2`: `server_calls - requests = 592 - 463 = 129` (bằng đúng `retries = 129`, tăng 27.9%).
- **Case nào bị fallback ở `fault=0.2`, và điều đó ảnh hưởng gì tới kết luận của case?** 8 case bị fallback tại `fault=0.2` là `L3A_MOCK_001` (`get_policy`), `L3A_MOCK_002` (`get_order`), `L3A_MOCK_025` (`get_order`), `L3A_MOCK_075` (`get_order_items`), `L3A_MOCK_083` (`get_order_items`), `L3A_MOCK_092` (`get_policy`), `L3A_MOCK_094` (`get_policy`), `L3A_MOCK_096` (`get_policy`). Khi `gateway.call()` hết 3 lần thử và raise `GatewayError(transient)`, CLI ép kết luận của các case này về `insufficient_evidence` (`case_status="needs_investigation"`, `confidence=0.2`, `recommended_refund_brl=0`) dù bản chất đơn hàng có thể là `canceled_order_paid` (`L3A_MOCK_001`) hay `late_delivery_logistics` (`L3A_MOCK_002`), dẫn đến mất khả năng tự động giải quyết và bị 0 điểm phần nghiệp vụ nếu nộp bằng kết quả này.

## 2. Naive so với resilient (`day24 simulate`)

```text
scenario           naive   calls | resilient calls retry dedup llm           detail
-----------------------------------------------------------------------------------
happy_path         OK          4 | OK            4     0     0 -             
transient_timeout  CRASH       2 | OK            3     1     0 -             naive: TimeoutError: MCP tool get_payments timed out
server_503_twice   CRASH       1 | OK            4     2     0 -             naive: RuntimeError: MCP tool get_order failed: 503 service unavailable
hung_call          OK          2 | OK            3     1     0 -             
full_outage        CRASH       2 | FALLBACK      4     2     0 -             transient -> insufficient_evidence
not_found          CRASH       1 | FALLBACK      1     0     0 -             not_found -> insufficient_evidence
bad_response       CRASH       2 | FALLBACK      2     0     0 -             invalid_response -> insufficient_evidence
duplicate_calls    OK          5 | OK            2     0     3 -             
llm_primary_down   CRASH       1 | OK            1     0     0 secondary     naive: LLMError: overloaded
llm_bad_json       CRASH       1 | OK            1     0     0 secondary     naive: ValueError: no JSON object in response
llm_all_down       CRASH       1 | FALLBACK      1     0     0 rule_fallback LLM down -> rule
```

Một kịch bản naive crash hoặc gọi trùng, và cơ chế nào trong `resilience.py` sửa nó:
- Trong kịch bản `server_503_twice`, client naive crash ngay ở lần gọi thứ 1 (`RuntimeError: MCP tool get_order failed: 503 service unavailable`). Trong `resilience.py`, hàm `classify()` nhận diện chuỗi `"503"` / `"unavailable"` thuộc `ErrorKind.TRANSIENT`, sau đó `ResilientGateway` thực hiện vòng lặp retry theo `RetryPolicy` (`max_attempts=3`, exponential backoff + jitter) nên vượt qua 2 lần lỗi 503 và hoàn thành case (`OK`, `calls=4`, `retry=2`).
- Ngoài ra, ở `duplicate_calls`, naive gọi server tới 5 lần cho cùng dữ liệu, còn `ResilientGateway` dùng `idempotency_key(case_id, tool_name, arguments)` và cache kết quả thành công (`dedup=3`), giảm xuống chỉ còn 2 lần gọi server.

## 3. Phân tích 3 case

### 3.1 Một case `insufficient_evidence`

- **Case**: `L3A_MOCK_007`
- **Lời khách**: `"I paid for order 17730abfa8d9d28e57620c6e99043790 and never heard back. What happened?"`
- **Luồng agent & tool**: `coordinator` giao `order-agent` gọi `get_order(order_id="17730abfa8d9d28e57620c6e99043790")`. Server trả về `data.found = false` kèm `evidence_ref = "ev_MOCK_XAgpU7FcedRxmglf3s6YZvhmZKKhPK4X"`.
- **Kết luận**: Vì `found=false` là bằng chứng của sự vắng mặt (đơn hàng không tồn tại trong hệ thống), `order-agent` handoff `ORDER_NOT_FOUND`. `verifier` chốt `primary_issue = "insufficient_evidence"`, `case_status = "needs_investigation"`, `confidence = 0.25`, `recommended_refund_brl = 0.0`, trích dẫn chính `ev_MOCK_XAgpU7FcedRxmglf3s6YZvhmZKKhPK4X`.

### 3.2 Một case có `data_conflicts`

- **Case**: `L3A_MOCK_021`
- **Lời khách**: `"Order be8e82214fcaada34c6b645f54e20737 arrived 22 days late. I want compensation."`
- **Luồng agent & tool**: `order-agent` gọi `get_order` và `get_order_items` (trích `ev_MOCK_8hXn_3GdlMQefYK5NmQ-v5o_3RA9aSrL`, `ev_MOCK__9GR6Pn25mQo-rA79uOPHTso75OMBuHh`), `refund-agent` gọi `get_refunds`, `payment-agent` gọi `get_payments`, `shipment-agent` gọi `get_shipment` (`ev_MOCK_hSM-Z4q3a6yz4e7-hn0SaOF46eF7UUK4`). Khi so sánh `order.order_delivered_customer_date` và `shipment.delivered_at`, hai nguồn có giá trị khác nhau. `policy-agent` gọi `get_policy(topic="data_sources")` (`ev_MOCK_hOXXXrmXyeP9uA5SnnR9HtKFlJ4X3NdO`) và xác nhận tracking của hãng vận chuyển (`shipment`) là nguồn chuẩn.
- **Kết luận**: Ghi nhận `data_conflicts` cho trường `delivered_at` (`sources: ["order", "shipment"]`, `selected_source: "shipment"`, `resolution_code: "PREFER_CARRIER_TRACKING"`). Áp dụng `get_policy(topic="late_delivery")` (`ev_MOCK_z059XqulDDolx3Cb99q6Rd6v0IfFAmzu`), kết luận `primary_issue = "late_delivery_logistics"`, `case_status = "action_required"`, `confidence = 0.94`, hoàn phí vận chuyển `14.1` BRL.

### 3.3 Một case bạn làm sai hoặc không chắc

- **Case**: `L3A_MOCK_017`
- **Lời khách**: `"Why do I see more than one charge for order 27e4b27a4dcfd36a9ef0fdfb2fd1d476? Refund the extra."`
- **Vấn đề đã gặp**: Ở phiên bản đầu tiên của `_classify_intent()`, từ khóa `"refund"` được kiểm tra trước `"more than one charge"`. Do câu hỏi của khách có chữ `"Refund the extra"`, hàm phân loại nhầm intent thành `"refund"` thay vì `"duplicate_or_split"`. Hậu quả là nhánh kiểm tra `valid_split_payment` bị bỏ qua và case đi tiếp xuống kiểm tra giao hàng (vốn giao đúng hạn), dẫn đến kết luận sai là `unsupported_claim` (`DELIVERED_WITHIN_ESTIMATED_DATE`).
- **Cách đã sửa**: Đưa các từ khóa đặc thù của thanh toán tách/trùng (`"twice"`, `"duplicate"`, `"more than one charge"`, `"several payments"`) lên kiểm tra trước từ khóa chung `"refund"`. Sau khi sửa, `payment-agent` gọi `get_payments` (`ev_MOCK__M5EXEFQP0OaN6BiMS6BjAsHkPwDTvWh`), xác nhận có 2 lần capture với `authorization_id` khác nhau (8.49 BRL bằng thẻ và 147.33 BRL bằng voucher), tổng đúng bằng `price + freight_value = 155.82` BRL, và kết luận đúng `valid_split_payment` (`no_action`, `confidence = 0.93`, hoàn `0.0` BRL).

## 4. Giới hạn

Bài là **mô phỏng**. Với mỗi phần, nêu một hệ quả cụ thể cho kết luận của bạn:

| Phần mô phỏng | Hệ quả cho kết luận |
|---|---|
| Dữ liệu theo cấu trúc Olist, có tình huống được tiêm thêm | Các trường hợp `duplicate_charge`, `payment_mismatch`, `refund_pending/failed` là dữ liệu tổng hợp theo mẫu cố định, chưa phản ánh đủ các tình huống phức tạp ngoài thực tế (như hoàn tiền một phần, chargeback nhiều đợt hay nhiều mã vận đơn trên một đơn). |
| Lời khiếu nại sinh từ mẫu câu | Bộ phân loại quy tắc (`_classify_intent`) hoạt động chính xác 100% trên mẫu câu tiếng Anh chuẩn hóa, nhưng sẽ giảm độ chính xác nếu gặp tin nhắn khách hàng thật viết tắt, sai chính tả, đa ngôn ngữ hoặc diễn đạt mơ hồ. |
| Gateway chạy local, lỗi tiêm ngẫu nhiên theo `--fault-rate` | Lỗi tiêm độc lập theo xác suất Bernoulli ở mức 503 không mô phỏng được lỗi sập dịch vụ kéo dài có tương quan thời gian (cascading outage) hay giới hạn băng thông mạng thật, nên hiệu quả của `RetryPolicy` trong lab có thể lạc quan hơn môi trường production. |
| Chấm bằng scorer so với đáp án có sẵn | Điểm tự động đo mức độ khớp với đáp án bộ case và schema, chưa đánh giá được chất lượng giải thích bằng ngôn ngữ tự nhiên cho khách hàng hay chi phí vận hành thực tế khi nhân viên CSKH xử lý các case `needs_investigation`. |

## 5. Ghi nhận hỗ trợ

- **AI đã dùng**: Sử dụng trợ lý lập trình AI (Antigravity / Gemini) để hỗ trợ đọc hiểu cấu trúc repo, thiết kế khung multi-agent trong `src/student_agent/workflow.py`, chạy kiểm thử, chạy thí nghiệm độ bền và tổng hợp số liệu báo cáo.
- **Tài liệu đã đọc**: `README.md`, `CHECKPOINTS.md`, `RULES.md`, `RUBRIC.md`, `SUBMISSION.md`, `docs/GUIDE.md`, `docs/mock-server.md`, `docs/resilience.md`, `contracts/schemas/l3a-output-v2.schema.json`, `contracts/schemas/trace-event-v1.schema.json`.
- **Người đã trao đổi**: Không có (làm bài cá nhân).

## 6. Bonus (nếu làm)

Đã hoàn thành cả 2 bài nâng cao trong thư mục `advanced/` (chi tiết cách chạy xem `advanced/README.md`):

1. **MCP Apps (`advanced/mcp_apps/server.py`, `advanced/mcp_apps/test_mcp_apps.py`)**:
   - Server `case-review` chỉ đọc `outputs/` và `traces/trace.jsonl`, validate `case_id` bằng `CASE_ID_PATTERN` (chặn path traversal như `../secrets`).
   - Tool `review_case(case_id)` gắn `_meta.ui.resourceUri = "ui://case-review/review.html"` trả `structuredContent` gồm assessment, refund, timeline và liên kết `evidence_ref` ↔ `tool_result_consumed` (phát hiện ref `"không liên kết"`).
   - Tool `flag_case(case_id, reason_code)` (`visibility=["app"]`) ghi idempotent vào `review/flags.jsonl`; kèm `list_cases()` và `list_flagged()`.
   - UI HTML tự chứa (không CDN), giao tiếp `postMessage` JSON-RPC kiểm tra `event.source === window.parent` và render bằng `textContent`.
   - Test in-process bằng `mcp.Client`: `PYTHONPATH=. pytest -q advanced/mcp_apps/test_mcp_apps.py` → **1 passed**.
2. **AG-UI (`advanced/ag_ui/app.py`, `advanced/ag_ui/test_ag_ui.py`)**:
   - Bọc `solve_case` bằng `ObservingGateway` (`TOOL_CALL_START` → `ARGS` → `END` → `RESULT` chỉ chứa tóm tắt `{evidence_ref, domain, found}`) và `ObservingTrace` (`STEP_STARTED`/`STEP_FINISHED` + `STATE_DELTA` `add /timeline/-`, ghi trace riêng vào `traces/agui-trace.jsonl`).
   - Endpoint `POST /agent` stream SSE qua `ag_ui.encoder.EventEncoder` và giao diện web 2 khung (Timeline + Chat hỏi đáp từ output đã có) tại `GET /`.
   - Test tự động kiểm tra thứ tự event, tái tạo state từ `STATE_SNAPSHOT` + `STATE_DELTA` đủ 5 loại event, chat nối tiếp cùng `threadId` và `RUN_ERROR` khi solver ném lỗi: `PYTHONPATH=. pytest -q advanced/ag_ui/test_ag_ui.py` → **2 passed**.
