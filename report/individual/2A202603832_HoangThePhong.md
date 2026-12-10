# Báo cáo Day 24 · Track 3 · HoangThePhong · 2A202603832

Fork: https://github.com/Hphong2305/K5-L3B-Track3-Day24-HoangThePhong-2A202603832-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: <điền mã commit sau khi commit>

| Điều kiện | Dự đoán `retries` | Dự đoán `fallback_cases` | Vì sao |
|---|---|---|---|
| `fault=0` | 0 | 0 | Với `--fault-rate 0`, server không tiêm lỗi 503 nên mọi trong khoảng 479 lời gọi MCP thành công ngay ở lần thử đầu tiên, không kích hoạt retry và không có case nào fallback. |
| `fault=0.05` | ~25 | 0 | Với ~479 lời gọi và xác suất lỗi 5%/lần gọi, kỳ vọng số lần retry theo cấp số nhân là $479 \times (0.05 + 0.05^2 + 0.05^3) \approx 25$ lần. `ResilientGateway` thử tối đa 4 lần (1 lần đầu + 3 lần retry), xác suất cả 4 lần đều lỗi chỉ là $0.05^4 \approx 6.25 \times 10^{-6}$, nên gần như chắc chắn 0 case fallback. |
| `fault=0.2` | ~119 | ~1 | Với xác suất lỗi 20%/lần gọi trên ~479 lời gọi, kỳ vọng số lần retry là $479 \times (0.2 + 0.2^2 + 0.2^3) \approx 119$ lần. Xác suất một lời gọi thất bại cả 4 lần là $0.2^4 = 0.0016$, nên trên ~479 lời gọi kỳ vọng có $479 \times 0.0016 \approx 0.77$ lời gọi hết retry (khoảng 0–2 case bị fallback do `GatewayError`). |

Sau khi chạy: dự đoán nào sai, sai vì cơ chế gì?

<điền đối chiếu>

## 1. Thí nghiệm độ bền

Số lấy từ `results/runs.csv` (cột `note`, `requests`, `server_calls`, `retries`, `failures`,
`fallback_cases`).

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---|---|---|---|---|
| `fault=0` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |
| `fault=0.05` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |
| `fault=0.2` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |

Giải thích bằng số (nêu metric và điều kiện cho mọi so sánh):

- Retry che được lỗi tới mức `fault` nào? <điền>
- Vì sao `server_calls` lớn hơn `requests` khi có lỗi, và lớn hơn bao nhiêu? <điền>
- Case nào bị fallback ở `fault=0.2`, và điều đó ảnh hưởng gì tới kết luận của case? <điền>

## 2. Naive so với resilient (`day24 simulate`)

<điền bảng kết quả `day24 simulate`>

Một kịch bản naive crash hoặc gọi trùng, và cơ chế nào trong `resilience.py` sửa nó: <điền>

## 3. Phân tích 3 case

Mỗi case: lời khách nói gì, agent nào gọi tool nào, `evidence_ref` nào, kết luận và confidence.

### 3.1 Một case `insufficient_evidence`

<điền case_id và phân tích>

### 3.2 Một case có `data_conflicts`

<điền case_id và phân tích>

### 3.3 Một case bạn làm sai hoặc không chắc

<điền case_id, vì sao sai hoặc không chắc, sẽ sửa thế nào>

## 4. Giới hạn

Bài là **mô phỏng**. Với mỗi phần, nêu một hệ quả cụ thể cho kết luận của bạn:

| Phần mô phỏng | Hệ quả cho kết luận |
|---|---|
| Dữ liệu theo cấu trúc Olist, có tình huống được tiêm thêm | <điền> |
| Lời khiếu nại sinh từ mẫu câu | <điền> |
| Gateway chạy local, lỗi tiêm ngẫu nhiên theo `--fault-rate` | <điền> |
| Chấm bằng scorer so với đáp án có sẵn | <điền> |

## 5. Ghi nhận hỗ trợ

AI đã dùng (công cụ, cho phần nào), tài liệu đã đọc, người đã trao đổi:

<điền>

## 6. Bonus (nếu làm)

<điền: bài nào, thư mục `advanced/...`, cách chạy, ảnh chụp hoặc GIF, test>
