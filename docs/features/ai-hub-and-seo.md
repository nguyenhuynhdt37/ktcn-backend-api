# 🤖 Tính Năng AI Hub & Trợ Lý SEO (AI Hub & SEO Assistant)

Module AI Hub là trung tâm trí tuệ nhân tạo của hệ thống, kết nối backend với các mô hình ngôn ngữ lớn (LLM) qua các kết nối do superadmin cấu hình hoặc cổng **OmniRoute** mặc định, hỗ trợ biên tập viên tối ưu hóa nội dung, tự động sinh thẻ SEO, tóm tắt bài viết, và kiểm soát chi phí token theo thời gian thực.

---

## 1. 🌐 Kết Nối AI

Superadmin quản lý các kết nối trên trang **AI Management Hub → Cấu hình**. Mỗi kết nối có một khóa API; một nhà cung cấp có thể có nhiều kết nối. Chatbot và dịch bài mỗi việc chọn một kết nối và một mô hình. Trợ lý SEO dùng chung thiết lập với dịch bài.

```mermaid
flowchart LR
    Chatbot --> AIService
    Translation["Dịch bài, SEO"] --> AIService
    AIService -- "việc chưa cấu hình" --> Gateway["Cổng mặc định trong .env\n(OmniRoute / LiteLLM)"]
    AIService -- "việc đã chọn kết nối" --> Provider["Nhà cung cấp\n(OpenAI, Gemini, Claude, ...)"]
```

- **Mẫu có sẵn** nằm trong `app/shared/ai/presets.py`. Loại **Tự cấu hình** nhận dịch vụ theo chuẩn OpenAI Chat Completions hoặc Anthropic Messages.
- **Khóa API** được mã hóa bằng `AI_CREDENTIALS_KEY`. API chỉ trả về 4 ký tự cuối. Đổi địa chỉ hoặc nhà cung cấp thì phải nhập lại khóa.
- **Địa chỉ tự nhập** phải là `https`, cổng 443 và trỏ tới IP công khai; điều này được kiểm tra lại ở mỗi lần gọi. Mô hình trong mạng nội bộ phải đi qua cổng mặc định.
- **Không tự chuyển kết nối khi lỗi.** Chuỗi dự phòng của OmniRoute chỉ áp dụng cho việc đang dùng cổng mặc định.
- **Dịch lỗi** trả về 502 `TRANSLATION_FAILED`, không trả lại bản tiếng Việt.

| Quyền | Được làm |
|---|---|
| `super_admin` | Cấu hình kết nối, phân công, đơn giá |
| `admin`, `super_admin` | Xem thống kê, nhật ký; dùng Playground |

---

## 2. 🪄 Các Trợ Lý AI Hỗ Trợ Biên Tập Viên (AI Features)

### 1. Tự Động Sinh Thẻ Meta SEO (SEO Metadata Generation)
- **Endpoint:** `POST /api/v1/ai-hub/generate-seo`
- **Cách hoạt động:** AI tiếp nhận tiêu đề và nội dung bài viết, áp dụng prompt kỹ thuật để sinh cấu trúc JSON chứa:
  - `meta_title`: Tiêu đề hấp dẫn, chuẩn 50 - 60 ký tự, chứa từ khóa chính.
  - `meta_description`: Đoạn mô tả lôi cuốn từ 150 - 160 ký tự, thúc đẩy tỉ lệ nhấp (CTR).
  - `meta_keywords`: 5 - 10 từ khóa cốt lõi của bài viết.

### 2. Tự Động Tóm Tắt Bài Báo (AI Article Summarizer)
- Rút trích bài báo khoa học hoặc tin tức dài hàng nghìn từ thành đoạn tóm tắt 2 - 3 câu súc tích phục vụ hiển thị trên thẻ bài viết trang chủ và thông báo mạng xã hội.

### 3. Phân Tích & Chấm Điểm Chất Lượng SEO (SEO Score & Analysis)
- Đánh giá mật độ từ khóa, độ rõ ràng của cấu trúc thẻ heading (H1, H2, H3) và độ dài bài viết, đưa ra khuyến nghị chỉnh sửa trước khi xuất bản.

---

## 3. 📊 Giám Sát Chi Phí & Nhật Ký Token (AI Request Logs & Quota)

Mỗi lần gọi AI đều được ghi vào bảng `ai_request_logs`:

- **`task`:** `chatbot`, `translation`, `seo`, `playground`, `embedding` hoặc `connection_test`. Dòng cũ để trống.
- **`connection_name`, `requested_model`, `model`:** kết nối, mô hình đã chọn và mô hình thật đã trả lời.
- **`tokens_prompt`, `tokens_completion`, `latency_ms`:** số token và thời gian phản hồi.
- **`user_id`:** tài khoản yêu cầu; trống nếu là khách dùng chatbot.
- **`cost`, `cost_source`:** chi phí USD và nguồn của nó.

| `cost_source` | Ý nghĩa |
|---|---|
| `provider` | Nhà cung cấp trả về (hiện có OpenRouter) |
| `price_table` | Tính theo đơn giá superadmin nhập tại lúc gọi |
| `none` | Chưa có đơn giá; trang thống kê báo số cuộc gọi này |
| `legacy` | Ước tính theo bảng giá cũ từng viết trong mã |

Thống kê gom theo giờ Việt Nam. Mọi khối trên trang dùng chung một khoảng thời gian: 30 ngày, 12 tháng, 5 năm hoặc toàn bộ.
