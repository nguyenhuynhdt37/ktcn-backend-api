import re
from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from app.modules.setting.footer_builder import FooterBuilder, safe_builder_url

HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
MEDIA_OBJECT_KEY_RE = re.compile(r"[A-Za-z0-9._/-]+")

ThemePreset = Literal[
    "red", "wine", "copper", "vinh", "green", "charcoal", "custom"
]
SpecialEffectMode = Literal["off", "manual", "scheduled"]
SpecialEffectType = Literal["tet", "noel", "teachers_day", "celebration"]
SpecialEffectIntensity = Literal["subtle", "normal"]


def _validate_safe_url(value: str | None, *, allow_empty: bool = False) -> str:
    cleaned = safe_builder_url(value)
    if not cleaned:
        return "" if allow_empty else "#"
    return cleaned


def resolve_setting_media_url(object_key: str | None) -> str | None:
    if not object_key:
        return None
    val = object_key.strip()
    if not val:
        return None
    lowered = val.lower()
    if lowered.startswith(("http://", "https://", "/")):
        return val
    if (
        lowered.startswith("data:image/")
        and not lowered.startswith("data:image/svg+xml")
    ):
        return val
    if lowered.startswith("data:"):
        return None
    return f"/api/v1/portal/media/file/{val.lstrip('/')}"


def default_quick_links() -> list["FooterLinkItem"]:
    return [
        FooterLinkItem(label_vi="Liên hệ", label_en="Contact", href="/tu-van-tuyen-sinh", open_in_new_tab=False),
        FooterLinkItem(label_vi="Thư viện", label_en="Library", href="/thu-vien", open_in_new_tab=False),
        FooterLinkItem(label_vi="Sơ đồ trang", label_en="Sitemap", href="/so-do-trang", open_in_new_tab=False),
        FooterLinkItem(label_vi="Sơ đồ trường", label_en="Campus Map", href="/so-do-truong", open_in_new_tab=False),
        FooterLinkItem(
            label_vi="Tham quan, trải nghiệm",
            label_en="Campus Tour",
            href="/tham-quan-trai-nghiem",
            open_in_new_tab=False,
        ),
    ]


def default_external_links() -> list["FooterLinkItem"]:
    return [
        FooterLinkItem(
            label_vi="Bộ GD&ĐT",
            label_en="Ministry of Education & Training",
            href="https://moet.gov.vn",
            open_in_new_tab=True,
        ),
        FooterLinkItem(
            label_vi="Trường Đại học Vinh",
            label_en="Vinh University",
            href="https://vinhuni.edu.vn",
            open_in_new_tab=True,
        ),
        FooterLinkItem(
            label_vi="Chương trình ETEP",
            label_en="ETEP Program",
            href="http://etep.edu.vn",
            open_in_new_tab=True,
        ),
        FooterLinkItem(
            label_vi="Đề án ngoại ngữ QG",
            label_en="National Foreign Languages Project",
            href="http://deanngoai-ngu.edu.vn",
            open_in_new_tab=True,
        ),
        FooterLinkItem(
            label_vi="Quỹ Nafosted",
            label_en="Nafosted Foundation",
            href="https://nafosted.gov.vn",
            open_in_new_tab=True,
        ),
    ]


class FooterLinkItem(BaseModel):
    label_vi: str = Field(..., min_length=1, max_length=150)
    label_en: str = Field(..., min_length=1, max_length=150)
    href: str = Field(..., min_length=1, max_length=500)
    open_in_new_tab: bool = False

    @field_validator("label_vi", "label_en", mode="before")
    @classmethod
    def strip_labels(cls, v: Any) -> str:
        return str(v or "").strip()

    @field_validator("href", mode="before")
    @classmethod
    def validate_href(cls, v: Any) -> str:
        return _validate_safe_url(str(v or ""), allow_empty=False)


HOME_SHORTCUT_ICONS = (
    "calendar",
    "mail",
    "file-text",
    "book-open",
    "briefcase",
    "message-circle",
    "link",
    "download",
    "graduation-cap",
    "users",
)


class HomeShortcutItem(BaseModel):
    """Lối tắt ở thanh biểu tượng trang chủ (cấu hình động trong admin)."""

    label_vi: str = Field(..., min_length=1, max_length=150)
    label_en: str = Field(..., min_length=1, max_length=150)
    href: str = Field(..., min_length=1, max_length=500)
    icon: str = Field(default="link", max_length=40)
    open_in_new_tab: bool = False

    @field_validator("label_vi", "label_en", mode="before")
    @classmethod
    def strip_labels(cls, v: Any) -> str:
        return str(v or "").strip()

    @field_validator("href", mode="before")
    @classmethod
    def validate_href(cls, v: Any) -> str:
        return _validate_safe_url(str(v or ""), allow_empty=False)

    @field_validator("icon", mode="before")
    @classmethod
    def validate_icon(cls, v: Any) -> str:
        icon = str(v or "link").strip().lower()
        return icon if icon in HOME_SHORTCUT_ICONS else "link"


def default_home_shortcuts() -> list[HomeShortcutItem]:
    return [
        HomeShortcutItem(label_vi="Lịch tuần", label_en="Weekly calendar", href="/lich-tuan", icon="calendar"),
        HomeShortcutItem(
            label_vi="Thư điện tử", label_en="Webmail", href="https://outlook.office.com/",
            icon="mail", open_in_new_tab=True,
        ),
        HomeShortcutItem(
            label_vi="Văn bản – Biểu mẫu", label_en="Documents & forms",
            href="/tai-lieu/van-ban-bieu-mau", icon="file-text",
        ),
        HomeShortcutItem(
            label_vi="Bài giảng – Giáo trình", label_en="Lectures & textbooks",
            href="/tai-lieu/bai-giang-giao-trinh", icon="book-open",
        ),
        HomeShortcutItem(
            label_vi="Thông tin việc làm", label_en="Career opportunities",
            href="/tin-tuc?category_slug=tuyen-dung", icon="briefcase",
        ),
        HomeShortcutItem(
            label_vi="Hỏi đáp", label_en="Questions & answers",
            href="/tu-van-tuyen-sinh", icon="message-circle",
        ),
    ]


class SpecialEffectConfig(BaseModel):
    """Cấu hình hiệu ứng ngày lễ / sự kiện đặc biệt trên trang công khai."""

    mode: SpecialEffectMode = "off"
    auto_holiday: bool = False
    effect_type: SpecialEffectType = "tet"
    intensity: SpecialEffectIntensity = "subtle"
    home_only: bool = False
    show_greeting_banner: bool = True
    greeting_title_vi: str = Field(default="", max_length=200)
    greeting_title_en: str = Field(default="", max_length=200)
    greeting_message_vi: str = Field(default="", max_length=500)
    greeting_message_en: str = Field(default="", max_length=500)
    logo_decorations: dict[SpecialEffectType, str | None] = Field(
        default_factory=dict,
        description=(
            "Optional logo-corner decoration per theme. Values are raw uploaded media "
            "object keys (at most 512 characters), never URLs. Null clears a custom image."
        ),
    )
    start_date: str | None = Field(default=None, max_length=10)
    end_date: str | None = Field(default=None, max_length=10)

    @field_validator("logo_decorations")
    @classmethod
    def validate_logo_decorations(
        cls, values: dict[SpecialEffectType, str | None]
    ) -> dict[SpecialEffectType, str | None]:
        normalized: dict[SpecialEffectType, str | None] = {}
        for theme, value in values.items():
            if value is None:
                normalized[theme] = None
                continue
            # Validate raw input before trimming so controls cannot be normalized away.
            if re.search(r"[\x00-\x1f\x7f]", value):
                raise ValueError("Decoration image keys cannot contain control characters")
            key = value.strip()
            if not key:
                normalized[theme] = None
                continue
            # Uploads produce files/<uuid hex>; allow safe raw keys, never URLs or CSS.
            if (
                len(key) > 512
                or not MEDIA_OBJECT_KEY_RE.fullmatch(key)
                or key.startswith("/")
                or any(segment in ("", ".", "..") for segment in key.split("/"))
            ):
                raise ValueError(
                    "Decoration images require a safe media object key of at most 512 characters"
                )
            normalized[theme] = key
        return normalized

    @field_validator(
        "greeting_title_vi",
        "greeting_title_en",
        "greeting_message_vi",
        "greeting_message_en",
        mode="before",
    )
    @classmethod
    def strip_greeting_text(cls, v: Any) -> str:
        return str(v or "").strip()

    @field_validator("start_date", "end_date", mode="before")
    @classmethod
    def validate_iso_date(cls, v: Any) -> str | None:
        if v is None:
            return None
        cleaned = str(v).strip()
        if not cleaned:
            return None
        try:
            parsed = date.fromisoformat(cleaned)
        except ValueError as err:
            raise ValueError("Ngày phải theo định dạng YYYY-MM-DD hợp lệ") from err
        if parsed.isoformat() != cleaned:
            raise ValueError("Ngày phải theo định dạng YYYY-MM-DD hợp lệ")
        return parsed.isoformat()

    @model_validator(mode="after")
    def validate_date_range(self) -> "SpecialEffectConfig":
        if self.mode == "scheduled" and not (
            self.auto_holiday or self.start_date or self.end_date
        ):
            raise ValueError("Chọn khoảng ngày hoặc bật tự nhận diện ngày lễ")
        if self.start_date and self.end_date and self.end_date < self.start_date:
            raise ValueError("Ngày kết thúc (end_date) phải lớn hơn hoặc bằng ngày bắt đầu (start_date)")
        return self


class SiteSettingsPayload(BaseModel):
    footer_builder: FooterBuilder | None = None
    theme_preset: ThemePreset = "red"
    custom_theme_color: str = Field(default="#860012", max_length=7)
    special_effect: SpecialEffectConfig = Field(default_factory=SpecialEffectConfig)
    header_logo_width: int = Field(default=320, ge=80, le=600)
    header_logo_height: int = Field(default=56, ge=24, le=120)
    header_logo_object_key: str | None = Field(default=None, max_length=512)
    footer_logo_object_key: str | None = Field(default=None, max_length=512)
    fanpage_image_object_key: str | None = Field(default=None, max_length=512)

    logo_alt_vi: str = Field(
        default="Trường Kỹ thuật và Công nghệ - Trường Đại học Vinh",
        min_length=1,
        max_length=255,
    )
    logo_alt_en: str = Field(
        default="College of Engineering and Technology - Vinh University",
        min_length=1,
        max_length=255,
    )
    college_name_vi: str = Field(
        default="Trường Kỹ thuật và Công nghệ - Trường Đại học Vinh",
        min_length=1,
        max_length=255,
    )
    college_name_en: str = Field(
        default="College of Engineering and Technology - Vinh University",
        min_length=1,
        max_length=255,
    )

    address_vi: str = Field(default="182 Lê Duẩn, Thành phố Vinh, Nghệ An", min_length=1, max_length=500)
    address_en: str = Field(default="182 Le Duan, Vinh City, Nghe An", min_length=1, max_length=500)
    phone: str = Field(default="0238 3855 452", max_length=100)
    email: str = Field(default="cet@vinhuni.edu.vn", max_length=255)
    website: str = Field(default="ktcn.itup.io.vn", max_length=255)

    responsible_officer_vi: str = Field(
        default="PGS. TS. Hoàng Hữu Việt - Hiệu phó",
        max_length=255,
    )
    responsible_officer_en: str = Field(
        default="Assoc. Prof. Dr. Hoang Huu Viet - Vice Rector",
        max_length=255,
    )

    facebook_url: str = Field(default="https://www.facebook.com/Vienktcn", max_length=500)
    messenger_url: str = Field(default="#", max_length=500)

    copyright_vi: str = Field(
        default="© {year} Bản quyền thuộc về Trường Kỹ thuật và Công nghệ, Trường Đại học Vinh.",
        max_length=500,
    )
    copyright_en: str = Field(
        default="© {year} Copyright belongs to the College of Engineering and Technology, Vinh University.",
        max_length=500,
    )
    developer_name: str = Field(default="CLB ITUP", max_length=150)
    developer_url: str = Field(default="https://www.facebook.com/itup.binhdanhocvuso.dhv/", max_length=500)

    quick_links: list[FooterLinkItem] = Field(default_factory=default_quick_links)
    external_links: list[FooterLinkItem] = Field(default_factory=default_external_links)
    home_shortcuts: list[HomeShortcutItem] = Field(
        default_factory=default_home_shortcuts, max_length=12
    )

    @field_validator("custom_theme_color", mode="before")
    @classmethod
    def validate_custom_theme_color(cls, v: Any) -> str:
        if v is None:
            return "#860012"
        cleaned = str(v).strip()
        if not cleaned:
            return "#860012"
        if not HEX_COLOR_RE.fullmatch(cleaned):
            raise ValueError("Mã màu HEX phải có định dạng #RRGGBB hợp lệ")
        return cleaned.lower()

    @field_validator(
        "header_logo_object_key",
        "footer_logo_object_key",
        "fanpage_image_object_key",
        mode="before",
    )
    @classmethod
    def normalize_optional_key(cls, v: Any) -> str | None:
        if v is None:
            return None
        cleaned = str(v).strip()
        return cleaned or None

    @field_validator("facebook_url", "messenger_url", "developer_url", mode="before")
    @classmethod
    def validate_urls(cls, v: Any) -> str:
        return _validate_safe_url(str(v or ""), allow_empty=False)

    @field_validator(
        "logo_alt_vi",
        "logo_alt_en",
        "college_name_vi",
        "college_name_en",
        "address_vi",
        "address_en",
        "phone",
        "email",
        "website",
        "responsible_officer_vi",
        "responsible_officer_en",
        "copyright_vi",
        "copyright_en",
        "developer_name",
        mode="before",
    )
    @classmethod
    def strip_text(cls, v: Any) -> str:
        return str(v or "").strip()


class SiteSettingsResponse(SiteSettingsPayload):
    header_logo_url: str | None = None
    footer_logo_url: str | None = None
    fanpage_image_url: str | None = None
