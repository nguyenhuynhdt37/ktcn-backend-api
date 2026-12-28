"""Điều phối một lượt hỏi–đáp của chatbot."""
import re
import secrets
from collections.abc import Collection
from dataclasses import dataclass, field
from typing import Awaitable, Callable, Literal

from loguru import logger

from app.core.config import settings
from app.modules.chatbot.article_search import public_articles
from app.modules.chatbot.faq import detect_faq, faq_answer
from app.modules.chatbot.guard import check_message, detect_lang
from app.modules.chatbot.knowledge import match_staff_for_question
from app.modules.chatbot.output_guard import (
    FIXED_PAGES,
    UNSAFE_ANSWER,
    pages_in,
    sanitize_answer,
)
from app.modules.chatbot.prompt import (
    ERROR_ANSWER,
    NO_INFO_ANSWER,
    REFUSAL_ANSWER,
    ArticleSnippet,
    build_system_instruction,
)

ReplyKind = Literal["faq", "refusal", "model", "error"]


_ARTICLE_PAGE = re.compile(r"/(?:vi|en)/[^/?]+")


@dataclass
class ChatReply:
    answer: str
    kind: ReplyKind
    sources: list[dict[str, str]] = field(default_factory=list)


def _answered_pages(history: list[dict[str, str]]) -> set[str]:
    return {page for turn in history if turn["role"] == "assistant" for page in pages_in(turn["content"])}


def _sources(answer: str, articles: list[ArticleSnippet], lang: str) -> list[dict[str, str]]:
    """Các bài được dẫn link trong câu trả lời, mỗi bài một lần, kèm tháng đăng do backend ghi."""
    cited, posted = pages_in(answer), "đăng" if lang == "vi" else "posted"
    titles = {
        article.url: f"{article.title} ({posted} {article.published[3:]})" if article.published else article.title
        for article in articles
        if article.url in cited
    }
    return [{"title": title, "url": url} for url, title in titles.items()]


class ChatbotService:
    def __init__(
        self,
        ai,
        session_store,
        knowledge_cache,
        article_search: Callable[..., Awaitable[list[ArticleSnippet]]],
        contact_provider: Callable[..., Awaitable[str | None]],
        staff_matcher: Callable[..., Awaitable[str]] | None = None,
        public_articles: Callable[..., Awaitable[list[ArticleSnippet]]] = public_articles,
    ) -> None:
        self._ai = ai
        self._store = session_store
        self._knowledge = knowledge_cache
        self._article_search = article_search
        self._contact = contact_provider
        self._staff_matcher = staff_matcher or match_staff_for_question
        self._public_articles = public_articles

    async def answer(self, db, *, session_id: str, message: str, lang: str) -> ChatReply:
        lang = lang if lang in ("vi", "en") else "vi"
        lang = detect_lang(message, lang)  # trả lời theo ngôn ngữ người hỏi, không theo ngôn ngữ trang

        checked = check_message(message, settings.CHATBOT_MAX_MESSAGE_CHARS)
        if checked.reason == "empty":
            return ChatReply(faq_answer("unclear", lang), "faq")
        if not checked.ok:
            return ChatReply(REFUSAL_ANSWER[lang], "refusal")

        intent = detect_faq(checked.text)
        if intent:
            contact = await self._safe_contact(db) if intent == "human" else None
            return ChatReply(faq_answer(intent, lang, contact), "faq")

        canary = secrets.token_hex(8)
        try:
            core = await self._knowledge.get(db, lang)
            staff_match = await self._safe_staff_match(db, checked.text, lang)
            full_core = f"{staff_match}\n\n{core}" if staff_match else core
            articles = await self._safe_articles(db, checked.text, lang)
            history, earlier = await self._valid_history(
                db, await self._store.load(session_id), lang, FIXED_PAGES | pages_in(full_core)
            )
            system = build_system_instruction(lang, full_core, articles, canary)
            raw = await self._ai.generate_text(
                prompt=checked.text,
                system_instruction=system,
                history=history,
                temperature=0.1,
                max_tokens=settings.CHATBOT_MAX_OUTPUT_TOKENS,
                task="chatbot",
            )
        except Exception as exc:  # không lộ chi tiết lỗi cho người dùng
            logger.error(f"Chatbot call failed: {exc!r}")
            return ChatReply(ERROR_ANSWER[lang], "error")

        # Link ở các câu trả lời trước đã được đối chiếu, nên người dùng hỏi lại vẫn nhận được.
        known = {article.url: article for article in [*earlier, *articles]}
        sent = known.keys() | pages_in(staff_match) | _answered_pages(history)
        answer = sanitize_answer(raw, canary, lang, core, sent)
        if answer == REFUSAL_ANSWER[lang]:
            return ChatReply(answer, "refusal")

        # Không lưu câu "chưa có thông tin" vào lịch sử: model sẽ bắt chước và từ chối cả những câu sau.
        if answer not in (NO_INFO_ANSWER[lang], UNSAFE_ANSWER[lang]):
            await self._store.append(session_id, checked.text, answer)
        return ChatReply(answer, "model", _sources(answer, list(known.values()), lang))

    async def _valid_history(
        self, db, history: list[dict[str, str]], lang: str, known_pages: Collection[str]
    ) -> tuple[list[dict[str, str]], list[ArticleSnippet]]:
        """Bỏ các lượt đã dẫn bài nay bị gỡ hoặc hết hạn, để AI không nhắc lại. Trả kèm các bài còn dùng được."""
        cited = {page for page in _answered_pages(history) if _ARTICLE_PAGE.fullmatch(page)}.difference(known_pages)
        if not cited:
            return history, []
        try:
            articles = await self._public_articles(db, cited, lang)
        except Exception as exc:
            logger.warning(f"Chatbot could not check earlier articles (ignored): {exc!r}")
            articles = []
        gone = cited - {article.url for article in articles}
        kept: list[dict[str, str]] = []
        for turn in history:
            if turn["role"] == "assistant" and pages_in(turn["content"]) & gone:
                if kept and kept[-1]["role"] == "user":
                    kept.pop()
            else:
                kept.append(turn)
        return kept, articles

    async def _safe_staff_match(self, db, question: str, lang: str) -> str:
        try:
            return await self._staff_matcher(db, question, lang)
        except Exception as exc:
            logger.warning(f"Chatbot staff matcher failed (ignored): {exc!r}")
            return ""

    async def _safe_articles(self, db, question: str, lang: str) -> list[ArticleSnippet]:
        try:
            return await self._article_search(db, question, lang)
        except Exception as exc:
            logger.warning(f"Chatbot article search failed (ignored): {exc!r}")
            return []

    async def _safe_contact(self, db) -> str | None:
        try:
            return await self._contact(db)
        except Exception as exc:
            logger.warning(f"Chatbot contact lookup failed (ignored): {exc!r}")
            return None
