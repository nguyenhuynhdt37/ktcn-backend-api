"""Thuật ngữ tiếng Anh thống nhất của Trường, dùng cho dịch tự động."""

import hashlib
import html
import re
import unicodedata

COLLEGE = "College of Engineering and Technology"
INSTITUTE = "Institute of Engineering and Technology"

# Khớp với tên đang hiện trên website. Sửa ở đây thì bản dịch cũ trong cache tự bỏ.
TERMS: dict[str, str] = {
    "Trường Kỹ thuật và Công nghệ": COLLEGE,
    "Viện Kỹ thuật và Công nghệ": INSTITUTE,
    "Trường Đại học Vinh": "Vinh University",
    "Khoa Khoa học máy tính và Trí tuệ nhân tạo": "Faculty of Computer Science and Artificial Intelligence",
    "Khoa Điện tử và Công nghệ bán dẫn": "Faculty of Electronics and Semiconductor Technology",
    "Khoa Tự động hóa": "Faculty of Automation",
    "Khoa Công nghệ kỹ thuật Điện": "Faculty of Electrical Engineering",
    "Khoa Công nghệ thông tin": "Faculty of Information Technology",
    "Khoa Công nghệ kỹ thuật Ô tô": "Faculty of Automotive Engineering",
    "Ban Giám hiệu": "Board of Rectors",
    "Phó Hiệu trưởng": "Vice Rector",
    "Hiệu trưởng": "Rector",
    "GS.TS": "Prof. Dr.",
    "PGS.TS": "Assoc. Prof. Dr.",
    "TS": "Dr.",
    "ThS": "MSc",
    "Chi bộ": "Party Cell",
    "Công đoàn": "Trade Union",
    "Đoàn Thanh niên": "Youth Union",
    "Đại học chính quy": "full-time undergraduate",
    "Tổ hợp xét tuyển": "admission subject combination",
    "Chỉ tiêu tuyển sinh": "admission quota",
}

NAME_RULE = "Tên người Việt Nam giữ nguyên dấu tiếng Việt và thứ tự họ tên (ví dụ: 'Nguyễn Văn An')."

GLOSSARY_VERSION = hashlib.sha256(repr((TERMS, NAME_RULE)).encode()).hexdigest()[:8]

_TAG_RE = re.compile(r"<[^>]*>")
_UNIT_NAME_RE = re.compile(
    r"\b(?:College|School|Faculty|Institute)\s+of\s+"
    r"(?:Engineering\s+(?:and|&amp;|&)\s+Technology|Technology\s+(?:and|&amp;|&)\s+Engineering)\b",
    re.IGNORECASE,
)


def _normalize(text: str) -> str:
    """Bỏ thẻ HTML, gộp khoảng trắng, đưa về chữ thường để dò thuật ngữ."""
    plain = html.unescape(_TAG_RE.sub(" ", text)).replace("&", " và ")
    return " ".join(unicodedata.normalize("NFC", plain).split()).casefold()


def _term_re(term: str) -> re.Pattern[str]:
    return re.compile(rf"(?<!\w){re.escape(term.casefold())}(?!\w)")


def _has(normalized: str, term: str) -> bool:
    return _term_re(term).search(normalized) is not None


def glossary_note(text: str, lang: str) -> str:
    """Phần hướng dẫn thêm cho AI, chỉ gồm thuật ngữ có trong bản gốc."""
    if lang != "en":
        return ""
    normalized = _normalize(text)
    found = []
    # Dò cụm dài trước rồi bỏ khỏi bản gốc, để "PGS.TS" không khớp thêm "TS"
    for vi in sorted(TERMS, key=len, reverse=True):
        normalized, count = _term_re(vi).subn("|", normalized)
        if count:
            found.append(f"- {vi} -> {TERMS[vi]}")
    if not found:
        return f"\n{NAME_RULE}"
    return f"\n{NAME_RULE}\nCụm nào dưới đây có trong văn bản đang dịch thì BẮT BUỘC dịch đúng như sau:\n" + "\n".join(found)


def fix_unit_name(text: str, translated: str, lang: str) -> str:
    """Sửa tên Trường/Viện nếu AI vẫn dịch khác; bản gốc nhắc nhiều đơn vị cùng tên thì để nguyên."""
    if lang != "en" or _UNIT_NAME_RE.search(text):
        return translated
    normalized = _normalize(text)
    prefixes = [p for p in ("trường", "viện", "khoa") if _has(normalized, f"{p} kỹ thuật và công nghệ")]
    if prefixes == ["trường"]:
        official = COLLEGE
    elif prefixes == ["viện"]:
        official = INSTITUTE
    else:
        return translated
    return _UNIT_NAME_RE.sub(lambda m: official.upper() if m[0].isupper() else official, translated)
