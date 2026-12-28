"""Chia bài viết thành các đoạn chữ ngắn để tìm kiếm và gửi cho AI. Hàm thuần, không cần database."""
import re
from collections.abc import Iterator

from bs4 import NavigableString, Tag

from app.modules.chatbot.guard import fold
from app.shared.security.ai_output import (
    keeps_line_breaks,
    lays_out_children_as_blocks,
    starts_new_line,
    strip_invisible,
    visible_soup,
)

# Tăng số này khi đổi cách chia để mọi bài được lập chỉ mục lại.
CHUNKER_VERSION = 1
CHUNK_CHARS = 1000
# Một hàng bảng (kèm hàng đầu) được vượt cỡ đoạn tới mức này để không bị cắt ngang.
ROW_CHARS = 2 * CHUNK_CHARS

_BLOCK_TAGS = frozenset(
    "address article aside blockquote body caption center dd details div dl dt fieldset figcaption figure "
    "footer form h1 h2 h3 h4 h5 h6 header hr html li main nav ol p pre section summary table tbody td "
    "tfoot th thead tr ul".split()
)
_SENTENCE_END = re.compile(r"[.!?;:…](?=\s)")

# Một khối chữ, và hàng đầu của bảng nếu khối là một hàng (None nếu không phải hàng bảng).
_Block = tuple[str, str | None]


def search_words(text: str) -> list[str]:
    """Các tiếng đã bỏ dấu, dùng chung cho lập chỉ mục và câu hỏi."""
    return fold(text).split()


def split_article(html: str, excerpt: str = "") -> list[str]:
    """Các đoạn theo thứ tự trong bài. Luôn có ít nhất một đoạn, có thể rỗng nếu bài chỉ có ảnh."""
    blocks = list(_blocks(visible_soup(html or "")))
    summary = visible_line(excerpt)
    if not blocks:
        return [summary]
    chunks = _join(blocks)
    if summary and summary not in _flat(chunks[0]):
        chunks = _join([(summary, None), *blocks])
    return chunks


def visible_line(html: str | None) -> str:
    """Chữ mà người đọc nhìn thấy, gộp thành một dòng."""
    return _flat(strip_invisible(visible_soup(html or "").get_text(" ")))


def _join(blocks: list[_Block]) -> list[str]:
    chunks: list[str] = []
    current = ""
    for text, first_row in blocks:
        together = bool(first_row) and len(first_row or "") + 1 + len(text) <= ROW_CHARS
        # Hàng đầu được lặp lại nếu vừa cùng cả hàng, hoặc đủ ngắn để đi kèm từng mảnh của hàng bị cắt.
        header = first_row if first_row and (together or len(first_row) < CHUNK_CHARS) else ""
        whole = first_row is not None and (together or (not header and len(text) <= ROW_CHARS))
        for piece in [text] if whole else _pieces(text):
            # Không để hàng đầu đứng một mình; hàng đầu dài thì gom nhiều hàng hơn để khỏi lặp quá nhiều.
            roomy = header and (current == header or len(header) > CHUNK_CHARS // 2)
            limit = ROW_CHARS if roomy else CHUNK_CHARS
            untitled = header and f"\n{header}\n" not in f"\n{current}\n"
            if current and (untitled or len(current) + 1 + len(piece) > limit):
                chunks.append(current)
                current = header
            current = f"{current}\n{piece}" if current else piece
    if current or not chunks:
        chunks.append(current)
    return chunks


def _flat(text: str) -> str:
    return " ".join(text.split())


def _pieces(text: str) -> Iterator[str]:
    """Chỉ cắt khối dài hơn cỡ đoạn: ưu tiên chỗ xuống dòng, rồi hết câu, rồi khoảng trắng."""
    while len(text) > CHUNK_CHARS:
        window = text[: CHUNK_CHARS + 1]
        ends = [match.end() for match in _SENTENCE_END.finditer(window)]
        cut = max(window.rfind("\n"), 0) or (ends[-1] if ends else 0) or max(window.rfind(" "), 0)
        cut = min(cut or CHUNK_CHARS, CHUNK_CHARS)
        yield text[:cut].strip()
        text = text[cut:].strip()
    if text:
        yield text


def _blocks(root: Tag) -> Iterator[_Block]:
    """Chữ của từng khối (đoạn văn, mục danh sách, hàng bảng…); <br> thành xuống dòng."""
    line: list[str] = []

    def flush() -> Iterator[_Block]:
        rows = (_flat(row) for row in strip_invisible("".join(line)).split("\n"))
        line.clear()
        text = "\n".join(row for row in rows if row)
        if text:
            yield text, None

    # Ngăn xếp thay cho đệ quy: bài dán từ nơi khác có thể lồng thẻ rất sâu.
    stack = [(iter(list(root.children)), False, lays_out_children_as_blocks(root), keeps_line_breaks(root, False))]
    while stack:
        nodes, is_block, in_flex, keeps = stack[-1]
        child = next(nodes, None)
        if child is None:
            stack.pop()
            if is_block:
                yield from flush()
        elif isinstance(child, NavigableString):
            if type(child) is NavigableString:  # bỏ chú thích HTML
                line.append(re.sub(r"[^\S\n]+" if keeps else r"\s+", " ", child))
        elif child.name == "br":
            line.append("\n")
        elif child.name == "table" and _is_data_table(child):
            yield from flush()
            yield from _rows(child)
        else:
            is_block = in_flex or starts_new_line(child, child.name in _BLOCK_TAGS)
            if is_block:
                yield from flush()
            stack.append(
                (
                    iter(list(child.children)),
                    is_block,
                    lays_out_children_as_blocks(child),
                    keeps_line_breaks(child, keeps),
                )
            )
    yield from flush()


def _is_data_table(table: Tag) -> bool:
    """Bảng chỉ để dàn trang (lồng nhau, hoặc mỗi hàng một ô và không có hàng đầu) được đọc như đoạn văn."""
    if table.find("table") is not None:
        return False
    return table.find(["thead", "th"]) is not None or any(
        len(row.find_all(["td", "th"])) > 1 for row in table.find_all("tr")
    )


def _rows(table: Tag) -> Iterator[_Block]:
    rows = [row.extract() for row in table.find_all("tr")]
    outside = _flat(strip_invisible(table.get_text(" ")))  # <caption> hoặc chữ nằm ngoài hàng
    if outside:
        yield outside, None
    header = ""
    for row in rows:
        cells = [_flat(" ".join(text for text, _ in _blocks(cell))) for cell in row.find_all(["td", "th"])]
        if not any(cells):
            continue
        text = " | ".join(cells)
        yield text, header
        header = header or text
