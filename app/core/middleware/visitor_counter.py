import time
import uuid

import redis.asyncio as aioredis
from fastapi import Request, Response
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint

import app.shared.redis as redis_shared
from app.core.config import settings
from app.core.database import SessionLocal
from app.modules.statistics.service import statistics_service
from app.shared.client_ip import get_client_ip


class VisitorCounterMiddleware(BaseHTTPMiddleware):
    """
    Middleware tự động ghi nhận hoạt động (Online/Visits)
    và cấp phát cookie guest_uuid cho các request đến Portal.
    """
    async def dispatch(
        self, request: Request, call_next: RequestResponseEndpoint
    ) -> Response:
        # Chỉ xử lý các API thuộc Portal
        path = request.url.path
        is_portal_api = path.startswith("/api/v1/portal")
        is_stats_api = path.startswith("/api/v1/portal/statistics")

        if is_portal_api:
            # Lọc User-Agent để tránh đếm các request từ Next.js Server (SSR) hoặc bots
            user_agent = request.headers.get("user-agent", "").lower()
            is_browser = "mozilla" in user_agent
            bot_keywords = (
                "node-fetch",
                "undici",
                "axios",
                "python",
                "curl",
                "postman",
                "googlebot",
                "bingbot",
                "yandexbot",
            )
            is_bot_or_library = any(tech in user_agent for tech in bot_keywords)

            # Chỉ ghi nhận nếu là trình duyệt thực sự và không phải bot/library
            if is_browser and not is_bot_or_library:
                # 1. Lấy và kiểm tra UUID cho guest_uuid từ cookie
                raw_guest_uuid = request.cookies.get("guest_uuid")
                is_new_guest = False
                try:
                    guest_uuid = (
                        str(uuid.UUID(raw_guest_uuid)) if raw_guest_uuid else ""
                    )
                except (ValueError, TypeError, AttributeError):
                    guest_uuid = ""

                if not guest_uuid:
                    guest_uuid = str(uuid.uuid4())
                    is_new_guest = True

                # 2. Xác định IP khách hàng
                client_ip = get_client_ip(request)

                # 3. Ghi nhận lượt xem và trạng thái online
                if (
                    redis_shared.redis_pool
                    and not redis_shared.is_redis_temporarily_unavailable()
                ):
                    redis_client = aioredis.Redis(
                        connection_pool=redis_shared.redis_pool
                    )
                    try:
                        if is_stats_api:
                            # Chỉ ghi nhận sự hiện diện (online) vào Redis
                            await redis_client.zadd(
                                "online_users", {guest_uuid: time.time()}
                            )
                        else:
                            # Ghi nhận lượt xem thông thường
                            async with SessionLocal() as db:
                                await statistics_service.record_visit(
                                    guest_uuid=guest_uuid,
                                    client_ip=client_ip,
                                    redis_client=redis_client,
                                    db=db,
                                )
                        redis_shared.mark_redis_available()
                    except Exception:
                        redis_shared.mark_redis_unavailable()
                        from loguru import logger
                        logger.warning(
                            "Visitor counter skipped because Redis is unavailable"
                        )
                    finally:
                        await redis_client.close()

                # 4. Tiếp tục xử lý request
                response = await call_next(request)

                # 5. Lưu cookie guest_uuid nếu là khách mới
                if is_new_guest:
                    response.set_cookie(
                        key="guest_uuid",
                        value=guest_uuid,
                        httponly=True,
                        secure=settings.ENV == "production",
                        samesite="lax",
                        max_age=365 * 24 * 60 * 60,  # 1 năm
                        path="/"
                    )
                return response

        return await call_next(request)
