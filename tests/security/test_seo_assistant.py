"""Trợ lý SEO: liên kết nội bộ mở được, lỗi AI được báo, tên miền xem trước đúng."""

import json
import uuid
from types import SimpleNamespace

import pytest

from app.core.exceptions import AppException
from app.modules.article import seo_service as article_seo
from app.modules.article.schemas.admin import (
    ArticleGenerateByIdeaRequest,
    ArticleSEOAnalyzeRequest,
    ArticleSEORewriteRequest,
    ArticleSummaryRequest,
)
from app.modules.department import seo_service as department_seo
from app.modules.department.schemas.admin import DepartmentSEOAnalyzeRequest
from app.shared.ai.errors import AICallError

pytestmark = pytest.mark.asyncio
USER = SimpleNamespace(id=uuid.uuid4(), username="bien_tap", is_admin=True)


class Rows:
    def __init__(self, rows):
        self.rows = rows

    def all(self):
        return self.rows

    def scalar_one_or_none(self):
        return self.rows[0][0] if self.rows else None

    def first(self):
        return self.rows[0] if self.rows else None


class FakeDB:
    """Trả dữ liệu theo bảng được hỏi. `languages` là các ngôn ngữ đang bật."""

    def __init__(self, languages=("vi", "en"), broken=False):
        self.languages, self.broken = languages, broken

    async def execute(self, statement):
        if self.broken:
            raise RuntimeError("mất kết nối")
        sql = str(statement)
        params = statement.compile().params
        if "FROM languages" in sql:
            code = next((v for v in params.values() if isinstance(v, str)), None)
            if code is None:
                return Rows([(uuid.uuid4(), "vi")])
            return Rows([(uuid.uuid4(), code)] if code in self.languages else [])
        if "category_translations" in sql:
            return Rows([("Tuyển sinh", "tuyen-sinh")])
        if "tag_translations" in sql:
            return Rows([("Học bổng", "hoc-bong")])
        if "department_translations" in sql:
            rows = [
                ("Khoa Điện", "khoa-dien", "faculty"),
                ("Bộ môn Toán", "bo-mon-toan", "department"),
                ("Ban lãnh đạo Trường", "ban-lanh-dao-vien", "department"),
            ]
            return Rows([r if "unit_type" in sql.split("FROM")[0] else r[:2] for r in rows])
        if "FROM staffs" in sql:
            return Rows([("Trần Thị Thử", "tran-thi-thu")])
        return Rows([])


def urls(targets):
    return {t["name"]: t["url"] for t in targets}


@pytest.mark.parametrize("module", [article_seo, department_seo])
async def test_internal_links_use_real_public_pages(module):
    vi = urls(await module.seo_service._get_internal_link_targets(FakeDB(), "vi"))
    assert vi["Tuyển sinh"] == "/vi/tim-kiem?category_slug=tuyen-sinh"
    assert vi["Khoa Điện"] == "/vi/khoa/khoa-dien"
    assert vi["Bộ môn Toán"] == "/vi/bo-mon/bo-mon-toan"
    assert vi["Ban lãnh đạo Trường"] == "/vi/gioi-thieu/can-bo"
    assert vi["Trần Thị Thử"] == "/vi/nhan-su/tran-thi-thu"
    en = urls(await module.seo_service._get_internal_link_targets(FakeDB(), "en"))
    assert en["Tuyển sinh"] == "/en/search?category_slug=tuyen-sinh"
    assert en["Khoa Điện"] == "/en/faculties/khoa-dien"
    assert en["Trần Thị Thử"] == "/en/staffs/tran-thi-thu"


async def test_tag_links_open_the_search_page():
    targets = urls(await article_seo.seo_service._get_internal_link_targets(FakeDB(), "vi"))
    assert targets["Học bổng"] == "/vi/tim-kiem?tag_slug=hoc-bong"


async def test_links_follow_the_language_the_slugs_come_from():
    targets = urls(
        await article_seo.seo_service._get_internal_link_targets(FakeDB(languages=("vi",)), "en")
    )
    assert targets["Khoa Điện"] == "/vi/khoa/khoa-dien"


@pytest.mark.parametrize("module", [article_seo, department_seo])
@pytest.mark.parametrize("lang", ["vi", "en"])
async def test_backup_links_are_public_pages_too(module, lang):
    targets = await module.seo_service._get_internal_link_targets(FakeDB(broken=True), lang)
    assert targets
    assert all(t["url"].startswith(f"/{lang}") and "/portal/" not in t["url"] for t in targets)


@pytest.fixture
def ai(monkeypatch):
    state = SimpleNamespace(result="")

    class FakeAI:
        async def generate_text(self, **_):
            if isinstance(state.result, Exception):
                raise state.result
            return state.result

    for module in (article_seo, department_seo):
        monkeypatch.setattr(module, "get_ai_service", lambda: FakeAI())
    return state


CALLS = {
    "rewrite": lambda: article_seo.seo_service.rewrite_article(
        FakeDB(), ArticleSEORewriteRequest(content="<p>Bài gốc</p>"), USER
    ),
    "summarize": lambda: article_seo.seo_service.summarize_article(
        None, ArticleSummaryRequest(content="<p>Bài gốc</p>"), USER
    ),
    "idea": lambda: article_seo.seo_service.generate_by_idea(
        None, ArticleGenerateByIdeaRequest(idea="Ngày hội việc làm"), USER
    ),
}


@pytest.mark.parametrize("name", CALLS)
@pytest.mark.parametrize("kind", ["quota", "network"])
async def test_ai_failure_is_reported_instead_of_returning_the_input(ai, name, kind):
    ai.result = AICallError(kind, detail="HTTP 429: chi-tiet-noi-bo")
    with pytest.raises(AppException) as caught:
        await CALLS[name]()
    # 502/504 có thể bị máy chủ trung gian thay bằng trang lỗi riêng, làm mất thông báo.
    assert caught.value.status_code == 503
    assert ai.result.message in caught.value.message
    assert "chi-tiet-noi-bo" not in caught.value.message


@pytest.mark.parametrize(
    "name,reply",
    [
        ("idea", "không phải JSON"),
        ("idea", "[]"),
        ("idea", '{"title": "T", "content": ""}'),
        ("rewrite", "<script>alert(1)</script>"),
        ("summarize", "<b></b>"),
    ],
)
async def test_unusable_answers_are_reported(ai, name, reply):
    ai.result = reply
    with pytest.raises(AppException):
        await CALLS[name]()


def analyse(module):
    if module is article_seo:
        return module.seo_service.analyze_article(
            FakeDB(), uuid.uuid4(),
            ArticleSEOAnalyzeRequest(title="Tuyển sinh", content="<p>x</p>", excerpt="e", slug="tuyen-sinh-2026"),
            USER,
        )
    return module.seo_service.analyze_department_seo(
        FakeDB(), uuid.uuid4(), DepartmentSEOAnalyzeRequest(name="Khoa Điện", description="d", slug="khoa-dien"), USER
    )


@pytest.mark.parametrize("module", [article_seo, department_seo])
@pytest.mark.parametrize("result", [AICallError("quota"), "không phải JSON"])
async def test_analysis_keeps_the_score_but_says_the_ai_failed(ai, module, result):
    ai.result = result
    response = await analyse(module)
    assert response.issues and response.google_preview.title
    assert response.ai_error
    if isinstance(result, AICallError):
        assert result.message in response.ai_error
    # Không đưa lại chữ của người soạn như thể AI gợi ý.
    assert response.suggestions == [] and response.focus_keywords == []
    assert response.generated_seo_title == "" and response.generated_meta_description == ""


@pytest.mark.parametrize("module", [article_seo, department_seo])
async def test_successful_analysis_has_no_error(ai, module):
    ai.result = json.dumps({"suggestions": ["Thêm ảnh"], "generated_seo_title": "T", "internal_links": [
        {"anchor_text": "Khoa Điện", "url": "/vi/khoa/khoa-dien", "reason": "r"}]})
    response = await analyse(module)
    assert response.ai_error is None and response.suggestions == ["Thêm ảnh"]
    assert [link.url for link in response.internal_links] == ["/vi/khoa/khoa-dien"]


async def test_google_preview_shows_the_real_address(ai):
    ai.result = "{}"
    assert (await analyse(article_seo)).google_preview.url == "https://ktcn.itup.io.vn/vi/tuyen-sinh-2026"
    assert (await analyse(department_seo)).google_preview.url == "https://ktcn.itup.io.vn/vi/khoa/khoa-dien"


async def test_full_address_of_the_school_site_counts_as_internal(ai):
    ai.result = "{}"
    response = await article_seo.seo_service.analyze_article(
        FakeDB(), uuid.uuid4(),
        ArticleSEOAnalyzeRequest(
            title="T", content='<p><a href="https://ktcn.itup.io.vn/vi/khoa/khoa-dien">Khoa</a></p>'
        ),
        USER,
    )
    assert "missing_internal_link" not in {issue.type for issue in response.issues}


async def test_department_analysis_reads_the_introduction(ai):
    ai.result = "{}"
    intro = "<p>Khoa Điện đào tạo kỹ sư.</p><h2>Lịch sử hình thành</h2><p>" + "điện " * 220 + "</p>"
    response = await department_seo.seo_service.analyze_department_seo(
        FakeDB(), uuid.uuid4(),
        DepartmentSEOAnalyzeRequest(
            name="Khoa Điện", description=intro, mission="", vision="", history="", research_overview="",
            slug="khoa-dien", focus_keyword="Khoa Điện",
        ),
        USER,
    )
    found = {issue.type for issue in response.issues}
    assert not found & {"empty_content", "content_too_short", "missing_h2", "keyword_not_found"}
    assert response.google_preview.description.startswith("Khoa Điện đào tạo kỹ sư.")
    assert "<" not in response.google_preview.description


async def test_text_of_neighbouring_blocks_is_not_glued_together():
    html = "<p>Khoa Điện.</p><h3>Lịch sử</h3><ul><li>Năm 2000</li><li>Năm 2020</li></ul><p>Hết&nbsp;bài</p>"
    result = department_seo.seo_service._preprocess_content([html])
    assert result["clean_text"] == "Khoa Điện. Lịch sử Năm 2000 Năm 2020 Hết bài"
    assert result["headings"] == ["H3: Lịch sử"]
