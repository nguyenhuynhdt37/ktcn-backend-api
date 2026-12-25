from typing import Literal

AIErrorKind = Literal[
    "auth",
    "forbidden",
    "not_found",
    "quota",
    "bad_request",
    "upstream",
    "network",
    "blocked",
    "credentials",
    "invalid_response",
    "empty",
    "truncated",
    "refused",
    "disabled",
]

MESSAGES: dict[str, str] = {
    "auth": "Khóa API không đúng hoặc đã hết hiệu lực.",
    "forbidden": "Khóa API không có quyền dùng mô hình này.",
    "not_found": "Không tìm thấy mô hình hoặc địa chỉ API không đúng.",
    "quota": "Tài khoản nhà cung cấp đã hết hạn mức hoặc gọi quá nhanh.",
    "bad_request": "Nhà cung cấp từ chối tham số gửi lên.",
    "upstream": "Nhà cung cấp AI đang gặp lỗi.",
    "network": "Không kết nối được tới nhà cung cấp AI.",
    "blocked": "Địa chỉ API không được phép.",
    "credentials": "Không đọc được khóa API đã lưu. Hãy nhập lại khóa.",
    "invalid_response": "Nhà cung cấp trả về dữ liệu không đúng định dạng.",
    "empty": "Mô hình trả về nội dung rỗng.",
    "truncated": "Câu trả lời bị cắt vì hết giới hạn token.",
    "refused": "Mô hình từ chối trả lời nội dung này.",
    "disabled": "Kết nối AI đang bị tắt.",
}


class AICallError(Exception):
    """Lỗi gọi AI với thông báo an toàn để hiển thị.

    `detail` dành cho nhật ký: đã lọc khóa và không chứa phản hồi của máy chủ lạ.
    """

    def __init__(
        self, kind: AIErrorKind, message: str | None = None, detail: str = ""
    ) -> None:
        self.kind = kind
        self.message = message or MESSAGES[kind]
        self.detail = detail
        super().__init__(self.message)

    @property
    def log_text(self) -> str:
        return f"{self.message} {self.detail}".strip()
