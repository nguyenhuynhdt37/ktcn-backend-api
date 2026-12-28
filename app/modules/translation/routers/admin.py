from fastapi import APIRouter, Depends, status
from app.core.config import settings
from app.modules.auth.dependencies import require_admin, require_translation_access
from app.modules.auth.schemas import UserResponse
from app.modules.translation.exceptions import BatchSizeExceededException
from app.modules.translation.schemas import (
    TranslationRequest,
    BatchTranslationRequest,
    HTMLTranslationRequest,
    AISettingsResponse,
)
from app.modules.translation.service import translation_service
from app.shared.ai import get_ai_service
from app.shared.ai.service import AIService
from app.shared.ai.targets import resolve_target

translation_router = APIRouter()


@translation_router.post(
    "",
    response_model=dict[str, str],
    status_code=status.HTTP_200_OK,
)
async def translate_text(
    payload: TranslationRequest,
    current_user: UserResponse = Depends(require_translation_access),
) -> dict[str, str]:
    """
    Dịch tự động một văn bản tiếng Việt sang danh sách các ngôn ngữ đích chỉ định.
    Hỗ trợ truyền context để AI dịch chính xác theo ngữ cảnh.
    Dành cho tài khoản có quyền soạn nội dung.
    """
    return await translation_service.translate_text(
        text=payload.text,
        target_languages=payload.target_languages,
        context=payload.context,
        actor={"user_id": current_user.id, "username": current_user.username},
    )


@translation_router.post(
    "/batch",
    response_model=list[dict[str, str]],
    status_code=status.HTTP_200_OK,
)
async def translate_texts_batch(
    payload: BatchTranslationRequest,
    current_user: UserResponse = Depends(require_translation_access),
) -> list[dict[str, str]]:
    """
    Dịch tự động hàng loạt đoạn văn bản tiếng Việt sang danh sách các ngôn ngữ đích chỉ định (Tối ưu hóa batching).
    Hỗ trợ truyền context để AI dịch chính xác theo ngữ cảnh cho toàn bộ danh sách.
    Dành cho tài khoản có quyền soạn nội dung.
    """
    if len(payload.texts) > settings.TRANSLATION_MAX_BATCH_SIZE:
        raise BatchSizeExceededException(
            message=f"Số lượng đoạn văn bản cần dịch vượt quá giới hạn cho phép ({settings.TRANSLATION_MAX_BATCH_SIZE} chuỗi)"
        )
    return await translation_service.translate_batch(
        texts=payload.texts,
        target_languages=payload.target_languages,
        context=payload.context,
        actor={"user_id": current_user.id, "username": current_user.username},
    )


@translation_router.post(
    "/html",
    response_model=dict[str, str],
    status_code=status.HTTP_200_OK,
)
async def translate_html(
    payload: HTMLTranslationRequest,
    current_user: UserResponse = Depends(require_translation_access),
) -> dict[str, str]:
    """
    Dịch tự động nội dung HTML của trình soạn thảo văn bản (CKEditor) sang các ngôn ngữ chỉ định.
    Bảo toàn cấu trúc HTML, định dạng, CSS classes, liên kết, bảng biểu, hình ảnh.
    Hỗ trợ truyền context để AI dịch chính xác ngữ cảnh HTML.
    Dành cho tài khoản có quyền soạn nội dung.
    """
    return await translation_service.translate_html(
        html_content=payload.html,
        target_languages=payload.target_languages,
        context=payload.context,
        actor={"user_id": current_user.id, "username": current_user.username},
    )


@translation_router.get(
    "/ai/models",
    response_model=AISettingsResponse,
    status_code=status.HTTP_200_OK,
)
async def get_ai_models(
    current_user: UserResponse = Depends(require_admin),
    ai_service: AIService = Depends(get_ai_service),
) -> AISettingsResponse:
    """
    Lấy danh sách các model khả dụng từ Gateway và model active hiện tại.
    Yêu cầu token xác thực Admin.
    """
    models = await ai_service.list_models()
    active_model = (await resolve_target("translation")).model
    return AISettingsResponse(
        active_model=active_model,
        models=models
    )
