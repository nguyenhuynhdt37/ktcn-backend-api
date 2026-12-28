from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from loguru import logger

from app.core.config import settings
from app.core.database import engine
from app.core.exceptions import setup_exception_handlers
from app.core.logger import setup_logging
from app.core.middleware.rate_limit import RateLimitMiddleware
from app.core.middleware.security import (
    RequestSizeLimiterMiddleware,
    SecurityHeadersMiddleware,
)
from app.core.middleware.revalidate_on_change import RevalidateOnChangeMiddleware
from app.core.middleware.visitor_counter import VisitorCounterMiddleware

# Import all models to register them on Base.metadata and prevent NoReferencedTableError
from app.modules.academic_title.models import (  # noqa: F401
    AcademicTitle,
    AcademicTitleTranslation,
)
from app.modules.academic_title.routers import (
    admin_router as academic_title_admin_router,
)
from app.modules.academic_title.routers import (
    portal_router as academic_title_portal_router,
)
from app.modules.ai_hub.models import AIRequestLog  # noqa: F401
from app.modules.ai_hub.routers import ai_hub_router
from app.modules.article.models import Article  # noqa: F401
from app.modules.article.routers.admin import router as article_admin_router
from app.modules.article.routers.portal import router as article_portal_router
from app.modules.audit.routers import admin_router as audit_router
from app.modules.auth.models import (  # noqa: F401
    LoginHistory,
    RefreshToken,
    User,
)
from app.modules.auth.router import router as auth_router
from app.modules.auth.router import users_router
from app.modules.auth.routers.profile import router as profile_router
from app.modules.banner.models import Banner  # noqa: F401
from app.modules.banner.routers import (
    admin_router as banner_admin_router,
)
from app.modules.banner.routers import (
    portal_router as banner_portal_router,
)
from app.modules.category.models import (  # noqa: F401
    Category,
    CategoryTranslation,
)
from app.modules.category.routers import (
    admin_router as category_admin_router,
)
from app.modules.category.routers import (
    portal_router as category_portal_router,
)
from app.modules.chatbot import portal_router as chatbot_portal_router
from app.modules.consultation.models import ConsultationLead  # noqa: F401
from app.modules.consultation.routers import (
    admin_router as consultation_admin_router,
)
from app.modules.consultation.routers import (
    portal_router as consultation_portal_router,
)
from app.modules.dashboard.router import router as dashboard_router
from app.modules.degree.models import Degree, DegreeTranslation  # noqa: F401
from app.modules.degree.routers import (
    admin_router as degree_admin_router,
)
from app.modules.degree.routers import (
    portal_router as degree_portal_router,
)
from app.modules.department.models import (  # noqa: F401
    Department,
    DepartmentTranslation,
)
from app.modules.department.routers import (
    department_admin_router,
    department_portal_router,
)
from app.modules.gallery import (
    admin_router as gallery_admin_router,
)
from app.modules.gallery import (
    portal_router as gallery_portal_router,
)
from app.modules.gallery.models import (  # noqa: F401
    DepartmentGallery,
    DepartmentGalleryItem,
    DepartmentGalleryTranslation,
)
from app.modules.health.routers import portal_router as health_router
from app.modules.language.models import Language  # noqa: F401
from app.modules.language.routers import (
    admin_router as language_admin_router,
)
from app.modules.language.routers import (
    portal_router as language_portal_router,
)
from app.modules.media.models import MediaItem  # noqa: F401
from app.modules.media.routers import (
    admin_router as media_admin_router,
)
from app.modules.media.routers import (
    portal_router as media_portal_router,
)
from app.modules.menu.models import Menu, MenuItem  # noqa: F401
from app.modules.menu.routers import (
    admin_router as menu_admin_router,
)
from app.modules.menu.routers import (
    portal_router as menu_portal_router,
)
from app.modules.notification.models import (  # noqa: F401
    Notification,
    PushSubscription,
)
from app.modules.notification.routers import (
    portal_router as notification_portal_router,
)
from app.modules.notification.routers import (
    router as notification_admin_router,
)
from app.modules.position.models import Position, PositionTranslation  # noqa: F401
from app.modules.position.routers import position_admin_router, position_portal_router
from app.modules.program import (
    admin_router as program_admin_router,
)
from app.modules.program import (
    portal_router as program_portal_router,
)
from app.modules.program.models import Program, ProgramTranslation  # noqa: F401
from app.modules.document import document_admin_router, document_portal_router
from app.modules.document.models import Document  # noqa: F401
from app.modules.search.router import router as search_router
from app.modules.setting import setting_admin_router, setting_portal_router
from app.modules.setting.models import Setting  # noqa: F401
from app.modules.staff.models import Staff, StaffTranslation  # noqa: F401
from app.modules.staff.routers import staff_admin_router, staff_portal_router
from app.modules.statistics.models import SystemStatistics  # noqa: F401
from app.modules.statistics.router import router as statistics_portal_router
from app.modules.tag.models import Tag  # noqa: F401
from app.modules.tag.routers.admin import router as tag_admin_router
from app.modules.tag.routers.portal import router as tag_portal_router
from app.modules.translation import translation_router, translation_service
from app.shared.ai.credentials import is_configured as ai_credentials_configured
from app.shared.redis import close_redis, init_redis

# Initialize global logging configuration
setup_logging()


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """
    Manages the lifecycle of the FastAPI application.
    Executes tasks during startup and teardown phases.
    """
    # Startup: Initialize Redis pool
    init_redis()

    if settings.AI_CREDENTIALS_KEY and not ai_credentials_configured():
        logger.error("AI_CREDENTIALS_KEY sai định dạng: chưa lưu và đọc được khóa API")

    # Startup: Warmup translation model (NLLB-200)
    translation_service.warmup()

    # Startup: Initialize default statistics
    from app.core.database import SessionLocal
    from app.modules.statistics.service import statistics_service

    async with SessionLocal() as db:
        await statistics_service.init_statistics(db)

    # Startup: Publish scheduled articles and keep the chatbot's article index in sync
    from app.modules.article.tasks import start_article_scheduler, start_chatbot_index_scheduler

    article_scheduler = start_article_scheduler()
    chatbot_index_scheduler = start_chatbot_index_scheduler()

    yield
    article_scheduler.shutdown(wait=False)
    chatbot_index_scheduler.shutdown(wait=False)
    # Shutdown: Clean up connections
    await close_redis()
    await engine.dispose()  # Close SQLAlchemy engine connection pool


app = FastAPI(
    title=settings.PROJECT_NAME,
    description="CMS and Portal backend for University Website",
    version="1.0.0",
    debug=settings.DEBUG,
    lifespan=lifespan,
    openapi_url="/openapi.json" if settings.ENV != "production" else None,
    docs_url="/docs" if settings.ENV != "production" else None,
    redoc_url="/redoc" if settings.ENV != "production" else None,
)

# Configure Security Middlewares
app.add_middleware(
    TrustedHostMiddleware,
    allowed_hosts=settings.ALLOWED_HOSTS,
)
app.add_middleware(RequestSizeLimiterMiddleware)
app.add_middleware(SecurityHeadersMiddleware)
app.add_middleware(RateLimitMiddleware)
app.add_middleware(VisitorCounterMiddleware)
app.add_middleware(RevalidateOnChangeMiddleware)

# Configure CORS (Cross-Origin Resource Sharing)
cors_origins = [o for o in settings.BACKEND_CORS_ORIGINS if o and o != "*"]
if settings.ENV == "development":
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_origin_regex=r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$",
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
elif cors_origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

# Configure global exception interceptors
setup_exception_handlers(app)

# Register API Routers
# /health check is placed at the root level for easy monitoring access
app.include_router(health_router)

# All standard modules are prefixed with /api/v1
api_v1 = settings.API_V1_STR
app.include_router(auth_router, prefix=api_v1)
app.include_router(users_router, prefix=api_v1)
app.include_router(
    profile_router, prefix=f"{api_v1}/admin/profile", tags=["admin-profile"]
)

app.include_router(
    media_admin_router, prefix=f"{api_v1}/admin/media", tags=["admin-media"]
)
app.include_router(
    media_portal_router, prefix=f"{api_v1}/portal/media", tags=["portal-media"]
)
app.include_router(
    audit_router, prefix=f"{api_v1}/admin/audit-logs", tags=["admin-audit-logs"]
)
app.include_router(
    menu_admin_router, prefix=f"{api_v1}/admin/menus", tags=["admin-menus"]
)
app.include_router(
    menu_portal_router, prefix=f"{api_v1}/portal/menus", tags=["portal-menus"]
)
app.include_router(
    category_admin_router,
    prefix=f"{api_v1}/admin/categories",
    tags=["admin-categories"],
)
app.include_router(
    category_portal_router,
    prefix=f"{api_v1}/portal/categories",
    tags=["portal-categories"],
)
app.include_router(
    article_admin_router, prefix=f"{api_v1}/admin/articles", tags=["admin-articles"]
)
app.include_router(
    article_portal_router, prefix=f"{api_v1}/portal/articles", tags=["portal-articles"]
)
app.include_router(
    tag_admin_router, prefix=f"{api_v1}/admin/tags", tags=["admin-tags"]
)
app.include_router(
    tag_portal_router, prefix=f"{api_v1}/portal/tags", tags=["portal-tags"]
)
app.include_router(
    department_admin_router,
    prefix=f"{api_v1}/admin/departments",
    tags=["admin-departments"],
)
app.include_router(
    department_portal_router,
    prefix=f"{api_v1}/portal/departments",
    tags=["portal-departments"],
)
app.include_router(
    program_admin_router, prefix=f"{api_v1}/admin/programs", tags=["admin-programs"]
)
app.include_router(
    program_portal_router, prefix=f"{api_v1}/portal/programs", tags=["portal-programs"]
)
app.include_router(
    chatbot_portal_router, prefix=f"{api_v1}/portal/chatbot", tags=["portal-chatbot"]
)
app.include_router(
    gallery_admin_router, prefix=f"{api_v1}/admin/galleries", tags=["admin-galleries"]
)
app.include_router(
    gallery_portal_router,
    prefix=f"{api_v1}/portal/galleries",
    tags=["portal-galleries"],
)
app.include_router(
    position_admin_router, prefix=f"{api_v1}/admin/positions", tags=["admin-positions"]
)
app.include_router(
    position_portal_router,
    prefix=f"{api_v1}/portal/positions",
    tags=["portal-positions"],
)
app.include_router(
    staff_admin_router, prefix=f"{api_v1}/admin/staffs", tags=["admin-staffs"]
)
app.include_router(
    staff_portal_router, prefix=f"{api_v1}/portal/staffs", tags=["portal-staffs"]
)
app.include_router(
    academic_title_admin_router,
    prefix=f"{api_v1}/admin/academic-titles",
    tags=["admin-academic-titles"],
)
app.include_router(
    academic_title_portal_router,
    prefix=f"{api_v1}/portal/academic-titles",
    tags=["portal-academic-titles"],
)
app.include_router(
    degree_admin_router, prefix=f"{api_v1}/admin/degrees", tags=["admin-degrees"]
)
app.include_router(
    degree_portal_router, prefix=f"{api_v1}/portal/degrees", tags=["portal-degrees"]
)
app.include_router(
    document_admin_router, prefix=f"{api_v1}/admin/documents", tags=["admin-documents"]
)
app.include_router(
    document_portal_router, prefix=f"{api_v1}/portal/documents", tags=["portal-documents"]
)
app.include_router(
    banner_admin_router, prefix=f"{api_v1}/admin/banners", tags=["admin-banners"]
)
app.include_router(
    banner_portal_router, prefix=f"{api_v1}/portal/banners", tags=["portal-banners"]
)
app.include_router(
    language_admin_router, prefix=f"{api_v1}/admin/languages", tags=["admin-languages"]
)
app.include_router(
    language_portal_router,
    prefix=f"{api_v1}/portal/languages",
    tags=["portal-languages"],
)
app.include_router(
    translation_router, prefix=f"{api_v1}/translation", tags=["translation"]
)
app.include_router(ai_hub_router, prefix=f"{api_v1}/ai-hub", tags=["ai-hub"])
app.include_router(
    search_router, prefix=f"{api_v1}/admin/search", tags=["admin-search"]
)
app.include_router(statistics_portal_router, prefix=api_v1)
app.include_router(
    consultation_portal_router,
    prefix=f"{api_v1}/portal/consultations",
    tags=["portal-consultations"],
)
app.include_router(
    consultation_admin_router,
    prefix=f"{api_v1}/admin/consultations",
    tags=["admin-consultations"],
)
app.include_router(
    notification_admin_router,
    prefix=f"{api_v1}/admin/notifications",
    tags=["admin-notifications"],
)
app.include_router(
    notification_portal_router,
    prefix=f"{api_v1}/portal/notifications",
    tags=["portal-notifications"],
)
app.include_router(
    setting_admin_router,
    prefix=f"{api_v1}/admin/settings",
    tags=["admin-settings"],
)
app.include_router(
    setting_portal_router,
    prefix=f"{api_v1}/portal/settings",
    tags=["portal-settings"],
)
app.include_router(dashboard_router, prefix=api_v1)
