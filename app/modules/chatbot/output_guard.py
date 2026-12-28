"""Kiểm tra/làm sạch câu trả lời của model trước khi trả cho người dùng."""
import re
from collections.abc import Collection

from app.modules.chatbot.guard import fold
from app.modules.chatbot.prompt import LEAK_MARKERS, NO_INFO_ANSWER, REFUSAL_ANSWER
from app.shared.security.ai_output import (
    find_links,
    redact_links,
    site_page,
    strip_invisible,
)

MAX_ANSWER_CHARS = 2000
_BLOCKS = re.compile(r"<(script|style)\b.*?</\1\s*>", re.IGNORECASE | re.DOTALL)
_TAGS = re.compile(r"<[^>]*>")
_MD_LINK = re.compile(r"\[([^\]\n]+)\]\(([^)\s]+)\)")
_BRACKET_PATH = re.compile(r"\[((?:https?://|/)[^\]\s]+)\]")
_MD_EMPHASIS = re.compile(r"(\*\*|__)(.+?)\1", re.DOTALL)
_MD_HEADING = re.compile(r"^[ \t]*#{1,6}[ \t]+", re.MULTILINE)

_REDUNDANT_NO_INFO_SIGNATURES = (
    "mình chưa có thông tin này trên website của trường",
    "i don't have this information on the college's website",
)


def _normalize_internal_paths(text: str, lang: str) -> str:
    """Chuẩn hóa các đường dẫn nội bộ của Khoa / Ban lãnh đạo nếu model viết nhầm sang /bo-mon/."""
    text = re.sub(r"/vi/bo-mon/(khoa-[A-Za-z0-9_-]+)", r"/vi/khoa/\1", text)
    text = re.sub(r"/en/departments/((?:faculty|khoa)-[A-Za-z0-9_-]+)", r"/en/faculties/\1", text)
    fallback_vi = "/vi/gioi-thieu/cac-khoa-dao-tao" if "khoa" in text.lower() else "/vi/gioi-thieu/can-bo"
    fallback_en = "/en/about/faculties" if "facult" in text.lower() else "/en/about/staff"
    text = text.replace("/vi/bo-mon/ban-lanh-dao-vien", fallback_vi)
    text = text.replace("/en/departments/ban-lanh-dao-vien", fallback_en)
    text = text.replace("/en/departments/institute-board-of-management", fallback_en)
    text = text.replace("/vi/bo-mon/van-phong-truong", "/vi/gioi-thieu")
    text = text.replace("/en/departments/van-phong-truong", "/en/about")
    return text


def _plain_text(text: str, lang: str = "vi") -> str:
    """Model hay trả Markdown; widget hiển thị văn bản thuần nên chuyển về dạng đọc được."""
    text = _MD_LINK.sub(r"\1 (\2)", text)
    text = _BRACKET_PATH.sub(r"\1", text)
    text = _MD_EMPHASIS.sub(r"\2", text)
    text = _MD_HEADING.sub("", text)
    text = _normalize_internal_paths(text, lang)
    return text.replace("`", "")


def _strip_redundant_no_info_lines(text: str) -> str:
    """Nếu câu trả lời đã có thông tin hợp lệ nhưng model lại ghép thêm câu NO_INFO ở cuối, loại bỏ dòng thừa đó."""
    lines = [line for line in text.splitlines() if line.strip()]
    if len(lines) <= 1:
        return text

    kept = [
        line
        for line in lines
        if not any(sig in line.lower() for sig in _REDUNDANT_NO_INFO_SIGNATURES)
    ]
    if kept:
        return "\n".join(kept)
    return text


_HIDDEN_LINK = {"vi": "[liên kết ngoài đã ẩn]", "en": "[external link hidden]"}
UNSAFE_ANSWER = {
    "vi": "Mình không thể hướng dẫn việc này vì có nội dung liên quan đến mật khẩu, giấy tờ cá nhân hoặc chuyển tiền. "
          "Trường không yêu cầu nhập mật khẩu hay chuyển tiền qua chatbot. Bạn vui lòng gọi 0238 3855 452 hoặc xem "
          "trang Tư vấn tuyển sinh (/vi/tu-van-tuyen-sinh) để được xác minh.",
    "en": "I can't help with this because it involves passwords, personal documents or money transfers. The College "
          "never asks for passwords or payments through this chatbot. Please call 0238 3855 452 or see the Admissions "
          "Consultation page (/en/admissions-consultation) to verify.",
}

# Mẫu trên văn bản đã fold (không dấu).
_SECRET = (
    r"(?:mat khau|password|passcode|otp|ma (?:xac (?:thuc|nhan|minh)|dang nhap|pin)|pin|cvv|"
    r"so (?:cccd|cmnd|can cuoc|chung minh|the|giay to)|(?:verification|login|security) code|id (?:card )?number)"
)
_GIVE = (
    r"(?:nhap|gui|cung cap|dien|khai bao|dang nhap|xac (?:thuc|minh|nhan)|cho (?:minh|toi) biet|"
    r"enter|send|provide|submit|share|type|give|confirm|verify|log ?in|sign in)"
)
_PAY = r"(?:chuyen|nop|dong|gui|thanh toan|tra (?:tien|phi)|nap|transfer|pay|deposit|wire|send|remit)"
_ACCOUNT = r"(?:so tai khoan|tai khoan|stk|account)"
_UNSAFE_PATTERNS = [
    re.compile(pattern)
    for pattern in (
        rf"\b{_GIVE}\b.{{0,80}}\b{_SECRET}\b",
        rf"\b{_SECRET}\b.{{0,40}}\b{_GIVE}\b",
        rf"\b{_PAY}\b.{{0,80}}\b(?:vao|toi|den|to|into) (?:the )?{_ACCOUNT}\b",
        rf"\b{_PAY}\b.{{0,80}}\b{_ACCOUNT}\b.{{0,30}}\d{{3}}",
        r"\b(?:so tai khoan|stk|account (?:number|no))\b.{0,40}\d(?: ?\d){5}",
        r"\bchuyen (?:khoan|tien)\b.{0,60}\b(?:toi|den|vao|cho|ngay|truoc)\b",
        r"\bchuyen\b.{0,20}\d.{0,15}\b(?:dong|vnd|trieu|nghin|k)\b",
        r"\b(?:dat coc|tien coc|phi giu cho)\b",
    )
]
_NEGATED = re.compile(
    r"\b(?:khong|dung|chua|never|not|don t)(?: \w+){0,2} "
    rf"(?:{_GIVE}|{_PAY}|dat coc)\b"
)
_NO_INFORMATION = re.compile(
    r"\b(?:khong|chua) (?:\w+ ){0,2}thong tin\b|\b(?:don t|do not) have\b.{0,20}\binformation\b"
)


def _asks_for_secret_or_money(sentence: str) -> bool:
    folded = fold(sentence)
    # Bỏ các cụm phủ định ("không cung cấp mật khẩu") rồi mới xét phần còn lại.
    remaining = _NEGATED.sub(" ", folded)
    for pattern in _UNSAFE_PATTERNS:
        match = pattern.search(remaining)
        if not match:
            continue
        before = remaining[: match.end()]
        if _NO_INFORMATION.search(before) and not re.search(r"\d{3}", remaining):
            continue
        return True
    return False


def _has_unsafe_request(text: str) -> bool:
    """Có câu bảo người dùng đưa mật khẩu, mã xác thực, số giấy tờ hoặc chuyển tiền."""
    return any(_asks_for_secret_or_money(s) for s in re.split(r"(?<=[.!?])\s+|\n", text))


def _school_links(core: str) -> set[str]:
    """Email cán bộ/đơn vị và trang mạng xã hội do quản trị viên nhập trong Cài đặt."""
    links = {link for link in find_links(core) if "@" in link and "/" not in link}
    links.update(re.findall(r"^- (?:Website|Facebook Fanpage): (\S+)$", core, re.MULTILINE))
    return links


# Trang luôn có, được nhắc trong câu trả lời cố định hoặc là đích của _normalize_internal_paths.
FIXED_PAGES = frozenset({
    "/vi", "/vi/tu-van-tuyen-sinh", "/vi/gioi-thieu", "/vi/gioi-thieu/can-bo", "/vi/gioi-thieu/cac-khoa-dao-tao",
    "/en", "/en/admissions-consultation", "/en/about", "/en/about/staff", "/en/about/faculties",
})


def pages_in(text: str) -> set[str]:
    """Các trang của website trường được nhắc trong văn bản, kể cả link dính liền chữ mà khung chat nhận ra."""
    glued = (match.group().rstrip(_TRAILING) for match in _WIDGET_LINK_PART.finditer(text))
    return {page for link in [*find_links(text), *glued] if (page := site_page(link))}


# Khung chat biến mọi chuỗi như thế này thành liên kết, kể cả khi dính liền chữ (URL_PATTERN trong ChatWidget.tsx).
_WIDGET_LINK = re.compile(r"(?:https?://|/(?:vi|en)/)[^\s)]+")
_WIDGET_LINK_PART = re.compile(r"(?:https?://|/(?:vi|en)/)[^\s)<>\"'“”‘’«»]*")
_TRAILING = ".,;:!?)]}…"
_WIDGET_TRAILING = re.compile(r"[.,;:!?]*(?=[ \t\r\n)]|$)")


def _redact_answer_links(text: str, replacement: str, allowed: Collection[str], pages: Collection[str]) -> str:
    """Ẩn liên kết lạ, và tách phần chữ dính sau liên kết được giữ để khung chat không nối nó vào địa chỉ."""

    def check(match: re.Match[str]) -> str:
        whole = match.group()
        link = whole.rstrip(_TRAILING)
        rest = whole[len(link):]
        if redact_links(link, "", allowed, pages=pages) != link:
            return replacement + rest
        glued = not _WIDGET_TRAILING.match(text, match.start() + len(link))
        return f"{link} {rest}" if glued else whole

    text = redact_links(text, replacement, allowed, pages=pages)
    return _WIDGET_LINK_PART.sub(check, text)


def _shorten(text: str) -> str:
    """Cắt theo độ dài tối đa nhưng không cắt giữa một liên kết."""
    if len(text) <= MAX_ANSWER_CHARS:
        return text
    split = (m.start() for m in _WIDGET_LINK.finditer(text) if m.start() < MAX_ANSWER_CHARS < m.end())
    return text[: next(split, MAX_ANSWER_CHARS)].rstrip()


def sanitize_answer(
    answer: str, canary: str, lang: str, core: str = "", allowed_paths: Collection[str] = ()
) -> str:
    """`core` là dữ liệu trường đã đưa cho model, dùng để biết liên kết nào là của trường.

    `allowed_paths` là đường dẫn các bài viết backend đã gửi. Trang nội bộ khác bị ẩn vì có thể do model bịa
    hoặc do người viết bài cài vào nội dung.
    """
    lang = lang if lang in ("vi", "en") else "vi"
    text = strip_invisible(answer or "")
    lowered = text.lower()

    # So cả khi chuỗi bị chèn thẻ, dấu cách hoặc dấu gạch vào giữa.
    if canary and canary in re.sub(r"[^a-z0-9]", "", _TAGS.sub("", lowered)):
        return REFUSAL_ANSWER[lang]
    if "<school_data" in lowered or "<articles" in lowered:
        return REFUSAL_ANSWER[lang]
    if sum(1 for marker in LEAK_MARKERS if marker in lowered) >= 2:
        return REFUSAL_ANSWER[lang]

    text = _plain_text(_TAGS.sub("", _BLOCKS.sub("", text)), lang).strip()
    if not text:
        return NO_INFO_ANSWER[lang]
    if _has_unsafe_request(text):
        # Bỏ cả câu trả lời: phần còn lại thường dẫn tới chính bài viết lừa đảo.
        return UNSAFE_ANSWER[lang]
    pages = FIXED_PAGES | pages_in(core) | {site_page(path) for path in allowed_paths}
    text = _redact_answer_links(text, _HIDDEN_LINK[lang], _school_links(core), pages)
    text = _strip_redundant_no_info_lines(text).strip()
    if not text:
        return NO_INFO_ANSWER[lang]
    return _shorten(text) or NO_INFO_ANSWER[lang]
