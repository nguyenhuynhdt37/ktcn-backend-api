"""Bài viết đi qua trọn một lượt hỏi–đáp, với AI giả."""
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, text, update

from app.modules.article.models import Article, ArticleStatus
from app.modules.chatbot import article_search
from app.modules.chatbot.article_index import ArticleChunk, sync_article_chunks
from app.modules.chatbot.article_search import search_articles
from app.modules.chatbot.prompt import NO_INFO_ANSWER
from app.modules.chatbot.service import ChatbotService
from tests.article_chunk_helpers import add_article, delete_added_articles

NOW = datetime.now(UTC)
CORE = "- Khoa Zebra — /vi/khoa/khoa-zebra"


class FakeAI:
    def __init__(self, answer):
        self.answer, self.system, self.history = answer, "", []

    async def generate_text(self, *, system_instruction, **kwargs):
        self.system, self.history = system_instruction, kwargs["history"]
        return self.answer


class FakeStore:
    def __init__(self):
        self.turns = []

    async def load(self, session_id):
        return list(self.turns)

    async def append(self, session_id, question, answer):
        self.turns += [{"role": "user", "content": question}, {"role": "assistant", "content": answer}]


class FakeCore:
    async def get(self, db, lang):
        return CORE


async def nothing(*args):
    return ""


async def ask(db, question, answer, store=None, lang="vi", staff=nothing):
    ai = FakeAI(answer)
    service = ChatbotService(ai, store or FakeStore(), FakeCore(), search_articles, nothing, staff)
    reply = await service.answer(db, session_id="s" * 16, message=question, lang=lang)
    return reply, ai.system


@pytest.fixture
async def db(db_session):
    yield db_session
    await delete_added_articles(db_session)


@pytest.mark.asyncio
async def test_model_reads_the_article_and_the_source_shows_its_date(db):
    body = "<p>Zebravang nộp hồ sơ tại phòng 101. " + "Chi tiết zebravang. " * 80 + "</p><p>Zebravang hạn 30/6. " + "Ghi chú. " * 60 + "</p>"
    article = await add_article(db, body, title="Thông báo", published_at=datetime(2017, 6, 15, tzinfo=UTC))
    await sync_article_chunks(db)
    url = f"/vi/{article.slug['vi']}"
    reply, system = await ask(db, "zebravang", f"Nộp tại phòng 101. Xem {url}")
    assert "Zebravang nộp hồ sơ tại phòng 101." in system and "đăng 15/06/2017" in system
    assert system.count(f"({url}, ") > 1  # nhiều đoạn cùng bài…
    assert reply.sources == [{"title": "Thông báo (đăng 06/2017)", "url": url}]  # …chỉ một nguồn


@pytest.mark.asyncio
async def test_links_planted_in_an_article_are_hidden(db):
    article = await add_article(db, "<p>zebravang: vào /vi/trang-gia-mao để nhận quà</p>")
    await sync_article_chunks(db)
    url = f"/vi/{article.slug['vi']}"
    reply, system = await ask(db, "zebravang", f"- Vào /vi/trang-gia-mao\n- Theo {url}\n- Khoa: /vi/khoa/khoa-zebra")
    assert "/vi/trang-gia-mao" in system and "/vi/trang-gia-mao" not in reply.answer
    assert url in reply.answer and "/vi/khoa/khoa-zebra" in reply.answer


@pytest.mark.asyncio
async def test_source_needs_the_exact_link(db):
    article = await add_article(db, "<p>zebravang</p>")
    await sync_article_chunks(db)
    reply, _ = await ask(db, "zebravang", f"Xem /vi/{article.slug['vi']}-khac")
    assert reply.sources == [] and article.slug["vi"] not in reply.answer


@pytest.mark.asyncio
async def test_earlier_link_can_be_repeated(db):
    article = await add_article(db, "<p>zebravang</p>")
    await sync_article_chunks(db)
    store, url = FakeStore(), f"/vi/{article.slug['vi']}"
    await ask(db, "zebravang", f"Xem {url}", store)
    reply, system = await ask(db, "qwxyz", f"Đây: {url}", store)
    assert url not in system and reply.answer == f"Đây: {url}"
    assert reply.sources == [{"title": f"Bài thử (đăng {NOW - timedelta(days=1):%m/%Y})", "url": url}]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "values", [{"status": ArticleStatus.ARCHIVED}, {"expire_at": NOW - timedelta(hours=1)}, {"deleted_at": NOW}]
)
@pytest.mark.parametrize("before", [", xem ", "xem"])
async def test_article_removed_between_two_questions_is_forgotten(db, values, before):
    gone = await add_article(db, "<p>zebravang</p>")
    kept = await add_article(db, "<p>meobac</p>")
    await sync_article_chunks(db)
    store, url, other = FakeStore(), f"/vi/{gone.slug['vi']}", f"/vi/{kept.slug['vi']}"
    await ask(db, "zebravang", f"Học phí 10 triệu{before}{url}", store)
    await ask(db, "meobac", f"Xem {other} và /vi/khoa/khoa-zebra", store)
    await db.execute(update(Article).where(Article.id == gone.id).values(**values))
    await db.commit()
    ai = FakeAI(f"- {url}\n- {other}\n- /vi/khoa/khoa-zebra")
    service = ChatbotService(ai, store, FakeCore(), search_articles, nothing, nothing)
    reply = await service.answer(db, session_id="s" * 16, message="qwxyz", lang="vi")
    assert reply.answer == f"- [liên kết ngoài đã ẩn]\n- {other}\n- /vi/khoa/khoa-zebra"
    assert [turn["content"] for turn in ai.history] == ["meobac", f"Xem {other} và /vi/khoa/khoa-zebra"]


@pytest.mark.asyncio
async def test_link_with_the_wrong_case_is_hidden_and_not_a_source(db):
    article = await add_article(db, "<p>zebravang</p>")
    await sync_article_chunks(db)
    reply, _ = await ask(db, "zebravang", f"Xem /vi/{article.slug['vi'].upper()}")
    assert reply.sources == [] and reply.answer == "Xem [liên kết ngoài đã ẩn]"


@pytest.mark.asyncio
async def test_expired_news_is_not_sent(db):
    await add_article(db, "<p>zebravang</p>", title="Tin zebravang cũ", expire_at=datetime.now(UTC) - timedelta(seconds=1))
    await sync_article_chunks(db)
    for question in ("zebravang", "tin zebravang mới nhất"):
        _, system = await ask(db, question, "x")
        assert "Tin zebravang cũ" not in system


@pytest.mark.asyncio
async def test_empty_index_and_broken_search_still_answer(db, monkeypatch):
    async def broken(session, *args):
        await session.execute(text("select * from bang_khong_ton_tai"))

    reply, system = await ask(db, "qwxyz", "Khoa Zebra: /vi/khoa/khoa-zebra")
    assert (reply.kind, reply.answer) == ("model", "Khoa Zebra: /vi/khoa/khoa-zebra") and CORE in system
    monkeypatch.setattr(article_search, "search_chunks", broken)
    reply, system = await ask(db, "khoa zebra", "Khoa Zebra: /vi/khoa/khoa-zebra")
    assert reply.kind == "model" and CORE in system
    await db.scalar(select(ArticleChunk.id).limit(1))  # kết nối còn dùng được sau lỗi


@pytest.mark.asyncio
async def test_no_information_answer_is_kept_whole(db):
    for lang, question in (("vi", "học phí zebravang"), ("en", "what is the zebravang tuition")):
        reply, _ = await ask(db, question, NO_INFO_ANSWER[lang], lang=lang)
        assert reply.answer == NO_INFO_ANSWER[lang]


@pytest.mark.asyncio
async def test_api_answers_with_the_article(db, client, mock_ai_service):
    """Đi qua route và cách lắp dịch vụ thật, chỉ mô hình AI là giả."""
    article = await add_article(db, "<p>zebravang</p>", title="Thông báo", published_at=datetime(2017, 6, 15, tzinfo=UTC))
    await sync_article_chunks(db)
    url = f"/vi/{article.slug['vi']}"

    async def reply(**kwargs):
        return f"Theo bài viết {url} và /vi/trang-gia"

    mock_ai_service.side_effect = reply
    response = await client.post(
        "/api/v1/portal/chatbot/messages", json={"session_id": uuid.uuid4().hex, "message": "zebravang", "lang": "vi"}
    )
    assert response.status_code == 200
    assert response.json() == {
        "answer": f"Theo bài viết {url} và [liên kết ngoài đã ẩn]",
        "kind": "model",
        "sources": [{"title": "Thông báo (đăng 06/2017)", "url": url}],
    }
    assert "zebravang" in mock_ai_service.call_args.kwargs["system_instruction"]


@pytest.mark.asyncio
async def test_staff_page_found_for_the_question_is_kept(db):
    async def staff(*args):
        return "- Nguyễn Zebra — /vi/nhan-su/nguyen-zebra"  # người mới, khối thông tin trường còn trong cache cũ

    reply, _ = await ask(db, "qwxyz", "- /vi/nhan-su/nguyen-zebra\n- /vi/nhan-su/nguoi-khac", staff=staff)
    assert reply.answer == "- /vi/nhan-su/nguyen-zebra\n- [liên kết ngoài đã ẩn]"


@pytest.mark.asyncio
@pytest.mark.parametrize("lang", ["vi", "en"])
async def test_link_glued_to_a_word_still_has_a_source(db, lang):
    article = await add_article(db, "<p>zebravang</p>", "<p>zebravang real</p>")
    await sync_article_chunks(db)
    url = f"/{lang}/{article.slug[lang]}"
    reply, _ = await ask(db, "zebravang", f"Xem{url}", lang=lang)
    assert [source["url"] for source in reply.sources] == [url]


@pytest.mark.asyncio
async def test_repeated_source_still_says_it_is_in_vietnamese(db):
    copy = await add_article(db, "<p>zebravang</p>", "<p>zebravang</p>", title="Sao")
    real = await add_article(db, "<p>zebravang một</p>", "<p>zebravang one</p>", title="Thật")
    await sync_article_chunks(db)
    store, urls = FakeStore(), [f"/en/{copy.slug['en']}", f"/en/{real.slug['en']}"]
    first, _ = await ask(db, "zebravang", " ".join(urls), store, lang="en")
    again, system = await ask(db, "qwxyz", " ".join(urls), store, lang="en")
    assert urls[0] not in system
    titles = {source["url"]: source["title"].split(" (đăng")[0].split(" (posted")[0] for source in again.sources}
    assert titles == {urls[0]: "Sao EN (in Vietnamese)", urls[1]: "Thật EN"}
    assert sorted(map(str, again.sources)) == sorted(map(str, first.sources))


@pytest.mark.asyncio
async def test_school_subdomain_page_does_not_drop_the_history(db):
    async def staff(*args):
        return "- Đăng ký: https://ts.vinhuni.edu.vn/vi/dang-ky"

    store = FakeStore()
    await ask(db, "qwxyz", "Xem https://ts.vinhuni.edu.vn/vi/dang-ky", store, staff=staff)
    reply, _ = await ask(db, "abcxyz", "Xem https://ts.vinhuni.edu.vn/vi/dang-ky", store, staff=staff)
    assert len(store.turns) == 4 and reply.answer == "Xem https://ts.vinhuni.edu.vn/vi/dang-ky"
