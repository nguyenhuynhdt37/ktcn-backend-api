import csv
import io
import uuid

import redis.asyncio as aioredis
from fastapi import APIRouter, Depends, Query, Request, status
from fastapi.responses import Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.exceptions import TooManyRequestsException
from app.modules.auth.dependencies import require_admin
from app.modules.auth.schemas import UserResponse
from app.modules.consultation.models import ConsultationRequestType, ConsultationStatus
from app.modules.consultation.schemas import (
    ConsultationAdminResponse,
    ConsultationCreate,
    ConsultationCreatedResponse,
    ConsultationPaginationResponse,
    ConsultationUpdate,
)
from app.modules.consultation.service import consultation_service
from app.shared.client_ip import get_client_ip, is_internal_call
from app.shared.rate_limiter import check_rate_limit
from app.shared.redis import get_redis

portal_router = APIRouter()
admin_router = APIRouter(dependencies=[Depends(require_admin)])


@portal_router.post(
    "",
    response_model=ConsultationCreatedResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_consultation(
    request: Request,
    payload: ConsultationCreate,
    db: AsyncSession = Depends(get_db),
    redis_client: aioredis.Redis = Depends(get_redis),
) -> ConsultationCreatedResponse:
    # Form công khai: giới hạn theo IP để không thể spam bằng cách đổi số điện thoại
    # (mỗi yêu cầu còn tạo thông báo cho toàn bộ quản trị viên).
    if not is_internal_call(request):
        allowed, _, retry_after = await check_rate_limit(
            redis_client,
            f"rate_limit:consultation:{get_client_ip(request)}",
            max_attempts=5,
            window_seconds=600,
        )
        if not allowed:
            raise TooManyRequestsException(
                message="Bạn đã gửi quá nhiều yêu cầu. Vui lòng thử lại sau ít phút.",
                details={"retry_after": retry_after},
            )
    lead = await consultation_service.create(db, payload)
    return ConsultationCreatedResponse(
        id=lead.id,
        reference_code=lead.reference_code,
        status=lead.status,
        created_at=lead.created_at,
    )


@admin_router.get("", response_model=ConsultationPaginationResponse)
async def list_consultations(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    search: str | None = Query(default=None, max_length=120),
    status_filter: ConsultationStatus | None = Query(default=None, alias="status"),
    request_type: ConsultationRequestType | None = Query(default=None),
    current_user: UserResponse = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> ConsultationPaginationResponse:
    del current_user
    items, total = await consultation_service.list_admin(
        db,
        page=page,
        page_size=page_size,
        search=search,
        status=status_filter,
        request_type=request_type,
    )
    total_pages = (total + page_size - 1) // page_size if total else 0
    return ConsultationPaginationResponse(
        items=[ConsultationAdminResponse.model_validate(item) for item in items],
        page=page,
        page_size=page_size,
        total_items=total,
        total_pages=total_pages,
        has_next=page < total_pages,
        has_previous=page > 1,
    )


_CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _sanitize_csv_cell(value: object) -> str:
    """Ngăn chặn CSV Formula Injection khi mở file bằng Excel/Google Sheets."""
    text = "" if value is None else str(value)
    if text and (
        text[0] in _CSV_FORMULA_PREFIXES
        or text.lstrip(" ").startswith(_CSV_FORMULA_PREFIXES)
    ):
        return f"'{text}"
    return text


@admin_router.get("/export")
async def export_consultations(
    search: str | None = Query(default=None, max_length=120),
    status_filter: ConsultationStatus | None = Query(default=None, alias="status"),
    request_type: ConsultationRequestType | None = Query(default=None),
    current_user: UserResponse = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> Response:
    del current_user
    items, _ = await consultation_service.list_admin(
        db,
        page=1,
        page_size=10_000,
        search=search,
        status=status_filter,
        request_type=request_type,
    )
    output = io.StringIO()
    output.write("\ufeff")
    writer = csv.writer(output)
    writer.writerow(
        [
            "Mã yêu cầu",
            "Họ và tên",
            "Số điện thoại",
            "Email",
            "Ngành quan tâm",
            "Nhu cầu",
            "Trạng thái",
            "Ngày gửi",
            "Nội dung",
            "Lịch sử ghi chú",
        ]
    )
    for item in items:
        writer.writerow(
            [
                _sanitize_csv_cell(item.reference_code),
                _sanitize_csv_cell(item.full_name),
                _sanitize_csv_cell(item.phone),
                _sanitize_csv_cell(item.email),
                _sanitize_csv_cell(item.interested_major),
                _sanitize_csv_cell(item.request_type.value),
                _sanitize_csv_cell(item.status.value),
                _sanitize_csv_cell(item.created_at.isoformat()),
                _sanitize_csv_cell(item.message),
                _sanitize_csv_cell(item.admin_notes),
            ]
        )
    return Response(
        content=output.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": (
                'attachment; filename="danh-sach-tu-van-tuyen-sinh.csv"'
            )
        },
    )


@admin_router.patch("/{lead_id}", response_model=ConsultationAdminResponse)
async def update_consultation(
    lead_id: uuid.UUID,
    payload: ConsultationUpdate,
    current_user: UserResponse = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> ConsultationAdminResponse:
    item = await consultation_service.update_admin(
        db,
        lead_id=lead_id,
        payload=payload,
        actor_name=current_user.full_name or current_user.username,
    )
    return ConsultationAdminResponse.model_validate(item)
