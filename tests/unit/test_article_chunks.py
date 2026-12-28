import re

import pytest

from app.modules.chatbot.article_chunks import (
    CHUNK_CHARS,
    ROW_CHARS,
    search_words,
    split_article,
)
from app.shared.security.ai_output import visible_text
from app.shared.security.html_sanitizer import sanitize_cms_html


def flat(text: str) -> str:
    return " ".join(text.split())


def test_no_sentence_is_lost_and_order_is_kept():
    sentences = [f"Câu số {i} nói về học phí kỳ {i}." for i in range(200)]
    html = "Mở đầu trần." + "".join(
        f"<div><p>{a} <b>{b}</b></p><ul><li>{c}</li></ul>{d}</div>"
        for a, b, c, d in zip(*[iter(sentences)] * 4)
    )
    joined = flat(" ".join(split_article(html)))
    positions = [joined.index(sentence) for sentence in ["Mở đầu trần.", *sentences]]
    assert positions == sorted(positions)


def test_short_paragraphs_are_never_cut():
    paragraphs = [f"Đoạn {i} " + "chữ " * 90 + f"hết {i}" for i in range(12)]
    chunks = split_article("".join(f"<p>{p}</p>" for p in paragraphs))
    assert len(chunks) > 1
    assert all(len(chunk) <= CHUNK_CHARS for chunk in chunks)
    for paragraph in paragraphs:
        assert sum(paragraph in chunk for chunk in chunks) == 1


@pytest.mark.parametrize("text", ["Một câu vừa phải. " * 200, "từ " * 1500, "x" * 3500])
def test_long_paragraph_is_split_without_losing_text(text):
    chunks = split_article(f"<p>{text}</p>")
    assert all(0 < len(chunk) <= CHUNK_CHARS for chunk in chunks)
    assert re.sub(r"\s", "", "".join(chunks)) == re.sub(r"\s", "", text)


def test_long_paragraph_prefers_line_breaks():
    lines = [f"Dòng {i}: " + "a" * 300 for i in range(6)]
    chunks = split_article("<p>" + "<br/>".join(lines) + "</p>")
    assert all(any(line in chunk for chunk in chunks) for line in lines)


def test_table_rows_stay_whole_and_header_is_repeated():
    rows = [("Ngành", "Mã", "Điểm chuẩn")] + [
        (f"Ngành thứ {i} hệ đại học chính quy", f"752{i:04}", f"{20 + i / 100}") for i in range(80)
    ]
    html = "<table>" + "".join(
        "<tr>" + "".join(f"<td><p>{cell}</p></td>" for cell in row) + "</tr>" for row in rows
    ) + "</table>"
    chunks = split_article(html)
    assert len(chunks) > 1
    assert all(chunk.startswith("Ngành | Mã | Điểm chuẩn\n") for chunk in chunks)
    lines = [line for chunk in chunks for line in chunk.split("\n")[1:]]
    assert lines == [" | ".join(row) for row in rows[1:]]


def test_header_is_not_repeated_after_the_table():
    html = (
        "<table><tr><th>A</th><th>B</th></tr>" + "<tr><td>1</td><td>2</td></tr>" * 90 + "</table>"
        "<p>" + "Sau bảng. " * 90 + "</p>"
    )
    assert not split_article(html)[-1].startswith("A | B")


def test_merged_cells_captions_and_layout_tables():
    html = (
        "<table><caption>Bảng điểm</caption><tr><td rowspan='2'>Khoa</td><td colspan='2'>K1</td></tr>"
        "<tr><td></td><td>K2</td></tr><tr><td></td></tr></table>"
        "<table><tr><td><p>Khung ngoài</p><table><tr><td>x</td><td>y</td></tr></table></td></tr></table>"
    )
    assert split_article(html) == ["Bảng điểm\nKhoa | K1\n | K2\nKhung ngoài\nx | y"]


def test_hidden_text_comments_and_scripts_are_dropped():
    html = (
        "<p>Thấy được</p><p style='display: none'>ẨN1</p><p hidden>ẨN2</p><!-- ẨN3 --><script>ẨN4</script>"
        "<table><tr><td>ô</td><td style='font-size:0'>ẨN5</td></tr></table><p>zero\u200bwidth</p>"
    )
    text = "\n".join(split_article(html))
    assert "ẨN" not in text
    assert "Thấy được" in text and "zerowidth" in text


def test_image_only_article_uses_the_summary():
    assert split_article("<p><img src='/a.png'></p>", "Lịch thi <b>học kỳ 1</b>") == ["Lịch thi học kỳ 1"]
    assert split_article("<p><img src='/a.png'></p>", "") == [""]
    assert split_article("", None) == [""]
    summary = "Tóm tắt dài. " * 200
    assert split_article("<p><img src='/a.png'></p>", summary) == [summary.strip()]


def test_summary_leads_the_first_chunk_unless_already_in_the_body():
    assert split_article("<p>Nội dung.</p>", "Tóm tắt.") == ["Tóm tắt.\nNội dung."]
    assert split_article("<p>Tóm  tắt. Nội dung.</p>", "Tóm tắt.") == ["Tóm tắt. Nội dung."]


def test_search_words_ignore_accents_and_punctuation():
    assert search_words("Học phí 2024!") == ["hoc", "phi", "2024"]
    assert search_words("' & | ! :* <->") == []


def test_summary_found_only_in_a_later_chunk_still_leads():
    html = "<p>" + "Mở bài. " * 130 + "</p><p>Tóm tắt.</p>"
    chunks = split_article(html, "Tóm tắt.")
    assert len(chunks) > 1
    assert chunks[0].startswith("Tóm tắt.")
    assert flat(" ".join(chunks)).count("Mở bài.") == 130


def test_inline_formatting_does_not_split_words_in_table_cells():
    html = (
        "<table><tr><td>Mã <b>748</b>0201</td><td>24<i>,5</i></td></tr>"
        "<tr><td>tuyensinh<span>@</span>truong.vn</td><td><p>Dòng 1</p><p>Dòng 2</p>a<br>b</td></tr></table>"
    )
    assert split_article(html) == ["Mã 7480201 | 24,5\ntuyensinh@truong.vn | Dòng 1 Dòng 2 a b"]


def test_very_deep_html_is_read():
    depth = 20_000
    assert split_article("<div>" * depth + "sâu" + "</div>" * depth + "<p>sau</p>") == ["sâu\nsau"]


def test_long_table_rows_keep_their_header():
    header, row = "Ngành | " + "Mô tả " * 30, "Ngành A | " + "m" * 900
    html = "<table>" + "".join(
        "<tr>" + "".join(f"<td>{cell}</td>" for cell in line.split(" | ")) + "</tr>" for line in (header, row, row)
    ) + "</table>"
    header = flat(header)
    assert len(header) + len(row) > CHUNK_CHARS
    chunks = split_article(html)
    assert chunks[-2:] == [f"{header}\n{row}"] * 2

    huge = html.replace("m" * 900, "từ " * 2000)
    pieces = [chunk for chunk in split_article(huge) if "từ" in chunk]
    assert len(pieces) > 4
    assert all(chunk.startswith(header) and len(chunk) <= ROW_CHARS for chunk in pieces)
    assert sum(chunk.count("từ") for chunk in pieces) == 4000

    big = "".join(f"<tr><td>{c * 1500}</td><td>1</td></tr>" for c in "abc")
    chunks = split_article(f"<table>{big}</table>")
    assert [chunk[0] for chunk in chunks] == ["a", "b", "c"]  # hàng đầu quá dài thì không lặp lại
    assert all(len(chunk) <= ROW_CHARS for chunk in chunks)


@pytest.mark.parametrize("total", [ROW_CHARS - 1, ROW_CHARS, ROW_CHARS + 1])
def test_row_near_the_limit_never_loses_its_header(total):
    row = "x | " + "m" * (total - len("Ngành | Mã\n") - 4)
    html = "<table><tr><td>Ngành</td><td>Mã</td></tr>" + "".join(
        f"<tr><td>{a}</td><td>{b}</td></tr>" for a, b in [row.split(" | ")] * 2
    ) + "</table>"
    chunks = split_article(html)
    assert all(chunk.startswith("Ngành | Mã\n") and len(chunk) <= ROW_CHARS for chunk in chunks)
    assert sum(chunk.count("m") for chunk in chunks) == 2 * row.count("m")
    assert (len(chunks) == 2) == (total <= ROW_CHARS)


@pytest.mark.parametrize(
    "style",
    [
        "color: transparent",
        "color:rgba(0, 0, 0, 0)",
        "color: rgba(0 0 0 / 0%)",
        "color:hsla(0,0%,0%,0.0)",
        "color:#00000000",
        "color:#FFF0 !important",
        "height:0;overflow:hidden",
        "overflow: hidden; max-height: 0px",
        "width:0;overflow-x:hidden",
        "display:block;display:none",
        "display:none!important;display:block",
        "color:red;color:transparent",
        "visibility:collapse",
        "line-height:0;overflow:hidden",
        "height:calc(0px);overflow:hidden",
        "height:1px;overflow:hidden",
        "height:calc(10px - 10px);overflow:hidden",
        "height:calc(1rem - 16px);overflow:hidden",
        "font-size:32px;height:calc(32px - 1em);overflow:hidden",
        "height:calc(50% - 20px);overflow:hidden",
        "height:calc(100% - 100%);overflow:hidden",
        "height:min(0px, 1rem);overflow:hidden",
        "height:calc(1rem + 2px - 1rem - 2px);overflow:hidden",
        "max-height:0.1rem;overflow:hidden",
        "width:1px;overflow:hidden",
        "font-size:1px",
        "font-size:5%",
        "opacity:0.01",
        "color:rgba(0,0,0,0.02)",
        "color:rgb(0 0 0 / 3%)",
        "color:#00000005",
        "color:rgba(0,0,0,.0%)",
        "color:rgba(0,0,0,.5%)",
        "color:rgba(0,0,0,0%)",
    ],
)
def test_invisible_styles_are_dropped(style):
    html = f'<p>trước</p><div style="{style}">ẨN <b>ẨN</b></div><p>sau</p>'
    assert split_article(html) == ["trước\nsau"]
    assert "ẨN" not in visible_text(html)


@pytest.mark.parametrize(
    "style",
    [
        "color:rgba(0,0,0,0.3)",
        "color:rgb(0, 0, 0)",
        "color:#000",
        "color:#00000033",
        "font-size:8px",
        "opacity:0.2",
        "height:1rem;overflow:hidden",
        "height:calc(10px + 10px);overflow:hidden",
        "color:rgba(0,0,0,.5)",
        "color:rgba(0,0,0,50%)",
        "background-color:transparent",
        "font-size:0.9375rem",
        "opacity:0.5",
        "overflow:hidden",
        "height:0",
        "line-height:0",
        "line-height:0;height:20px;overflow:hidden",
        "min-height:0;overflow:hidden",
        "height:10px;overflow:hidden",
        "height:0;min-height:20px;overflow:hidden",
        "display:none;display:block",
    ],
)
def test_faint_or_small_text_is_kept(style):
    html = f'<p style="{style}">thấy</p>'
    assert split_article(html) == ["thấy"]
    assert visible_text(html) == "thấy"


@pytest.mark.parametrize("name", ["hidden", "sr-only", "invisible", "collapse", "opacity-0", "text-transparent"])
def test_hiding_classes_of_the_website_are_dropped(name):
    html = f'<p>trước</p><div class="mt-2 {name}">ẨN <b>ẨN</b></div><p class="my-{name} not_{name}">sau</p>'
    assert split_article(html) == ["trước\nsau"]
    assert "ẨN" not in visible_text(html) and "sau" in visible_text(html)


def test_inline_style_wins_over_a_hiding_class():
    assert split_article('<p class="hidden" style="display:block">thấy</p>') == ["thấy"]


@pytest.mark.parametrize(
    ("hide", "show", "still_hidden"),
    [
        ("color:transparent", "color:#333", "color:inherit"),
        ("font-size:0", "font-size:1rem", "font-size:2em"),
    ],
)
def test_children_can_undo_inherited_hiding_only(hide, show, still_hidden):
    html = (
        f'<div style="{hide}">ẨN1 <span style="{show}">thấy <i>rõ</i></span>'
        f'<span style="{still_hidden}">ẨN2</span></div>'
    )
    assert split_article(html) == ["thấy rõ"]
    assert visible_text(html).split() == ["thấy", "rõ"]
    assert split_article(f'<div style="display:none">ẨN<span style="{show};display:block">ẨN</span></div>') == [""]


def test_display_block_does_not_reveal_sr_only():
    html = '<p class="sr-only" style="display:block">ẨN</p><p>sau</p>'
    assert split_article(html) == ["sau"]
    assert visible_text(html) == "sau"


@pytest.mark.parametrize("tag", ["video", "audio", "iframe", "noscript", "object", "canvas"])
def test_fallback_text_is_dropped(tag):
    html = f"<p>trước <{tag} src='/a'>ẨN <b>ẨN</b></{tag}> giữa</p><p>sau</p>"
    assert split_article(html) == ["trước giữa\nsau"]
    assert visible_text(html).split() == ["trước", "giữa", "sau"]


@pytest.mark.parametrize("child", ["line-height:1.5", "height:20px", "min-height:1rem"])
def test_child_with_its_own_height_shows_inside_a_zero_line_height_box(child):
    html = f'<div style="line-height:0;overflow:hidden">ẨN<p style="{child}">thấy</p><p>ẨN</p></div>'
    assert split_article(html) == ["thấy"]


@pytest.mark.parametrize(
    ("hide", "fake"),
    [
        # Website bỏ các khai báo này, hoặc trình duyệt không hiểu, nên chữ vẫn ẩn.
        ("font-size:0px", "font-size:medium"),
        ("font-size:0px", "font-size:1 6px"),
        ("font-size:0px", "font-size:16PX"),
        ("font-size:0px", "font-size:1REM"),
        ("line-height:0;overflow:hidden", "height:20px"),
        ("font-size:0px", "font-size:2em"),
        ("color:transparent", "color:notacolor"),
        ("color:transparent", "color:rgb(1)"),
        ("color:transparent", "color:rgba(0,0,0,1.2.3)"),
        ("color:transparent", "color:rgb(0 0 0 / .)"),
        ("color:transparent", "color:var(--x)"),
        ("line-height:0;overflow:hidden", "line-height:foo"),
        ("line-height:0;overflow:hidden", "min-height:50%"),
    ],
)
def test_child_style_the_website_ignores_does_not_reveal_text(hide, fake):
    html = f'<p>trước</p><div style="{hide}">ẨN<span style="{fake}">ẨN</span></div>'
    for source in (html, sanitize_cms_html(html)):
        assert split_article(source) == ["trước"]
        assert visible_text(source) == "trước"
    same = f'<p>trước</p><p style="{hide};{fake}">ẨN</p>'
    if fake not in {"font-size:2em", "height:20px"}:
        assert split_article(same) == ["trước"]


@pytest.mark.parametrize("size", ["1rem", "16px", "12pt"])
def test_child_with_an_accepted_font_size_is_shown(size):
    html = sanitize_cms_html(f'<div style="font-size:0px">ẨN<span style="font-size:{size}">thấy</span></div>')
    assert split_article(html) == ["thấy"]
    assert visible_text(html) == "thấy"


def test_property_names_are_matched_like_the_website_does():
    assert split_article('<p>trước</p><div style="font-size:0">ẨN<b style="FONT-SIZE:16px">ẨN</b></div>') == ["trước"]
    assert split_article('<p>trước</p><p style="DISPLAY:NONE">ẨN</p>') == ["trước"]
    assert split_article('<div style="color:transparent">ẨN<b style="color:RED">thấy</b></div>') == ["thấy"]


@pytest.mark.parametrize(
    ("style", "shown"),
    [
        ("height:20px", False),
        ("height:20px;float:left;float:none", False),
        ("height:20px;display:inline-block", True),
        ("line-height:1.5", True),
    ],
)
def test_height_only_counts_for_boxes_inside_a_zero_line_height_box(style, shown):
    html = f'<p>trước</p><div style="line-height:0;overflow:hidden"><span style="{style}">chữ</span></div>'
    assert split_article(html) == ["trước\nchữ" if shown else "trước"]


@pytest.mark.parametrize("fake", ["display:contents", "display:foo", "display:/**/none"])
def test_display_values_the_website_drops_do_not_reveal_text(fake):
    assert split_article(f'<p>trước</p><p class="hidden" style="{fake}">ẨN</p>') == ["trước"]
    assert split_article(f'<p>trước</p><p style="display:none;{fake}">ẨN</p>') == ["trước"]


def test_zero_size_hides_boxes_but_not_inline_text():
    zero = "height:0;overflow:hidden"
    assert split_article(f'<p>Mã <span style="{zero}">7480201</span></p>') == ["Mã 7480201"]
    assert split_article(f'<p>Mã <span style="{zero};display:inline">7480201</span></p>') == ["Mã 7480201"]
    assert split_article(f'<p class="mt-2">Mã <span class="font-bold" style="{zero};float:none">7480201</span></p>') == [
        "Mã 7480201"
    ]
    assert split_article(f'<p>Mã <b style="{zero};float:left;float:none">7480201</b></p>') == ["Mã 7480201"]
    for box in (
        f'<span style="{zero};float:none;float:left">ẨN</span>',
        f'<span class="inline-block" style="{zero}">ẨN</span>',
        f'<span class="absolute" style="{zero}">ẨN</span>',
        f'<div style="{zero}">ẨN</div>',
        f'<span style="{zero};display:inline-block">ẨN</span>',
        f'<span style="{zero};display:block">ẨN</span>',
        f'<span style="{zero};float:left">ẨN</span>',
        f'<div style="display:flex"><span style="{zero}">ẨN</span></div>',
        f'<div class="flex"><span style="{zero}">ẨN</span></div>',
    ):
        assert split_article(f"<p>trước</p>{box}") == ["trước"]


@pytest.mark.parametrize("size", [CHUNK_CHARS - 1, CHUNK_CHARS, CHUNK_CHARS + 1, 1500])
def test_long_header_is_repeated_when_it_fits(size):
    header = "h" * (size - 4) + " | B"
    rows = [f"{i:03} | " + "m" * 200 for i in range(12)]
    html = "<table>" + "".join(
        "<tr>" + "".join(f"<td>{cell}</td>" for cell in line.split(" | ")) + "</tr>" for line in [header, *rows]
    ) + "</table>"
    chunks = split_article(html)
    assert len(chunks) > 1
    assert all(chunk.startswith(header + "\n") and len(chunk) <= ROW_CHARS for chunk in chunks)
    assert [line for chunk in chunks for line in chunk.split("\n")[1:]] == rows


def test_short_rows_after_an_oversized_row_get_their_header_back():
    header = "h" * 1096 + " | B"
    rows = ["dài | " + "m" * 1000, "ngắn 1 | 1", "ngắn 2 | 2", "dài | " + "n" * 1000, "ngắn 3 | 3"]
    html = "<table>" + "".join(
        "<tr>" + "".join(f"<td>{cell}</td>" for cell in line.split(" | ")) + "</tr>" for line in [header, *rows]
    ) + "</table>"
    chunks = split_article(html)
    for chunk in chunks:
        assert len(chunk) <= ROW_CHARS
        assert "ngắn" not in chunk or chunk.startswith(header + "\n")
    assert [line for chunk in chunks for line in chunk.split("\n") if line != header] == rows


@pytest.mark.parametrize(
    "html",
    [
        # Các trường hợp tìm ra khi đối chiếu với trình duyệt thật.
        '<div style="max-width:0"><div style="overflow-x:hidden">ẨN</div></div>',
        '<div style="width:0"><p style="overflow:hidden">ẨN</p></div>',
        '<p style="overflow:hidden"><b style="display:flex;line-height:0%">ẨN</b></p>',
        '<div style="overflow:hidden"><div style="max-height:0">ẨN</div></div>',
        '<div style="line-height:0"><div style="overflow:hidden">ẨN</div></div>',
    ],
)
def test_hiding_split_between_parent_and_child(html):
    assert split_article(f"<p>trước</p>{html}") == ["trước"]


def test_child_with_its_own_width_is_shown_inside_a_zero_width_box():
    html = '<div style="width:0"><div style="width:100px;overflow:hidden">thấy</div>cũng thấy</div>'
    assert split_article(html) == ["thấy\ncũng thấy"]


def test_style_of_a_wide_parent_is_read_once(monkeypatch):
    from app.shared.security import ai_output

    calls = []
    read = ai_output._css
    monkeypatch.setattr(ai_output, "_css", lambda tag: calls.append(tag) or read(tag))
    visible_text('<p style="color:red">' + "<b style='height:0;overflow:hidden'>x</b>" * 50 + "</p>")
    assert len(calls) == 51


@pytest.mark.parametrize(
    "box",
    [
        '<div class="overflow-hidden" style="height:0">ẨN</div>',
        '<div class="overflow-x-auto" style="max-height:0">ẨN</div>',
        '<div class="truncate h-px">ẨN</div>',
        '<div class="line-clamp-2" style="max-width:0">ẨN</div>',
        '<div class="h-1" style="overflow:hidden">ẨN</div>',
        '<div class="size-0 overflow-hidden">ẨN</div>',
        '<div class="max-w-0 overflow-hidden">ẨN</div>',
        '<pre style="height:0">ẨN</pre>',
        '<div class="flex" style="height:0"><p class="overflow-hidden">ẨN</p></div>',
        '<table style="height:0"><tr><td>ẨN</td></tr></table>',
    ],
)
def test_website_classes_and_scrolling_tags_clip_text(box):
    assert split_article(f"<p>trước</p>{box}") == ["trước"]
    assert visible_text(f"<p>trước</p>{box}") == "trước"


def test_inline_overflow_wins_over_the_class():
    assert split_article('<div class="overflow-hidden" style="height:0;overflow:visible">thấy</div>') == ["thấy"]


def test_zero_height_never_hides_table_rows_or_cells():
    row = '<tr style="height:0"><td style="height:0;overflow:hidden;width:0">Ngành</td><td style="width:0">Mã</td></tr>'
    assert split_article(f"<table>{row}</table>") == ["Ngành | Mã"]


def test_words_on_separate_lines_are_not_joined():
    for html in (
        '<span style="display:block">Năm</span><span style="display:block">2024</span>',
        '<span class="block">Năm</span><b class="block">2024</b>',
        '<div style="display:flex"><span>Năm</span><span>2024</span></div>',
        '<div class="grid"><span>Năm</span><span>2024</span></div>',
    ):
        assert split_article(html) == ["Năm\n2024"]
        assert split_article(f"<table><tr><td>{html}</td><td>x</td></tr></table>") == ["Năm 2024 | x"]
    assert split_article('<b class="font-bold">748</b><span style="color:red">0201</span>') == ["7480201"]
    assert split_article('<p><b style="display:inline-block">748</b><i style="display:inline">0201</i></p>') == ["7480201"]


@pytest.mark.parametrize(
    ("parent", "child", "shown"),
    [
        ("height:0", "height:100%;overflow:hidden", False),
        ("height:0", "max-height:50%;overflow:hidden", False),
        ("height:0", "height:calc(100%);overflow:hidden", False),
        ("height:0", "height:calc(100%);min-height:1rem;overflow:hidden", True),
        ("height:0", "height:100%;min-height:1rem;overflow:hidden", True),
        ("height:0", "height:20px;overflow:hidden", True),
        ("height:0", "overflow:hidden", True),
        ("height:200px", "height:100%;overflow:hidden", True),
    ],
)
def test_percent_height_follows_the_parent(parent, child, shown):
    html = f'<p>trước</p><div style="{parent}"><div style="{child}">chữ</div></div>'
    assert split_article(html) == ["trước\nchữ" if shown else "trước"]
    nested = f'<p>trước</p><div style="{parent}"><div style="height:100%"><div style="{child}">chữ</div></div></div>'
    assert split_article(nested) == ["trước\nchữ" if shown else "trước"]


@pytest.mark.parametrize("head", ["<thead><tr><td>Năm 2026</td></tr></thead>", "<tr><th>Năm 2026</th></tr>"])
def test_one_column_table_with_a_header_repeats_it(head):
    rows = "".join(f"<tr><td>Ngành số {i} đào tạo chính quy</td></tr>" for i in range(80))
    chunks = split_article(f"<table>{head}{rows}</table>")
    assert len(chunks) > 1
    assert all(chunk.startswith("Năm 2026\n") for chunk in chunks)
    assert not split_article(f"<table>{rows}</table>")[1].startswith("Ngành số 0 ")


@pytest.mark.parametrize(
    ("size", "shown"),
    [("height:1em", False), ("max-height:2em", False), ("width:1em", False), ("line-height:1.5em", False), ("height:1rem", True)],
)
def test_em_sizes_follow_the_font_size_of_the_box(size, shown):
    html = f'<p>trước</p><div style="font-size:0px;{size};overflow:hidden">ẨN<b style="font-size:16px">chữ</b></div>'
    assert split_article(html) == ["trước\nchữ" if shown else "trước"]


def test_width_relative_to_the_page_is_not_zero():
    assert split_article('<div style="width:calc(100% - 20px);overflow:hidden">thấy</div>') == ["thấy"]


def test_line_breaks_shown_on_the_page_are_kept():
    lines = [f"Thứ {i}: " + "tiết " * 40 + "hết" for i in range(12)]
    source = "\n".join(lines)
    for html in (
        f"<pre>{source}</pre>",
        f'<p style="white-space:pre-line">{source}</p>',
        f'<div class="whitespace-pre-wrap"><span>{source}</span></div>',
    ):
        chunks = split_article(html)
        assert len(chunks) > 1
        assert "\n".join(chunks).split("\n") == lines
    assert split_article("<p>một\nhai</p>") == ["một hai"]
    assert split_article('<pre style="white-space:normal">một\nhai</pre>') == ["một hai"]
