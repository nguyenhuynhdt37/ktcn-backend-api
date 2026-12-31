"""Thuật ngữ thống nhất trong bản dịch tiếng Anh."""

import json
from types import SimpleNamespace

import pytest

from app.modules.translation import service as service_module
from app.modules.translation.glossary import COLLEGE, INSTITUTE, fix_unit_name, glossary_note
from app.modules.translation.service import TranslationService

TRUONG = "Trường Kỹ thuật và Công nghệ"


def test_note_lists_only_terms_in_source():
    note = glossary_note(f"ThS Nguyễn Bá Uy, {TRUONG}", "en")
    assert f"{TRUONG} -> {COLLEGE}" in note
    assert "ThS -> MSc" in note
    assert "Vice Rector" not in note
    assert "giữ nguyên dấu" in note


def test_note_finds_terms_split_by_html_and_entities():
    assert COLLEGE in glossary_note("<p>Trường <strong>Kỹ thuật&nbsp;&amp;\nCông nghệ</strong></p>", "en")
    assert "TS -> Dr." in glossary_note("<td>Họ tên</td><td>TS</td><td>Minh</td>", "en")


def test_longer_term_wins_over_the_term_inside_it():
    note = glossary_note("PGS.TS Nguyễn Tiến Dũng, Phó Hiệu trưởng", "en")
    assert "PGS.TS -> Assoc. Prof. Dr." in note and "Phó Hiệu trưởng -> Vice Rector" in note
    assert "- TS ->" not in note and "- GS.TS ->" not in note and "- Hiệu trưởng ->" not in note
    both = glossary_note("PGS.TS An và TS Bình", "en")
    assert "- PGS.TS ->" in both and "- TS ->" in both


def test_note_does_not_match_inside_words():
    assert "Dr." not in glossary_note("Dịch vụ ITS và SMARTS", "en")


def test_note_is_english_only():
    assert glossary_note(TRUONG, "ja") == ""


@pytest.mark.parametrize(
    ("source", "answer", "expected"),
    [
        (TRUONG, "Faculty of Engineering and Technology", COLLEGE),
        (TRUONG, "the School of Engineering &amp; Technology's day", f"the {COLLEGE}'s day"),
        ("Viện Kỹ thuật và Công nghệ", "Institute of Technology and Engineering", INSTITUTE),
        (TRUONG.upper(), "SCHOOL OF ENGINEERING AND TECHNOLOGY", COLLEGE.upper()),
    ],
)
def test_wrong_unit_name_is_fixed(source, answer, expected):
    assert fix_unit_name(source, answer, "en") == expected


@pytest.mark.parametrize(
    "source",
    [
        "Viện Kỹ thuật và Công nghệ đổi tên thành Trường Kỹ thuật và Công nghệ",
        "Trường Kỹ thuật và Công nghệ và Khoa Kỹ thuật và Công nghệ, Đại học Quy Nhơn",
        "Trường Kỹ thuật và Công nghệ (School of Engineering and Technology)",
        "Đại học Bách khoa",
    ],
)
def test_ambiguous_source_is_left_alone(source):
    answer = "Institute of Engineering and Technology, Faculty of Engineering and Technology"
    assert fix_unit_name(source, answer, "en") == answer


@pytest.fixture
def translator(monkeypatch):
    svc = TranslationService()
    svc.calls, svc.saved, svc.answers = [], [], []

    async def ask(prompt, instruction, target, actor):
        svc.calls.append(instruction)
        return svc.answers.pop(0)

    async def no_cache(*args):
        return None

    async def save(text, lang, translated, context=None, scope=""):
        svc.saved.append(translated)

    async def target(task):
        return SimpleNamespace(cache_scope="x")

    monkeypatch.setattr(svc, "_ask", ask)
    monkeypatch.setattr(svc, "_get_cache", no_cache)
    monkeypatch.setattr(svc, "_set_cache", save)
    monkeypatch.setattr(service_module, "resolve_target", target)
    return svc


@pytest.mark.asyncio
async def test_text_and_html_use_and_save_official_name(translator):
    translator.answers = ["School of Engineering and Technology", "<p>Faculty of Engineering and Technology</p>"]
    text = await translator.translate_text(TRUONG, ["en"])
    page = await translator.translate_html(f"<p>{TRUONG}</p>", ["en"])
    assert (text["en"], page["en"]) == (COLLEGE, f"<p>{COLLEGE}</p>")
    assert translator.saved == [COLLEGE, f"<p>{COLLEGE}</p>"]
    assert all(COLLEGE in call for call in translator.calls)


@pytest.mark.asyncio
async def test_batch_fixes_each_item_by_its_own_source(translator):
    wrong = "School of Engineering and Technology"
    translator.answers = [json.dumps([wrong, wrong])]
    result = await translator.translate_batch([TRUONG, "Viện Kỹ thuật và Công nghệ"], ["en"])
    assert [item["en"] for item in result] == [COLLEGE, INSTITUTE]


@pytest.mark.asyncio
async def test_batch_fallback_keeps_glossary(translator):
    translator.answers = ["không phải JSON", "School of Engineering and Technology", "Vice President"]
    result = await translator.translate_batch([TRUONG, "Phó Hiệu trưởng"], ["en"])
    assert result[0]["en"] == COLLEGE
    assert "Vice Rector" in translator.calls[2]
    assert COLLEGE not in translator.calls[2]
